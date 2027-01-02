"""The gateway's paths, and the order things happen in for one model call.

    POST /attest/challenge   a one-time challenge
    POST /attest/register    a new install proves itself, once
    POST /session            a signature in, a 15-minute token out
    POST /ai-gateway/anthropic/v1/messages   a model call
    POST /ai-gateway/tts/v1/speak   read one reply after consent
    POST /ai-gateway/tts/v1/realtime   optional separate consent for a paid voice
    GET  /status             this install's spending and limits

Every error is in Anthropic's envelope, because the apps call through
Anthropic's Swift package. Where the app has to tell cases apart, the message
starts with a fixed word (MARK_*). The apps are built against these words.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.requests import ClientDisconnect

from . import (
    attest,
    credits,
    gemini,
    identity,
    messages,
    prices,
    providers,
    realtime_voice,
    responses,
    signin,
    speech,
    tester,
    usage,
)
from .ledger import CapReached, Ledger, Reservation, Unsure
from .settings import Settings
from .storage import Store, StoreError, TableStore
from .tokens import Tokens
from .traces import MlflowTraces, Traces, only_listed

MARK_CAP = "gateway_cap_reached"
MARK_REVOKED = "gateway_revoked"
MARK_UNKNOWN_KEY = "gateway_unknown_key"
MARK_CUT = "gateway_stream_cut"
MARK_UNAVAILABLE = "gateway_unavailable"
# The model that was picked in the app is not one it may use, or cannot do what was asked.
MARK_NOT_OFFERED = "gateway_model_not_offered"
MARK_UNSUITABLE = "gateway_model_unsuitable"
# The lab itself said no: to who we are, to paying, or to the model. Anything else is a failure.
REFUSALS = frozenset({401, 402, 403, 404})

# Which model the person picked. Absent when they left it to the gateway.
MODEL_HEADER = "x-gateway-model"

FEATURES = frozenset({"planner", "ask", "capture", "reminder", "explain", "sprint", "test"})

# Azure ends a request at 240 seconds. Stopping first lets us say so properly.
CALL_SECONDS = 225
BODY_SECONDS = 30
# The app waits 55 seconds for the paid voice: getting ready, then the reading itself.
VOICE_READY_SECONDS = 8
VOICE_SECONDS = 40
# The ways a whole answer ends. Any other stop word is recorded as the outcome.
GOOD_ENDS = frozenset({"end_turn", "stop_sequence", "tool_use"})
_BUILD = re.compile(r"[0-9]{8}\.[0-9]{1,4}")
# Azure stops a container 30 seconds after asking it to. Answers that are still
# running by then are ended a little earlier, with the event that says so.
STOP_SECONDS = 15
# A little longer for a phone that has stopped reading. Then its answer is dropped.
SEND_SECONDS = 3
# When the records cannot be updated, wait and try again.
SETTLE_AGAIN = (1.0, 5.0, 20.0)
SIGN_IN_BYTES = 65_536

# "ClaudeForFoundationModels/0.2.3 (<bundle ID>/<app version>; Swift/6.3; iOS/27.0)"
_APP_VERSION = re.compile(r"\((?!Swift/)[^/;()\s]+/([0-9]+(?:\.[0-9]+){0,3});")

# What a lab may add to the name of the model we asked for.
_DATE = r"(-\d{8}|-\d{4}-\d{2}-\d{2})?"

log = logging.getLogger("gateway")
if not log.handlers:
    # uvicorn sets up its own loggers only.
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)


def _log(event: str, **fields: Any) -> None:
    log.info(json.dumps({"event": event, **fields}, separators=(",", ":")))


class Problem(Exception):
    """An answer other than a good one. `reason` is a fixed word for the log. It is left out
    where the failure already has a log line of its own. The phone never sees it."""

    def __init__(
        self,
        status: int,
        kind: str,
        message: str,
        headers: dict[str, str] | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status, self.kind, self.message = status, kind, message
        self.headers = headers or {}
        self.reason = reason


def _unavailable(message: str, status: int = 503) -> Problem:
    return Problem(status, "api_error", f"{MARK_UNAVAILABLE}: {message}")


def _envelope(kind: str, message: str, request_id: str) -> dict[str, Any]:
    return {
        "type": "error",
        "error": {"type": kind, "message": message},
        "request_id": request_id,
    }


class Gateway:
    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        store: Store | None = None,
        traces: Traces | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        call_seconds: float = CALL_SECONDS,
    ) -> None:
        self.settings = settings
        self.clock = now
        self.paused_until: dict[str, datetime] = {}
        self.routes = credits.read(os.environ.get("GATEWAY_CREDITS", ""), settings.models)
        self.client = client
        self.tokens = Tokens(client)
        self.store = store or TableStore.for_account(
            settings.storage_account, settings.table, self.tokens.storage
        )
        self.traces = traces or MlflowTraces(self.tokens)
        self.ledger = Ledger(self.store, settings, now)
        self.signin = signin.SignIn(self.store, settings, now)
        self.voice_offers = realtime_voice.Offers(realtime_voice.budget(os.environ))
        self.speech = None
        try:
            config = speech.Config.read(os.environ)
            if config and "daily-drill-coach" in settings.apps[config.app].models:
                self.speech = speech.Speech(config, client, self.tokens, self.store, now)
        except (ValueError, KeyError):
            _log("speech_disabled", reason="invalid_configuration")
        self.tester = tester.TesterSignIn(client, settings.tester) if settings.tester else None
        # Signing in takes three requests, and each app does it every 14 minutes.
        # The totals are high, so that a few strangers cannot use them up and
        # lock everyone out. Calls with a good token are counted apart.
        self.sign_in_limit = signin.RateLimit(30, 3000, now)
        self.call_limit = signin.RateLimit(60, 20_000, now)
        self.install_limit = signin.RateLimit(60, 600, now)
        # Anyone can be refused, so refusals must not fill the log: this many
        # lines a minute for one reason, and for all of them.
        self.refusal_lines = signin.RateLimit(10, 60, now)
        # Refusals at a spending limit cost nothing, so a trace of each could pile up.
        self.cap_trace_limit = signin.RateLimit(1, 600, now)
        # The app saves its reports up, so once a minute is plenty.
        self.usage_limit = signin.RateLimit(1, 60, now)
        self.call_seconds = call_seconds
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stop_at = float("inf")
        self._limits: dict[asyncio.Timeout, float] = {}

    def spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Run something that must finish even if the phone goes away."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def warm(self) -> None:
        """Fetch the slow tokens as soon as the service wakes. The first Azure
        token takes about three seconds. A failure here is met again, and
        answered properly, by the first real call."""

        async def quiet(work: Coroutine[Any, Any, Any]) -> None:
            try:
                await work
            except Exception as exc:  # noqa: BLE001
                _log("warm_failed", error=type(exc).__name__)

        await asyncio.gather(
            quiet(self.tokens.storage()),
            *(quiet(getattr(self.tokens, lab)()) for lab in sorted(self.settings.labs)),
        )

    def stop(self) -> None:
        """The platform is about to stop this container."""
        self._stop_at = asyncio.get_running_loop().time() + STOP_SECONDS
        for limit, extra in self._limits.items():
            when = limit.when()
            if not limit.expired() and (when is None or when > self._stop_at + extra):
                limit.reschedule(self._stop_at + extra)

    @asynccontextmanager
    async def _until(self, deadline: float, extra: float = 0) -> AsyncIterator[None]:
        """A time limit that moves closer when the container is stopping."""
        when = min(deadline, self._stop_at + extra)
        async with asyncio.timeout_at(None if when == float("inf") else when) as limit:
            self._limits[limit] = extra
            try:
                yield
            finally:
                self._limits.pop(limit, None)

    async def close(self) -> None:
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=20)
        await self.store.close()
        await self.client.aclose()

    # ------------------------------------------------------------ one call

    async def caller(self, request: Request, *, phone_only: bool = False) -> signin.Caller:
        """Who is calling, once the request limits and the token are in order."""
        if not self.call_limit.allow(_address(request)):
            raise _too_many("address")
        authorization = request.headers.get("authorization", "")
        token = tester.token_in(authorization) if self.tester and not phone_only else None
        try:
            if self.tester and token:
                caller = await self.tester.caller(token)
            else:
                caller = await self.signin.caller(authorization)
        except tester.KeysUnavailable:
            raise Problem(
                503,
                "api_error",
                f"{MARK_UNAVAILABLE}: the gateway could not check the sign-in",
                reason="tester_keys",
            ) from None
        except signin.NotSignedIn as exc:
            raise Problem(
                401, "authentication_error", "the session is missing or over", reason=exc.reason
            ) from None
        request.state.app_name = caller.app.name
        if not self.install_limit.allow(caller.install):
            raise _too_many("install")
        return caller

    def refused(self, request: Request, step: str, problem: Problem, request_id: str) -> None:
        """One line for a request that was turned away before it became a call."""
        if problem.reason is None or not self.refusal_lines.allow(problem.reason):
            return
        line = {
            "request_id": request_id,
            "step": step,
            "reason": problem.reason,
            "status": problem.status,
            "app": getattr(request.state, "app_name", None),
            "app_version": _app_version(request.headers.get("user-agent", "")),
        }
        _log("refused", **{name: value for name, value in line.items() if value is not None})

    async def _reserve_route(self, checked, caller, record, *, only=None):
        # Only try a different lab *before* dispatch. An uncertain write or response
        # must never lead to a second charge or a second delivery of the prompt.
        # A provider check has one destination, and so has a model someone picked: they
        # get that one or an error, never another.
        routed = only is None and checked.logical in self.routes
        default = only or self.settings.models[checked.logical]
        offers, fallback = self.routes[checked.logical] if routed else ([], True)
        for offer in [*offers, *([None] if fallback else [])]:
            model = offer.model if offer else default
            lab, _ = providers.split_model(model)
            if routed:
                now = self.clock()
                if self.paused_until.get(lab, now) > now or (offer and not offer.current(now)):
                    continue
            if offer:
                try:
                    config = {
                        "anthropic": providers.AnthropicConfig,
                        "openai": providers.OpenAIConfig,
                        "foundry": providers.FoundryConfig,
                        "google": providers.GoogleConfig,
                    }
                    config[lab].from_env(os.environ)
                except providers.ConfigError:
                    continue
            try:
                body, tokens = self._ready(checked, model)
            except messages.BadRequest:
                if offer:
                    continue
                raise
            amount = prices.worst_case(model, tokens, checked.max_tokens)
            record.update(provider=lab, model=model, route="credit_estimate" if offer else "standard")
            try:
                args = (uuid.uuid4().hex, caller.app, caller.install, lab, amount)
                held = await self.ledger.reserve(*args, **({"offer": offer} if offer else {}))
                return model, lab, body, held
            except CapReached as exc:
                if not offer or exc.which not in ("credit", "provider_month"):
                    raise
        raise CapReached("credit")

    async def model_call(self, request: Request, request_id: str) -> Response:
        began, began_ns = time.perf_counter(), time.time_ns()
        deadline = asyncio.get_running_loop().time() + self.call_seconds
        caller = await self.caller(request)
        raw = await _body(request, self.settings.max_body_bytes)
        try:
            checked = messages.check(raw, self.settings.max_output_tokens)
            signed_tester = self.settings.tester
            test_model = None
            if signed_tester and caller.app is signed_tester.app:
                test_model = signed_tester.test_models.get(checked.logical)
            if test_model:
                _check_test_message(checked)
                # The installed client may have previewed a different configuration.
                if request.headers.get("x-gateway-test-model", test_model) != test_model:
                    raise messages.BadRequest("the test choice changed, check the installed settings")
            elif checked.logical not in caller.app.models:
                raise Problem(
                    404,
                    "not_found_error",
                    "this app has no model of that name",
                    reason="model_not_allowed",
                )
            picked = None if test_model else request.headers.get(MODEL_HEADER)
            # A feature on credit has limits of its own on where it may go, and a pick must not get round them.
            if picked is not None and (picked not in self.settings.choices or checked.logical in self.routes):
                raise Problem(
                    400,
                    "invalid_request_error",
                    f"{MARK_NOT_OFFERED}: choose another model",
                    reason="model_not_offered",
                )
            only = test_model or picked
            model = only or self.settings.models[checked.logical]
            lab, _ = providers.split_model(model)
        except messages.BadRequest as exc:
            # Our own fixed words, never the caller's (messages.py).
            raise Problem(400, "invalid_request_error", str(exc), reason=str(exc)) from None

        feature = "test" if test_model else request.headers.get("x-gateway-feature", "")
        record: dict[str, Any] = {
            "request_id": request_id,
            "app": caller.app.name,
            "install": caller.install[:12],
            "feature": feature if feature in FEATURES else "unknown",
            "logical_model": checked.logical,
            "input_kind": "image" if checked.pictures else "no_image",
            "image_count": len(checked.pictures),
            "output_format": "json_schema" if "format" in checked.body.get("output_config", {}) else "default",
            "provider": lab,
            "model": model,
            "build": _build(request.headers.get("x-gateway-build", "")),
            "app_version": _app_version(request.headers.get("user-agent", "")),
        }
        if caller.app.is_alpha:
            record["app_channel"] = "alpha"

        try:
            model, lab, body, held = await self._reserve_route(
                checked, caller, record, only=only
            )
        except messages.BadRequest as exc:
            words = f"{MARK_UNSUITABLE}: {exc}" if picked else str(exc)
            raise Problem(400, "invalid_request_error", words, reason=str(exc)) from None
        except CapReached as exc:
            record |= {
                "outcome": "cap_reached",
                "cap": exc.which,
                "status": 429,
                "total_ms": _since(began),
            }
            _log("cap_reached", **only_listed(record))
            if self.cap_trace_limit.allow(caller.install):
                self.spawn(self._trace(caller.app.experiment, record, began_ns))
            raise Problem(
                429, "rate_limit_error", f"{MARK_CAP}: the spending limit is used up"
            ) from None
        except Unsure as exc:
            # The lab is not called, so whatever was written is given back.
            self.spawn(self._settle(exc.reservation, 0))
            raise

        call: messages.Call | None = None
        # Time the logical provider operation, including its sign-in. The
        # gateway's own approval and spending checks finished before this.
        provider_start = time.perf_counter()
        record["provider_offset_us"] = round((provider_start - began) * 1_000_000)
        record["requested_model"] = providers.split_model(model)[1]

        def provider_done() -> None:
            if "provider_us" in record:
                return
            record["provider_us"] = round((time.perf_counter() - provider_start) * 1_000_000)
            if call is not None:
                if (chunk := call.reply.first_chunk) is not None:
                    record["first_chunk_us"] = round((chunk - provider_start) * 1_000_000)
                if (text := call.reply.first_text) is not None:
                    record["first_text_ms"] = round((text - began) * 1000)

        try:
            async with self._until(deadline):
                call = await self._call(model, body)
                await call.start()
        except BaseException as exc:
            provider_done()
            # Nothing was billed when we never got as far as calling, or when
            # the lab plainly refused. Otherwise the reservation stays.
            free = not exc.billed if isinstance(exc, messages.Refused) else call is None
            if free:
                await asyncio.shield(self.spawn(self._settle(held, 0)))
            if call is not None:
                await call.close()
            if not isinstance(exc, Exception):
                raise  # the request was cancelled
            problem = self._refusal(exc, lab, pause_routes=test_model is None)
            record |= {
                "outcome": _reason(exc),
                "status": problem.status,
                "cost_basis": "real" if free else "reserved",
                "total_ms": _since(began),
            }
            if free:
                record["cost_micros"] = 0
            if record["outcome"] == "internal_error":
                _log("internal_error", request_id=request_id, error=type(exc).__name__)
            if call is not None:
                record["lab_request_id"] = call.reply.lab_request_id
            _log("call", **only_listed(record))
            self.spawn(self._trace(caller.app.experiment, record, began_ns))
            raise problem from None

        record["first_event_ms"] = _since(began)
        # What stands if the phone goes away in the middle. The reserved amount is
        # never recorded: it is a ceiling, not a price.
        record |= {"outcome": "phone_left", "status": 200, "cost_basis": "reserved"}
        frames = self._relay(call, held, model, record, deadline, request_id, provider_done)

        async def after() -> None:
            provider_done()
            await frames.aclose()
            await call.close()
            if record["cost_basis"] == "reserved":
                await self._correct(call.reply, held, model, record)
            record.update(_facts(call.reply, model), total_ms=_since(began))
            _log("call", **only_listed(record))
            await self._trace(caller.app.experiment, record, began_ns)

        return _Reply(
            frames,
            lambda: self.spawn(after()),
            lambda: self._until(float("inf"), SEND_SECONDS),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Request-Id": request_id},
        )

    def _ready(self, checked: messages.Checked, model: str) -> tuple[bytes, int]:
        """The request in the lab's own form, and how many tokens its prompt can be."""
        lab, _ = providers.split_model(model)
        if lab == "anthropic":
            return checked.ready(model)
        return (gemini if lab == "google" else responses).ready(checked, model)

    async def _call(self, model: str, body: bytes) -> messages.Call:
        """Sign in at the lab and get the call ready. Nothing is sent to a model yet."""
        lab, name = providers.split_model(model)
        if lab == "anthropic":
            claude, token = await self.tokens.anthropic()
            return messages.claude(self.client, claude, token, body)
        if lab == "google":
            google, token = await self.tokens.google()
            return gemini.Call(self.client, google, token, body, name)
        config, token = await (
            self.tokens.openai() if lab == "openai" else self.tokens.foundry()
        )
        return responses.Call(self.client, config, token, body, lab)

    async def _relay(
        self,
        call: messages.Call,
        held: Reservation,
        model: str,
        record: dict[str, Any],
        deadline: float,
        request_id: str,
        provider_done: Callable[[], None],
    ) -> AsyncGenerator[bytes]:
        events = call.frames()
        try:
            while True:
                # The limit covers waiting for the lab, not sending to the
                # phone, so there is always a chance to say what happened.
                async with self._until(deadline):
                    item = await anext(events, None)
                if item is None:
                    return
                kind, frame = item
                if kind == "message_stop":
                    provider_done()
                    # Settled before the last event goes out: the phone may
                    # hang up the moment it has it.
                    record["outcome"] = "no_count"
                    if call.reply.counted:
                        stop = call.reply.stop_reason or "no_stop_reason"
                        record["outcome"] = "ok" if stop in GOOD_ENDS else stop
                        cost = prices.cost(model, call.reply.tokens)
                        record |= {"cost_micros": cost, "cost_basis": "real"}
                        await asyncio.shield(self.spawn(self._settle(held, cost)))
                yield frame
        except (messages.Cut, TimeoutError) as exc:
            provider_done()
            # Never just end: the app would take a short answer for a whole one.
            stopping = asyncio.get_running_loop().time() >= self._stop_at
            limit = "stopping" if stopping else "time_limit"
            record["outcome"] = exc.kind if isinstance(exc, messages.Cut) else limit
            # Name the company only when it is the one that stopped.
            who = "the answer" if stopping else f"provider {record['provider']}"
            error = _envelope("api_error", f"{MARK_CUT}: {who} stopped early", request_id)
            yield b"event: error\ndata: " + json.dumps(error).encode() + b"\n\n"
        except Exception as exc:  # noqa: BLE001 - the server would log its message
            provider_done()
            _log("internal_error", request_id=request_id, error=type(exc).__name__)
            record["outcome"] = "internal_error"
            error = _envelope("api_error", f"{MARK_CUT}: the answer stopped early", request_id)
            yield b"event: error\ndata: " + json.dumps(error).encode() + b"\n\n"

    async def _correct(
        self, reply: messages.Reply, held: Reservation, model: str, record: dict[str, Any]
    ) -> None:
        """For a reply that did not end normally: use the final count if it came.
        Without one the full amount stands, unless more is already known to be spent."""
        cost = prices.cost(model, reply.tokens)
        final = reply.counted and reply.stop_reason is not None
        if final:
            record |= {"cost_micros": cost, "cost_basis": "real"}
        if final or cost > held.amount:
            await self._settle(held, cost)

    async def _settle(self, held: Reservation, cost: int) -> None:
        """When it fails, it is tried again in the background."""
        if await self._settled(held, cost):
            return

        async def later() -> None:
            for seconds in SETTLE_AGAIN:
                await asyncio.sleep(seconds)
                if await self._settled(held, cost):
                    return
            # The full amount stays, which is the safe side.
            _log("unsettled", row=held.id)

        self.spawn(later())

    async def _settled(self, held: Reservation, cost: int) -> bool:
        try:
            await self.ledger.settle(held, cost)
            return True
        except Exception as exc:  # noqa: BLE001 - the reply is already paid for
            _log("settle_failed", row=held.id, error=type(exc).__name__)
            return False

    async def _trace(self, experiment: str | None, record: dict[str, Any], began_ns: int) -> None:
        if experiment is None:
            return
        try:
            async with asyncio.timeout(60):
                await self.traces.write(experiment, only_listed(record), began_ns, time.time_ns())
        except Exception as exc:  # noqa: BLE001 - a trace never matters to a call
            _log("trace_failed", request_id=record["request_id"], error=type(exc).__name__)

    async def reports(
        self, experiment: str, reports: list[tuple[dict[str, Any], int, int]]
    ) -> None:
        """After the reply. A report that cannot be written is lost, like a trace."""
        try:
            async with asyncio.timeout(60):
                for record, start_ns, end_ns in reports:
                    await self.traces.write(experiment, only_listed(record), start_ns, end_ns)
        except Exception as exc:  # noqa: BLE001
            _log("trace_failed", error=type(exc).__name__)

    def _refusal(self, exc: Exception, lab: str, *, pause_routes: bool) -> Problem:
        if isinstance(exc, TimeoutError):
            if asyncio.get_running_loop().time() >= self._stop_at:
                return _unavailable("the gateway is restarting", 504)
            return _unavailable(f"provider {lab} did not answer in time", 504)
        if isinstance(exc, providers.ProviderError):
            # The lab's own sign-in, before the call.
            if exc.status == 429:
                return Problem(429, "rate_limit_error", f"provider {lab} is busy")
            said_no = exc.status == 400 or exc.status in REFUSALS
            return _unavailable(f"provider {lab} {'refused' if said_no else 'did not answer'}")
        if not isinstance(exc, messages.Refused):
            # Our own sign-in or a fault here. The lab was never asked, so it is not named.
            return _unavailable("the gateway could not prepare the request")
        if exc.status == 401:
            self.tokens.forget(lab)
        busy = exc.status in (429, 529) or exc.kind in ("overloaded_error", "rate_limit_error")
        if exc.kind in ("enforced_spend_limit_reached", "billing_error"):
            busy = False
        if busy:
            retry = exc.retry_after or ""
            if self.routes and pause_routes:
                # Future requests only. Bound the wait and never retry the failed prompt.
                seconds = int(retry) if re.fullmatch(r"[0-9]{1,5}", retry) else 60
                until = self.clock() + timedelta(seconds=max(1, min(3600, seconds)))
                self.paused_until[lab] = max(until, self.paused_until.get(lab, until))
            headers = {"Retry-After": retry} if retry.isascii() and retry.isdigit() else {}
            if exc.status == 429 or exc.kind == "rate_limit_error":
                return Problem(429, "rate_limit_error", f"provider {lab} is busy", headers)
            return Problem(529, "overloaded_error", f"provider {lab} is busy", headers)
        if exc.status in (400, 413) and exc.kind in ("invalid_request_error", "request_too_large"):
            # This is also how the lab says that its own monthly limit is used
            # up. The two cannot be told apart without reading its message.
            return Problem(400, "invalid_request_error", f"provider {lab} refused the request")
        # The app tells these two apart by the words after the lab's name.
        said_no = exc.status in REFUSALS or exc.kind in ("billing_error", "enforced_spend_limit_reached")
        return _unavailable(f"provider {lab} {'refused' if said_no else 'did not answer'}", 502)


