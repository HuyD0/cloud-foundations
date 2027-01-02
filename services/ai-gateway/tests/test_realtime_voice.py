"""Offline speech switch tests. Endpoints, credentials, events and audio are fake."""

import asyncio
import base64
import io
import json
import logging
import wave
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiohttp import web

from service import credits, gateway as gw
from service import realtime_voice as rt
from service.allowance import Balance
from service.ledger import CapReached, Ledger, Unsure
from service.speech import Unavailable
from service.storage import MemoryStore, StoreError
from service.traces import only_listed
from test_gateway import lines
from test_speech import URL, apple, auth, make, voice  # noqa: F401

pytestmark = pytest.mark.anyio
PAID = "/ai-gateway/tts/v1/realtime"
TEXT = "Keep the warehouse at 10 minutes."
MONEY = "DRILL_OPENAI_VOICE_MONTH_USD"


class Socket:
    def __init__(self):
        self.sent = []
        self.events = [
            {"type": "session.created"},
            {"type": "response.created", "response": {"id": "r"}},
            {"type": "response.output_audio.delta", "response_id": "r",
             "delta": base64.b64encode(b"\x00\x01" * 24).decode()},
            {"type": "response.output_audio.done", "response_id": "r"},
            {"type": "response.output_audio_transcript.done", "response_id": "r",
             "transcript": TEXT},
            {"type": "response.done", "response": {
                "id": "r", "status": "completed",
                "usage": {"input_tokens": 10, "output_tokens": 15,
                          "output_token_details": {"audio_tokens": 10}},
            }},
        ]

    async def receive_json(self):
        if not self.events:
            raise Unavailable
        return self.events.pop(0)

    async def send_json(self, data):
        self.sent.append(data)


@pytest.fixture
async def enabled(voice, monkeypatch):
    svc = voice.gateway.speech
    monkeypatch.setattr(svc, "config", replace(svc.config, limit=len(TEXT.encode())))
    voice.gateway.voice_offers = rt.Offers(rt.budget({MONEY: "1"}))
    voice.sent = []

    async def auth_openai():
        return None, "short-lived"

    async def send(self, token, words):
        assert token == "short-lived"
        voice.sent.append(words)
        return await self.read(Socket(), words)

    monkeypatch.setattr(voice.gateway.tokens, "openai", auth_openai)
    monkeypatch.setattr(rt.Reading, "render", send)
    _, token = await voice.signed_in()
    voice.phone = auth(token)
    return voice


async def ask(w, path=URL, headers=None, text=TEXT):
    return await w.http.post(path, json={"text": text}, headers=headers or w.phone)


async def offer(w):
    assert (await ask(w)).status_code == 200
    refused = await ask(w)
    assert refused.status_code == 429 and rt.OFFER in refused.headers
    assert refused.headers["cache-control"] == "no-store"
    return {**w.phone, rt.OFFER: refused.headers[rt.OFFER]}


async def test_always_off_without_a_separate_explicit_spending_limit(voice, monkeypatch):
    for value in ("0", "abc", "0.1", "-1", "2001", "1e9", "0001"):
        assert rt.budget({MONEY: value}) == 0
    assert rt.budget({}) == voice.gateway.voice_offers.limit == 0
    svc = voice.gateway.speech
    monkeypatch.setattr(svc, "config", replace(svc.config, limit=1))
    _, token = await voice.signed_in()
    r = await ask(voice, URL, auth(token))
    assert r.status_code == 429 and rt.OFFER not in r.headers
    assert (await ask(voice, PAID, auth(token))).status_code == 404
    assert not voice.google.requests


async def test_free_first_then_a_separate_choice_once(enabled, caplog):
    w = enabled
    assert (await ask(w, PAID)).status_code == 403
    assert (await ask(w, PAID, {**w.phone, rt.OFFER: "d" * 32})).status_code == 403
    yes = await offer(w)
    assert len(w.google.syntheses()) == 1 and w.sent == []
    assert (await ask(w, PAID, {rt.OFFER: yes[rt.OFFER]})).status_code == 401
    _, second = await w.signed_in()
    assert (await ask(w, PAID, {**yes, **auth(second)})).status_code == 403
    replies = await asyncio.gather(ask(w, PAID, yes), ask(w, PAID, yes))
    assert sorted(r.status_code for r in replies) == [200, 403]
    ok = next(r for r in replies if r.status_code == 200)
    assert ok.headers["content-type"] == "audio/wav" and ok.headers["cache-control"] == "no-store"
    with wave.open(io.BytesIO(ok.content)) as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (24000, 1, 2)
    assert len(w.google.syntheses()) == 1 and w.sent == [TEXT]
    assert TEXT not in str(w.store.rows) + caplog.text
    assert yes[rt.OFFER] not in str(w.store.rows) + caplog.text
    rows = [r for (part, key), (r, _) in w.store.rows.items()
            if part == "spend" and key.startswith("voice_openai_")]
    assert rows == [{"spent": 218}]


