"""The gateway on this machine, for development only.

    make dev        http://127.0.0.1:8080, answering from Ollama

It is the real gateway's code with three things swapped: a local model in
place of the labs (ollama.py), memory in place of the table, and a file in
place of the traces. And one thing added: a sign-in that asks for no proof,
because Apple gives the iOS Simulator no way to prove anything.

None of this is in the deployed service. The container image is built from
service/ alone, so this folder is never copied into it.

Settings, all optional:
    OLLAMA_URL      where Ollama listens. Must be this machine.
    DEV_MODEL       the model that answers, as Ollama names it.
    DEV_MODELS      JSON: another model for a feature, {"my-app-ask": "qwen3:14b"}.
    DEV_RECORDS     the file the records go to.
    DEV_PHONE_LOGIN whose own devices may sign in through Tailscale. Set by
                    "make dev-phone" (tools/dev_phone.py); without it only
                    this machine may.
"""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response

from service import app as hosted
from service import gateway, messages, prices, signin
from service.gateway import Problem
from service.settings import LOGICAL, App, Settings
from service.storage import MemoryStore, Write

from . import ollama

SESSION_PATH = "/dev/session"
THIS_MACHINE = frozenset({"127.0.0.1", "::1", "localhost"})
# Any of these means the request came through something else on this machine.
# Tailscale puts them on what it passes on, and takes them off what arrives:
# https://tailscale.com/kb/1312/serve, "Identity headers", read 27 December 2026.
# The last two are in its source only (ipn/ipnlocal/serve.go).
LOGIN = "tailscale-user-login"
PUBLIC = "tailscale-funnel-request"
PASSED_ON = (LOGIN, PUBLIC, "x-forwarded-for", "x-forwarded-host", "forwarded")
FREE = prices.Price(prices.Rates(0, 0, 0, 0, 0))
# Nothing costs anything here, so the limits only have to be out of the way.
PLENTY = 1_000_000_000_000


class _AnyFeature(frozenset[str]):
    """Every feature name. A new feature in an app needs no change here."""

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and LOGICAL.fullmatch(name) is not None


class _Models(dict[str, str]):
    """The model for a feature: the one named for it, or else the usual one."""

    def __init__(self, usual: str, named: Mapping[str, str]) -> None:
        super().__init__(named)
        self.usual = usual

    def __missing__(self, feature: str) -> str:
        return self.usual