class _Reply(StreamingResponse):
    """A streamed reply that always runs `after`: once the reply is sent and
    closed, as soon as the phone hangs up, or when the container has to stop."""

    def __init__(
        self,
        content: AsyncGenerator[bytes],
        after: Callable[[], asyncio.Task[None]],
        limit: Callable[[], AbstractAsyncContextManager[None]],
        **options: Any,
    ) -> None:
        super().__init__(content, **options)
        self._after = after
        self._limit = limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            async with self._limit():
                await super().__call__(scope, receive, send)
        except (ClientDisconnect, TimeoutError):
            pass
        finally:
            # Waited for, so that the platform sees the request as still running.
            await asyncio.shield(self._after())


def _facts(reply: messages.Reply, model: str) -> dict[str, Any]:
    tokens = reply.tokens
    facts = {
        "lab_request_id": reply.lab_request_id,
        # The lab may add a date to the name we asked for.
        "model": model if re.fullmatch(re.escape(model) + _DATE, reply.model or model) else "other",
        "stop_reason": reply.stop_reason,
    }
    # A count that did not come is left out: a 0 would look like a real one.
    if tokens.prompt:
        facts["input_tokens"] = tokens.prompt
        for key, field in (("cache_read_input_tokens", "cache_read_tokens"),
                           ("cache_creation_input_tokens", "cache_write_tokens")):
            count = reply.usage.get(key)
            if type(count) is int and count >= 0:
                facts[field] = count
        if "cache_read_tokens" in facts:
            facts["prompt_cache"] = "hit" if tokens.cache_read else "miss"
    if reply.counted:
        facts["output_tokens"] = tokens.output
    return facts