async def test_expired_changed_and_superseded_offers_are_refused(enabled, monkeypatch):
    w = enabled
    first = await offer(w)
    new = await ask(w)
    second = {**w.phone, rt.OFFER: new.headers[rt.OFFER]}
    assert (await ask(w, PAID, first)).status_code == 403
    assert (await ask(w, PAID, second, "Another reply.")).status_code == 403
    assert (await ask(w, PAID, second)).status_code == 403
    expired = await ask(w)
    offers = w.gateway.voice_offers
    for phone, (code, digest, deadline) in offers._pending.items():
        offers._pending[phone] = (code, digest, deadline - 91)
    assert (await ask(w, PAID, {**w.phone, rt.OFFER: expired.headers[rt.OFFER]})).status_code == 403
    assert not w.sent


async def test_do_not_charge_when_google_capacity_returns(enabled, monkeypatch):
    yes = await offer(enabled)
    svc = enabled.gateway.speech
    monkeypatch.setattr(svc, "now", lambda: enabled.clock + timedelta(days=34))
    assert (await ask(enabled, PAID, yes)).status_code == 409
    assert not enabled.sent


async def test_no_upsell_on_provider_or_store_errors_or_phone_throttle(enabled, monkeypatch):
    w = enabled
    svc = w.gateway.speech
    monkeypatch.setattr(svc, "config", replace(svc.config, limit=900000))
    w.google.fail = 429
    r = await ask(w)
    assert r.status_code == 503 and rt.OFFER not in r.headers

    for error in (CapReached("speech_install"), StoreError()):
        async def fail(*args):
            raise error
        monkeypatch.setattr(svc, "render", fail)
        assert rt.OFFER not in (await ask(w)).headers
    assert not w.sent


async def test_voice_cap_is_shared_with_other_phones_and_holds_survive_failure(enabled, monkeypatch):
    w = enabled
    yes = await offer(w)
    w.gateway.voice_offers.limit = rt.RESERVE
    calls = []

    _, other = await w.signed_in()
    again = await ask(w, URL, auth(other))

    async def timeout(self, token, words):
        calls.append(1)
        socket = Socket()
        socket.events[1:] = []
        return await self.read(socket, words)

    monkeypatch.setattr(rt.Reading, "render", timeout)
    assert (await ask(w, PAID, yes)).status_code == 503
    assert rt.OFFER not in (await ask(w)).headers
    stopped = await ask(w, PAID, {**auth(other), rt.OFFER: again.headers[rt.OFFER]})
    assert stopped.status_code == 429 and rt.OFFER not in stopped.headers and calls == [1]


@pytest.mark.parametrize("case, expected", [
    ("connection", 0), ("uncertain_hold", 0), ("changed_words", 218), ("missing_usage", rt.RESERVE)
])
async def test_actual_cost_when_the_phone_cannot_play_audio(enabled, monkeypatch, case, expected):
    w = enabled
    yes = await offer(w)
    if case == "uncertain_hold":
        reserve = w.gateway.ledger.reserve

        async def unsure(*args, **kwargs):
            raise Unsure(await reserve(*args, **kwargs))

        monkeypatch.setattr(w.gateway.ledger, "reserve", unsure)

    async def fail(self, token, words):
        socket = Socket()
        if case == "connection":
            socket.events[0] = {"type": "error"}
        socket.events[4]["transcript"] = TEXT.replace("10", "20")
        if case == "missing_usage":
            del socket.events[-1]["response"]["usage"]
        return await self.read(socket, words)

    monkeypatch.setattr(rt.Reading, "render", fail)
    assert (await ask(w, PAID, yes)).status_code == 503
    await w.quiet()
    rows = [r["spent"] for (part, key), (r, _) in w.store.rows.items()
            if part == "spend" and key.startswith("voice_openai_")]
    assert rows == [expected]