class Records:
    """One line of JSON for each call, in a file. The same fields as a trace."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def write(self, experiment: str, record: dict[str, Any], start_ns: int, end_ns: int) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"start_ns": start_ns, "end_ns": end_ns, **record}) + "\n")


class DevGateway(gateway.Gateway):
    def __init__(self, client: httpx.AsyncClient, env: Mapping[str, str]) -> None:
        self.ollama_url = (env.get("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
        where = urlsplit(self.ollama_url)
        if where.scheme != "http" or where.hostname not in THIS_MACHINE:
            # Nothing an app sends here may leave the machine.
            raise ValueError("OLLAMA_URL must be http on this machine")
        named = json.loads(env.get("DEV_MODELS") or "{}")
        if not isinstance(named, dict) or not all(isinstance(m, str) for m in named.values()):
            raise ValueError("DEV_MODELS must be a JSON object of names")
        usual = env.get("DEV_MODEL") or "llama3.1:8b"
        # Ollama can pass a request on to its own servers for a model it hosts.
        # Those are named "...cloud" today. Ollama's pages give no sure sign of
        # one, so this catches the usual case only: docs/DEV.md says how to
        # switch that part of Ollama off.
        if any("cloud" in name.lower() for name in (usual, *named.values())):
            raise ValueError("a model that Ollama hosts would send requests off this machine")
        settings = Settings(
            apps={},
            models=_Models(f"ollama/{usual}", {f: f"ollama/{m}" for f, m in named.items()}),
            storage_account="dev",
            table="dev",
            install_day_cap=PLENTY,
            install_month_cap=PLENTY,
            provider_month_cap=PLENTY,
            new_installs_per_day=10_000,
            max_output_tokens=16_000,
            max_body_bytes=8_000_000,
        )
        self.phone_login = env.get("DEV_PHONE_LOGIN") or None
        records = Records(Path(env.get("DEV_RECORDS") or ".dev/records.jsonl"))
        super().__init__(settings, client, MemoryStore(), records)
        now = lambda: datetime.now(UTC)  # noqa: E731
        self.call_limit = signin.RateLimit(100_000, 100_000, now)
        self.install_limit = signin.RateLimit(100_000, 100_000, now)
        self.usage_limit = signin.RateLimit(100_000, 100_000, now)

    async def warm(self) -> None:
        """There are no tokens to fetch."""

    def _ready(self, checked: messages.Checked, model: str) -> tuple[bytes, int]:
        prices.PRICES.setdefault(model, FREE)
        return ollama.ready(checked, model)

    async def _call(self, model: str, body: bytes) -> messages.Call:
        return ollama.Call(self.client, self.ollama_url, body, model)

    async def sign_in(self, name: str, install: str) -> str:
        """A session for whoever asks. The token works like a real one."""
        self.settings.apps.setdefault(name, App(name, f"DEVELOPING.{name}", _AnyFeature(), PLENTY, "0"))
        secret = secrets.token_urlsafe(32)
        row = {
            "app": name,
            "revoked": False,
            "category": "dev",
            "token_hash": signin._hash(secret),
            "token_expires": int(datetime.now(UTC).timestamp()) + signin.SESSION_SECONDS,
        }
        found = await self.store.get(signin.PARTITION, install)
        await self.store.commit(signin.PARTITION, [Write(install, row, found and found.version)])
        return f"{install}.{secret}"


def _may_sign_in(request: Request, phone_login: str | None) -> bool:
    """This machine, or the owner's own device through Tailscale. Never the internet."""
    if not any(name in request.headers for name in PASSED_ON):
        # The address asked for as well: a web page whose own name was pointed at
        # this machine also comes from here, but asks for that name.
        here = request.client is not None and request.client.host in THIS_MACHINE
        return here and request.url.hostname in THIS_MACHINE
    if phone_login is None or PUBLIC in request.headers:
        return False
    return request.headers.getlist(LOGIN) == [phone_login]


async def _session(running: gateway.Gateway, request: Request, request_id: str) -> Response:
    assert isinstance(running, DevGateway)
    if not _may_sign_in(request, running.phone_login):
        raise Problem(404, "not_found_error", "not found", reason="not_allowed_here")
    fields = await gateway._fields(request)
    name, install = fields.get("app"), fields.get("install")
    if not isinstance(name, str) or not LOGICAL.fullmatch(name):
        raise Problem(400, "invalid_request_error", "app is not an app's name", reason="app")
    if not isinstance(install, str) or len(install) != 64 or set(install) - set("0123456789abcdef"):
        raise Problem(400, "invalid_request_error", "install must be 64 hex digits", reason="install")
    token = await running.sign_in(name, install)
    return gateway._json({"token": token, "expires_in": signin.SESSION_SECONDS})


def build(transport: httpx.AsyncBaseTransport | None = None, env: Mapping[str, str] | None = None) -> FastAPI:
    """An app of its own, so the hosted one never gains the extra path."""
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False,
        lifespan=hosted._lifespan,
    )  # fmt: skip
    app.include_router(gateway.router)
    app.add_api_route("/healthz", hosted.healthz, methods=["GET"])

    @app.post(SESSION_PATH)
    async def session(request: Request) -> Response:
        return await gateway._answer(request, "session", _session)

    client = httpx.AsyncClient(
        transport=transport,
        # A model that is not loaded yet can take a while to say its first word.
        timeout=httpx.Timeout(120.0, connect=5.0),
        follow_redirects=False,
        trust_env=False,
    )
    app.state.transport = transport
    app.state.gateway = DevGateway(client, os.environ if env is None else env)
    return app