def _reason(exc: Exception) -> str:
    if isinstance(exc, messages.Refused):
        return exc.kind
    if isinstance(exc, TimeoutError):
        return "time_limit"
    if isinstance(exc, identity.IdentityError):
        return exc.reason
    if isinstance(exc, providers.ProviderError):
        return f"{exc.stage}_{exc.kind}"
    return "internal_error"


def _since(began: float) -> int:
    return round((time.perf_counter() - began) * 1000)


def _too_many(who: str) -> Problem:
    return Problem(
        429, "rate_limit_error", "too many requests", {"Retry-After": "60"}, f"too_many_{who}"
    )


def _address(request: Request) -> str:
    """Who is asking, for the request limit only; never logged. The platform's
    front door adds the caller's address last, after anything the caller made up."""
    mode = os.environ.get("GATEWAY_CLIENT_ADDRESS", "azure")
    if mode == "cloudflare":
        values = request.headers.getlist("cf-connecting-ip")
        if len(values) == 1 and "%" not in values[0]:
            try:
                ip = ipaddress.ip_address(values[0])
                return str(getattr(ip, "ipv4_mapped", None) or ip)
            except ValueError:
                pass
        raise Problem(400, "invalid_request_error", "invalid client address")
    if mode != "azure":
        raise _unavailable("the gateway is not set up")
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return forwarded[:64] or (request.client.host if request.client else "")