async def test_two_phones_cannot_spend_the_same_last_reservation(enabled, monkeypatch):
    w = enabled
    w.gateway.voice_offers.limit = rt.RESERVE
    first = await offer(w)
    _, second = await w.signed_in()
    second = auth(second)
    second[rt.OFFER] = (await ask(w, URL, second)).headers[rt.OFFER]

    async def no_usage(self, token, words):
        w.sent.append(words)
        socket = Socket()
        del socket.events[-1]["response"]["usage"]
        return await self.read(socket, words)

    monkeypatch.setattr(rt.Reading, "render", no_usage)
    replies = await asyncio.gather(ask(w, PAID, first), ask(w, PAID, second))
    assert sorted(r.status_code for r in replies) == [200, 429]
    assert w.sent == [TEXT] and rt.OFFER not in (await ask(w)).headers


async def test_no_offer_without_room_and_the_operator_can_turn_it_back_off(enabled):
    w = enabled
    yes = await offer(w)
    w.gateway.voice_offers.limit = 0
    assert (await ask(w, PAID, yes)).status_code == 404
    w.gateway.voice_offers.limit = rt.RESERVE - 1
    refused = await ask(w)
    assert refused.status_code == 429 and rt.OFFER not in refused.headers and not w.sent


async def test_one_bounded_read_no_tools_or_history():
    socket = Socket()
    reading = rt.Reading()
    data = await reading.read(socket, TEXT)
    assert data.startswith(b"RIFF") and reading.cost == 218
    event, = socket.sent
    assert event["type"] == "response.create"
    response = event["response"]
    assert response["conversation"] == "none" and response["tools"] == []
    assert response["max_output_tokens"] == 4096
    assert response["input"][0]["content"] == [{"type": "input_text", "text": TEXT}]
    assert response["audio"]["output"]["format"] == {"type": "audio/pcm", "rate": 24000}
    assert rt._cost({"input_tokens": 128000, "output_tokens": 4096,
                     "output_token_details": {"audio_tokens": 4096}}) == 158720 <= rt.RESERVE
    assert rt._cost(None) == rt.RESERVE
    assert rt._cost({"input_tokens": 1, "output_tokens": 9, "output_token_details": {"audio_tokens": 10}}) == rt.RESERVE


@pytest.mark.parametrize("case", ["changed", "interrupted", "empty", "mixed", "missing", "wrong", "error"])
async def test_never_read_a_changed_or_partial_lesson(case):
    socket = Socket()
    if case == "changed":
        socket.events[4]["transcript"] = TEXT.replace("10", "20")
    if case == "interrupted":
        socket.events[5]["response"]["status"] = "incomplete"
    if case == "empty":
        socket.events[2]["delta"] = ""
    if case == "mixed":
        socket.events[2]["response_id"] = "second"
    if case == "missing":
        del socket.events[3]
    if case == "wrong":
        socket.events[5]["response"]["id"] = "other"
    if case == "error":
        socket.events[2] = {"type": "error", "message": TEXT}
    with pytest.raises(Unavailable):
        await rt.Reading().read(socket, TEXT)


async def test_real_socket_against_loopback_only(monkeypatch):
    seen = []

    async def endpoint(request):
        assert request.headers["Authorization"] == "Bearer local-test"
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        messages = Socket().events
        await ws.send_json(messages[0])
        seen.append(await ws.receive_json())
        for item in messages[1:]:
            await ws.send_json(item)
        await ws.close()
        return ws

    async def redirect(request):
        raise web.HTTPFound("/realtime")

    app = web.Application()
    app.router.add_get("/realtime", endpoint)
    app.router.add_get("/redirect", redirect)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        host = f"ws://127.0.0.1:{runner.addresses[0][1]}"
        monkeypatch.setattr(rt, "URL", host + "/realtime")
        reading = rt.Reading()
        clip = await reading.render("local-test", TEXT)
        assert clip.startswith(b"RIFF") and reading.cost == 218
        monkeypatch.setattr(rt, "URL", host + "/redirect")
        with pytest.raises(Unavailable):
            await rt.Reading().render("local-test", TEXT)
        assert len(seen) == 1
    finally:
        await runner.cleanup()


def spent(w):
    return [r["spent"] for (part, key), (r, _) in w.store.rows.items()
            if part == "spend" and key.startswith("voice_openai_")]


async def test_each_accepted_offer_leaves_one_line_without_the_words(enabled, monkeypatch, caplog):
    w = enabled
    caplog.set_level(logging.INFO)
    traced = []

    async def keep(experiment, record, began_ns):
        traced.append(only_listed(record))

    monkeypatch.setattr(w.gateway, "_trace", keep)
    yes = await offer(w)
    ok = await ask(w, PAID, yes)
    await w.quiet()
    line, = lines(caplog, "call")
    assert line["request_id"] == ok.headers["x-request-id"]
    assert (line["feature"], line["model"]) == ("read_aloud", "openai/" + rt.MODEL)
    assert (line["outcome"], line["status"]) == ("ok", 200)
    assert (line["cost_micros"], line["cost_basis"]) == (218, "real")
    assert [{"event": "call", **record} for record in traced] == [line]
    kept = caplog.text + json.dumps(traced)
    assert TEXT not in kept and yes[rt.OFFER] not in kept