def _check_test_message(checked: messages.Checked) -> None:
    """Keep a provider check to one small text request on the usual paid path."""
    body = checked.body
    turns = body["messages"]
    text = turns[0].get("content")
    if (
        set(body) != {"model", "stream", "messages", "max_tokens"}
        or not 16 <= checked.max_tokens <= 128
        or len(turns) != 1
        or turns[0] != {"role": "user", "content": text}
        or not isinstance(text, str)
        or not 1 <= len(text) <= 256
    ):
        raise messages.BadRequest("use one short user message and 16 to 128 output tokens")


def _app_version(agent: str) -> str | None:
    """The app's own version, from the User-Agent of Anthropic's Swift package."""
    match = _APP_VERSION.search(agent[:300])
    return match.group(1)[:20] if match else None


def _build(value: str) -> str:
    """The app's build, such as 20261226.259. Nothing else fits."""
    return value if _BUILD.fullmatch(value) else "unknown"


async def _body(request: Request, limit: int) -> bytes:
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_SECONDS):
            async for piece in request.stream():
                body += piece
                if len(body) > limit:
                    raise Problem(
                        413, "request_too_large", "the request is too large", reason="too_large"
                    )
    except (TimeoutError, ClientDisconnect):
        raise Problem(
            408, "invalid_request_error", "the request did not arrive", reason="did_not_arrive"
        ) from None
    return bytes(body)


async def _fields(request: Request, limit: int = SIGN_IN_BYTES) -> dict[str, Any]:
    raw = await _body(request, limit)
    try:
        value = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise Problem(
            400, "invalid_request_error", "the body is not a JSON object", reason="not_json"
        )
    return value


# ---------------------------------------------------------------- the routes

router = APIRouter()
Work = Callable[[Gateway, Request, str], Coroutine[Any, Any, Response]]


def _get(app: Any) -> Gateway | None:
    """The one gateway of this process, made on first use. None when switched off."""
    if getattr(app.state, "gateway", None) is None:
        settings = Settings.from_env(os.environ)
        if settings is None:
            return None
        client = httpx.AsyncClient(
            transport=app.state.transport,
            # Read: the longest silence inside a reply. Anthropic sends pings.
            timeout=httpx.Timeout(60.0, connect=10.0),
            follow_redirects=False,
            trust_env=False,
        )
        app.state.gateway = Gateway(settings, client)
    return app.state.gateway


async def _answer(request: Request, step: str, work: Work) -> Response:
    request_id = f"gw_{uuid.uuid4().hex}"
    gateway: Gateway | None = None
    try:
        try:
            gateway = _get(request.app)
        except providers.ConfigError as exc:
            _log(
                "not_configured", request_id=request_id, missing=exc.missing, invalid=exc.invalid
            )
            raise _unavailable("the gateway is not set up") from None
        if gateway is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            return await work(gateway, request, request_id)
        except signin.Revoked:
            raise Problem(
                403,
                "permission_error",
                f"{MARK_REVOKED}: this install was turned off",
                reason="revoked",
            ) from None
        except signin.TooMany:
            raise _too_many("new_installs" if step == "register" else "challenges") from None
        except StoreError:
            _log("store_failed", request_id=request_id)
            raise _unavailable("the gateway could not reach its records") from None
    except Problem as problem:
        if gateway is not None:
            gateway.refused(request, step, problem, request_id)
        status, headers = problem.status, problem.headers
        body = _envelope(problem.kind, problem.message, request_id)
    except Exception as exc:  # noqa: BLE001 - the last line of defence
        # The class name only: a message could hold part of a request.
        _log("internal_error", request_id=request_id, error=type(exc).__name__)
        status, headers = 500, {}
        body = _envelope("api_error", f"{MARK_UNAVAILABLE}: something went wrong", request_id)
    return JSONResponse(
        body,
        status_code=status,
        headers={**headers, "Cache-Control": "no-store", "X-Request-Id": request_id},
    )