@pytest.mark.parametrize("case, outcome, basis", [
    ("sign_in", "sign_in_refused", "real"), ("words", "changed_words", "real"),
    ("cut", "incomplete", "reserved"), ("slow", "time_limit", "reserved"),
])
async def test_a_failure_says_what_went_wrong(enabled, monkeypatch, caplog, case, outcome, basis):
    w = enabled
    caplog.set_level(logging.INFO)
    yes = await offer(w)
    forgotten = []
    monkeypatch.setattr(w.gateway.tokens, "forget", forgotten.append)
    monkeypatch.setattr(gw, "VOICE_SECONDS", 0.05)

    async def fail(self, token, words):
        socket = Socket()
        if case == "sign_in":
            self.outcome = "sign_in_refused"
            raise Unavailable
        if case == "words":
            socket.events[4]["transcript"] = TEXT.replace("10", "20")
        if case == "cut":
            socket.events[5]["response"]["status"] = "incomplete"
        if case == "slow":
            self.cost = rt.RESERVE
            await asyncio.sleep(5)
        return await self.read(socket, words)

    monkeypatch.setattr(rt.Reading, "render", fail)
    assert (await ask(w, PAID, yes)).status_code == 503
    await w.quiet()
    line, = lines(caplog, "call")
    assert (line["outcome"], line["status"], line["cost_basis"]) == (outcome, 503, basis)
    assert ("cost_micros" in line) == (basis == "real")
    assert spent(w) == [rt.RESERVE if basis == "reserved" else line["cost_micros"]]
    assert forgotten == (["openai"] if case == "sign_in" else [])


async def test_a_reached_limit_is_logged_by_name(enabled, caplog):
    w = enabled
    caplog.set_level(logging.INFO)
    yes = await offer(w)
    w.gateway.voice_offers.limit = rt.RESERVE - 1
    assert (await ask(w, PAID, yes)).status_code == 429
    line, = lines(caplog, "cap_reached")
    assert (line["cap"], line["feature"], line["cost_micros"]) == ("voice_month", "read_aloud", 0)


async def test_slow_records_never_strand_a_hold(enabled, monkeypatch):
    """The reservation is outside every time limit, so it is always settled."""
    w = enabled
    yes = await offer(w)
    monkeypatch.setattr(gw, "VOICE_READY_SECONDS", 0.05)
    monkeypatch.setattr(gw, "VOICE_SECONDS", 0.05)
    reserve = w.gateway.ledger.reserve

    async def slow(*args, **kwargs):
        held = await reserve(*args, **kwargs)
        await asyncio.sleep(0.2)
        return held

    monkeypatch.setattr(w.gateway.ledger, "reserve", slow)
    assert (await ask(w, PAID, yes)).status_code == 200
    assert spent(w) == [218]


async def test_a_slow_sign_in_holds_nothing(enabled, monkeypatch):
    w = enabled
    yes = await offer(w)
    monkeypatch.setattr(gw, "VOICE_READY_SECONDS", 0.05)

    async def slow():
        await asyncio.sleep(5)

    monkeypatch.setattr(w.gateway.tokens, "openai", slow)
    assert (await ask(w, PAID, yes)).status_code == 503
    assert spent(w) == [] and not w.sent


async def test_a_long_reply_gets_no_paid_offer(enabled):
    w = enabled
    assert (await ask(w)).status_code == 200
    for size, offered in ((rt.MAX_TEXT, True), (rt.MAX_TEXT + 1, False)):
        refused = await ask(w, text="a" * size)
        assert refused.status_code == 429 and (rt.OFFER in refused.headers) == offered


async def test_a_busy_day_is_not_a_reason_to_pay(enabled, monkeypatch):
    """100,000 bytes in one day stops the free voice until tomorrow. Most of the month is left."""
    w = enabled
    svc = w.gateway.speech
    monkeypatch.setattr(svc, "config", replace(svc.config, limit=900_000))
    today = w.clock.date().isoformat()
    w.store.rows[("drill_speech", "all")] = ({"days": json.dumps({today: 100_000})}, "1")
    refused = await ask(w)
    assert refused.status_code == 429 and rt.OFFER not in refused.headers
    assert not await svc.shared_limit_reached(TEXT)