def _json(body: dict[str, Any]) -> Response:
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


async def _challenge(gateway: Gateway, request: Request, request_id: str) -> Response:
    if not gateway.sign_in_limit.allow(_address(request)):
        raise _too_many("address")
    fields = await _fields(request)
    try:
        text = gateway.signin.challenge(fields.get("key_id"))
    except attest.AttestError:
        raise Problem(
            400, "invalid_request_error", "key_id is not a key ID", reason="key_id"
        ) from None
    return _json({"challenge": text, "expires_in": signin.CHALLENGE_SECONDS})


async def _register(gateway: Gateway, request: Request, request_id: str) -> Response:
    if not gateway.sign_in_limit.allow(_address(request)):
        raise _too_many("address")
    fields = await _fields(request)
    try:
        await gateway.signin.register(
            fields.get("key_id"), fields.get("attestation"), fields.get("challenge")
        )
    except attest.AttestError as exc:
        raise Problem(
            400, "invalid_request_error", "the attestation was refused", reason=exc.reason
        ) from None
    _log("registered", request_id=request_id)
    return Response(status_code=204)


async def _session(gateway: Gateway, request: Request, request_id: str) -> Response:
    if not gateway.sign_in_limit.allow(_address(request)):
        raise _too_many("address")
    fields = await _fields(request)
    try:
        token = await gateway.signin.session(
            fields.get("key_id"), fields.get("assertion"), fields.get("challenge")
        )
    except signin.UnknownKey:
        raise Problem(
            401,
            "authentication_error",
            f"{MARK_UNKNOWN_KEY}: register this key first",
            reason="unknown_key",
        ) from None
    except attest.AttestError as exc:
        raise Problem(
            401, "authentication_error", "the sign-in was refused", reason=exc.reason
        ) from None
    return _json({"token": token, "expires_in": signin.SESSION_SECONDS})


async def _status(gateway: Gateway, request: Request, request_id: str) -> Response:
    caller = await gateway.caller(request)
    spent = await gateway.ledger.status(caller.app, caller.install)
    return _json(
        {
            name: {"spent_usd": row["spent"] / 1e6, "limit_usd": row["cap"] / 1e6}
            for name, row in spent.items()
        }
    )


async def _models(gateway: Gateway, request: Request, request_id: str) -> Response:
    """What may be picked in the app's settings. Costs nothing."""
    await gateway.caller(request, phone_only=True)
    settings = gateway.settings
    return _json({
        "default": settings.default_model,
        "models": [
            {
                "id": model,
                "name": prices.NAMES[model],
                "company": prices.COMPANIES[providers.split_model(model)[0]],
                # US dollars per million tokens, for a prompt of ordinary length.
                "input_usd": prices.PRICES[model].rates.input / 1000,
                "cached_usd": prices.PRICES[model].rates.cache_read / 1000,
                "output_usd": prices.PRICES[model].rates.output / 1000,
            }
            for model in settings.choices
        ],
    })


async def _usage(gateway: Gateway, request: Request, request_id: str) -> Response:
    """How answers from the phone's own model went (usage.py). Costs no model money."""
    caller = await gateway.caller(request, phone_only=True)
    if not gateway.usage_limit.allow(caller.install):
        raise _too_many("usage")
    fields = await _fields(request, usage.BODY_BYTES)
    events = fields.get("events")
    if not isinstance(events, list) or len(events) > usage.MOST:
        raise Problem(
            400, "invalid_request_error", f"events must be a list of {usage.MOST} at most",
            reason="events",
        )  # fmt: skip
    read = [usage.read(event, time.time()) for event in events]
    reports = [report for report in read if report is not None]
    build = _build(request.headers.get("x-gateway-build", ""))
    for record, _, _ in reports:
        record |= {"app": caller.app.name, "install": caller.install[:12], "build": build}
        if caller.app.is_alpha:
            record["app_channel"] = "alpha"
    if reports and caller.app.experiment is not None:
        gateway.spawn(gateway.reports(caller.app.experiment, reports))
    _log("usage", request_id=request_id, app=caller.app.name, taken=len(reports),
         ignored=len(events) - len(reports))  # fmt: skip
    return Response(status_code=204)


@router.post("/attest/challenge")
async def challenge(request: Request) -> Response:
    return await _answer(request, "challenge", _challenge)


@router.post("/attest/register")
async def register(request: Request) -> Response:
    return await _answer(request, "register", _register)


@router.post("/session")
async def session(request: Request) -> Response:
    return await _answer(request, "session", _session)


@router.get("/status")
async def status(request: Request) -> Response:
    return await _answer(request, "status", _status)


@router.get("/models")
async def models(request: Request) -> Response:
    return await _answer(request, "models", _models)


@router.post("/ai-gateway/anthropic/v1/messages")
async def model_call(request: Request) -> Response:
    return await _answer(request, "call", Gateway.model_call)


async def _voice_input(gateway: Gateway, request: Request) -> tuple[speech.Speech, signin.Caller, str]:
    service = gateway.speech
    if service is None:
        raise Problem(404, "not_found_error", "speech is off")
    caller = await gateway.caller(request, phone_only=True)
    if caller.app.name != service.config.app:
        raise Problem(403, "permission_error", "speech is not available to this app")
    raw = await _body(request, 20_000)
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or set(payload) != {"text"}:
            raise ValueError
        text = payload["text"]
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > speech.MAX_BYTES:
            raise ValueError
    except (ValueError, RecursionError):
        raise Problem(400, "invalid_request_error", "send one short reply") from None
    return service, caller, text