async def test_no_records_for_the_offer_is_still_the_usual_answer(enabled, monkeypatch):
    w = enabled
    assert (await ask(w)).status_code == 200

    async def fail(*args):
        raise StoreError

    monkeypatch.setattr(w.gateway.ledger, "can_offer_voice", fail)
    refused = await ask(w)
    assert refused.status_code == 429 and rt.OFFER not in refused.headers


@pytest.mark.parametrize("status, outcome", [(401, "sign_in_refused"), (500, "connection_refused")])
async def test_a_refused_connection_is_named_and_free(monkeypatch, status, outcome):
    async def refuse(request):
        return web.Response(status=status)

    app = web.Application()
    app.router.add_get("/realtime", refuse)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        monkeypatch.setattr(rt, "URL", f"ws://127.0.0.1:{runner.addresses[0][1]}/realtime")
        reading = rt.Reading()
        with pytest.raises(Unavailable):
            await reading.render("local-test", TEXT)
        assert (reading.outcome, reading.cost) == (outcome, 0)
    finally:
        await runner.cleanup()


async def test_a_paid_reading_uses_up_the_same_openai_credit():
    """Credit routing must see what the voice spent, or it would promise it twice."""
    now, model = datetime(2030, 1, 4, tzinfo=UTC), "openai/gpt-5.4-mini"
    expires = now + timedelta(hours=1)
    credit = credits.Offer(model, expires, Balance.parse({
        "checked": now.isoformat(), "expires": expires.isoformat(),
        "remaining_micros": 80_000, "enabled_models": [model],
    }))
    limits = SimpleNamespace(
        install_day_cap=500_000, install_month_cap=500_000, provider_month_cap=500_000
    )
    ledger = Ledger(MemoryStore(), limits, lambda: now)
    app = SimpleNamespace(name="example", day_cap=500_000)
    await ledger.reserve("voice", app, "phone", "openai", 70_000, voice_month_cap=70_000)
    with pytest.raises(CapReached) as over:
        await ledger.reserve("text", app, "phone", "openai", 10_001, offer=credit)
    assert over.value.which == "credit"
    # A text call that fits the credit does not touch the separate voice limit.
    held = await ledger.reserve("fits", app, "phone", "openai", 10_000, offer=credit)
    assert not any(key.startswith("voice_") for key in held.counters)
    with pytest.raises(CapReached) as full:
        await ledger.reserve("again", app, "phone", "openai", 1, voice_month_cap=70_000)
    assert full.value.which == "voice_month"


@pytest.mark.parametrize("alpha", [False, True])
async def test_only_an_alpha_reading_is_marked_as_one(enabled, monkeypatch, caplog, alpha):
    known = enabled.gateway.caller

    async def caller(*args, **kwargs):
        who = await known(*args, **kwargs)
        return replace(who, app=replace(who.app, is_alpha=alpha))

    monkeypatch.setattr(enabled.gateway, "caller", caller)
    assert (await ask(enabled, PAID, await offer(enabled))).status_code == 200
    line, = lines(caplog, "call")
    assert line.get("app_channel") == ("alpha" if alpha else None)


@pytest.mark.parametrize("case", ["free_share", "reserving", "uncertain_hold"])
async def test_a_storage_failure_after_a_yes_still_leaves_one_record(enabled, monkeypatch, caplog, case):
    w = enabled
    yes = await offer(w)
    reserve = w.gateway.ledger.reserve
    traced = []

    async def trace(experiment, record, start):
        traced.append(record["outcome"])

    async def fail(*args, **kwargs):
        if case == "uncertain_hold":
            raise Unsure(await reserve(*args, **kwargs))
        raise StoreError

    if case == "free_share":
        monkeypatch.setattr(w.gateway.speech, "shared_limit_reached", fail)
    else:
        monkeypatch.setattr(w.gateway.ledger, "reserve", fail)
    monkeypatch.setattr(w.gateway, "_trace", trace)
    assert (await ask(w, PAID, yes)).status_code == 503
    await w.quiet()
    line, = lines(caplog, "call")
    assert (line["feature"], line["outcome"], line["status"]) == ("read_aloud", "store_failed", 503)
    assert line["cost_micros"] == 0 and traced == ["store_failed"]
    assert len(lines(caplog, "store_failed")) == 1 and not w.sent
    held = [r["spent"] for (part, key), (r, _) in w.store.rows.items()
            if part == "spend" and key.startswith("voice_openai_")]
    assert held == ([0] if case == "uncertain_hold" else [])