async def _speak(gateway: Gateway, request: Request, request_id: str) -> Response:
    service, caller, text = await _voice_input(gateway, request)
    try:
        async with asyncio.timeout(25):
            audio = await service.render(caller.install, text)
    except CapReached as exc:
        # Only the shared free allowance may present the optional paid choice.
        # Never promote a provider failure or a single phone's throttle.
        headers = {"Cache-Control": "no-store"}
        offers = gateway.voice_offers
        if exc.which == "speech" and offers.limit:
            # Without the records there is no offer. The answer stays the usual one.
            with contextlib.suppress(StoreError):
                if await gateway.ledger.can_offer_voice(
                    caller.app, caller.install, realtime_voice.RESERVE, offers.limit
                ):
                    headers.update(offers.issue(caller.install, text))
        raise Problem(
            429, "rate_limit_error", f"{MARK_CAP}: the voice limit is used up", headers=headers
        ) from None
    except (TimeoutError, identity.IdentityError, providers.ProviderError, speech.Unavailable, httpx.HTTPError):
        raise _unavailable("speech is unavailable") from None
    return Response(audio, media_type="audio/mpeg", headers={
        "Cache-Control": "no-store", "X-Request-Id": request_id,
    })


@router.post("/ai-gateway/tts/v1/speak")
async def speak(request: Request) -> Response:
    return await _answer(request, "speech", _speak)


@router.post("/usage")
async def usage_reports(request: Request) -> Response:
    return await _answer(request, "usage", _usage)


async def _read_realtime(gateway: Gateway, request: Request, request_id: str) -> Response:
    offers = gateway.voice_offers
    if not offers.limit:
        raise Problem(404, "not_found_error", "this voice is off")
    service, caller, text = await _voice_input(gateway, request)
    codes = request.headers.getlist(realtime_voice.OFFER)
    if len(codes) != 1 or not offers.take(caller.install, codes[0], text):
        raise Problem(403, "permission_error", "ask to read this reply again")

    began, began_ns = time.perf_counter(), time.time_ns()
    record: dict[str, Any] = {
        "request_id": request_id,
        "app": caller.app.name,
        "install": caller.install[:12],
        "feature": "read_aloud",
        "logical_model": "openai-voice",
        "provider": "openai",
        "model": f"openai/{realtime_voice.MODEL}",
        "build": _build(request.headers.get("x-gateway-build", "")),
        "app_version": _app_version(request.headers.get("user-agent", "")),
        "cost_micros": 0,
        "cost_basis": "real",
    }
    if caller.app.is_alpha:
        record["app_channel"] = "alpha"

    def note(outcome: str, status: int, event: str = "call") -> None:
        """One line and one trace for each accepted offer. Never the words or the offer."""
        record.update(outcome=outcome, status=status, total_ms=_since(began))
        _log(event, **only_listed(record))
        gateway.spawn(gateway._trace(caller.app.experiment, record, began_ns))

    try:
        async with asyncio.timeout(VOICE_READY_SECONDS):
            spent = await service.shared_limit_reached(text)
            if spent:
                _, token = await gateway.tokens.openai()
    except (TimeoutError, identity.IdentityError, providers.ConfigError, providers.ProviderError,
            httpx.HTTPError) as exc:
        note("not_set_up" if isinstance(exc, providers.ConfigError) else _reason(exc), 503)
        raise _unavailable("speech is unavailable") from None
    except StoreError:
        note("store_failed", 503)
        raise
    if not spent:
        note("free_again", 409)
        raise Problem(409, "invalid_request_error", "the free voice is available again")
    if await request.is_disconnected():
        note("phone_left", 503)
        raise _unavailable("speech is unavailable")

    # Outside every time limit, like a model call: a limit that ran out while the
    # records are written would leave a hold that nothing gives back.
    try:
        held = await gateway.ledger.reserve(
            uuid.uuid4().hex, caller.app, caller.install, "openai", realtime_voice.RESERVE,
            voice_month_cap=offers.limit,
        )
    except CapReached as exc:
        record["cap"] = exc.which
        note("cap_reached", 429, "cap_reached")
        raise Problem(429, "rate_limit_error", f"{MARK_CAP}: the voice limit is used up") from None
    except Unsure as exc:
        # Storage may have written the hold. No request went to the model.
        gateway.spawn(gateway._settle(exc.reservation, 0))
        note("store_failed", 503)
        raise
    except StoreError:
        note("store_failed", 503)
        raise

    reading = realtime_voice.Reading()
    audio = None
    try:
        async with asyncio.timeout(VOICE_SECONDS):
            audio = await reading.render(token, text)
    except TimeoutError:
        reading.outcome = "time_limit"
    except speech.Unavailable:
        if reading.outcome == "sign_in_refused":
            gateway.tokens.forget("openai")
    finally:
        await asyncio.shield(gateway.spawn(gateway._settle(held, reading.cost)))
        if reading.cost == realtime_voice.RESERVE:
            # A ceiling, not a price. The limits count it, and the record says so.
            del record["cost_micros"]
            record["cost_basis"] = "reserved"
        else:
            record["cost_micros"] = reading.cost
        note(reading.outcome, 503 if audio is None else 200)
    if audio is None:
        raise _unavailable("speech is unavailable")
    return Response(audio, media_type="audio/wav", headers={
        "Cache-Control": "no-store", "X-Request-Id": request_id,
    })


@router.post("/ai-gateway/tts/v1/realtime")
async def read_realtime(request: Request) -> Response:
    return await _answer(request, "speech", _read_realtime)
