"""Use the existing signed-in iPhone fixture. No cloud account or speech call."""

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from service import speech
from service.ledger import CapReached
from service.storage import MemoryStore, StoreError, Write
from test_gateway import MARKER, OTHER, PLAY, apple, make  # noqa: F401 (fixtures)

pytestmark = pytest.mark.anyio
URL = "/ai-gateway/tts/v1/speak"
ENV = {
    "DRILL_SPEECH_APP": "drill",
    "DRILL_SPEECH_PROJECT": "voice-example",
    "DRILL_SPEECH_LIMIT": "900000",
    "DRILL_SPEECH_PROVIDER": "//iam.googleapis.com/projects/111111111111/locations/global/workloadIdentityPools/demo/providers/example",
    "DRILL_SPEECH_AUDIENCE": "api://speech",
    "DRILL_SPEECH_ACCOUNT": "111111111111111111111",
}
APP = {
    "GATEWAY_APPS": json.dumps(
        {
            "drill": {"app_id": PLAY, "models": ["daily-drill-coach"]},
            "other": {"app_id": OTHER, "models": ["daily-drill-coach"]},
        }
    )
}
AUDIO = b"ID3-fake"
CLOCK = datetime(2026, 1, 31, 23, 59, tzinfo=UTC)


def auth(token):
    return {"Authorization": "Bearer " + token}


class FakeGoogle:
    def __init__(self):
        self.requests = []
        self.fail = None

    def __call__(self, request):
        self.requests.append(request)
        if self.fail == request.url.host:
            return httpx.Response(403, text=MARKER)
        if request.url.host == "identity.test":
            return httpx.Response(200, json={"access_token": "from-azure"})
        if request.url.host == "sts.googleapis.com":
            return httpx.Response(200, json={"access_token": "federated"})
        if request.url.host == "iamcredentials.googleapis.com":
            return httpx.Response(200, json={"accessToken": "short-lived"})
        assert str(request.url) == speech.SYNTHESIZE
        if self.fail == "timeout":
            raise httpx.ReadTimeout(MARKER)
        if self.fail == "malformed":
            return httpx.Response(200, json={"audioContent": "***"})
        if self.fail:
            return httpx.Response(
                self.fail, text=MARKER, headers={"Location": "https://other.test"}
            )
        return httpx.Response(
            200, json={"audioContent": base64.b64encode(AUDIO).decode()}
        )

    def syntheses(self):
        return [r for r in self.requests if str(r.url) == speech.SYNTHESIZE]


@pytest.fixture
async def voice(make, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    w = make(settings=APP)
    w.google = FakeGoogle()
    # Replace the transport only. The app still checks the session and the
    # provider still obtains both short-lived credentials.
    w.gateway.client._transport = httpx.MockTransport(w.google)
    yield w
    await w.http.aclose()
    await w.gateway.close()


async def test_only_the_selected_reply_goes_to_one_voice(voice, caplog):
    _, token = await voice.signed_in()
    text = MARKER + " café"
    for _ in range(2):
        r = await voice.http.post(URL, json={"text": text}, headers=auth(token))
        assert r.status_code == 200, r.text
        assert r.content == AUDIO and r.headers["content-type"] == "audio/mpeg"
        assert r.headers["cache-control"] == "no-store"
    identity, exchange, iam, first, second = voice.google.requests
    assert identity.url.params["resource"] == ENV["DRILL_SPEECH_AUDIENCE"]
    assert str(exchange.url) == "https://sts.googleapis.com/v1/token"
    assert json.loads(exchange.content)["subjectToken"] == "from-azure"
    assert "authorization" not in exchange.headers
    assert iam.headers["authorization"] == "Bearer federated"
    assert iam.url.path.endswith(
        "/" + ENV["DRILL_SPEECH_ACCOUNT"] + ":generateAccessToken"
    )
    for request in [first, second]:
        assert request.headers["authorization"] == "Bearer short-lived"
        assert request.headers["x-goog-user-project"] == ENV["DRILL_SPEECH_PROJECT"]
        assert json.loads(request.content) == {
            "input": {"text": text},
            "voice": {"languageCode": "en-US", "name": "en-US-Chirp3-HD-Charon"},
            "audioConfig": {"audioEncoding": "MP3"},
        }
    assert MARKER not in str(voice.store.rows) + caplog.text + str(voice.traces.written)
    totals = await voice.store.get(speech.PARTITION, "all")
    assert sum(json.loads(totals.row["days"]).values()) == 2 * len(text.encode())


async def test_off_by_default_and_cannot_raise_cap(make, monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    assert (await make(settings=APP).http.post(URL)).status_code == 404
    for key, value in [
        ("LIMIT", "900001"),
        ("LIMIT", "-1"),
        ("PROJECT", ""),
        ("ACCOUNT", "abc"),
        ("PROVIDER", "https://example.com"),
        ("AUDIENCE", ""),
    ]:
        with pytest.raises(ValueError):
            speech.Config.read({**ENV, "DRILL_SPEECH_" + key: value})
    assert speech.Config.read({**ENV, "DRILL_SPEECH_LIMIT": "0"}) is None


async def test_denied_and_bad_requests_never_contact_google(voice):
    assert (await voice.http.post(URL)).status_code == 401
    _, other = await voice.signed_in(OTHER)
    assert (await voice.http.post(URL, headers=auth(other))).status_code == 403
    phone, token = await voice.signed_in()
    for bad in [
        None,
        {},
        {"text": 20},
        {"text": " "},
        {"text": "界" * 1001},
        {"text": "hi", "voice": "other"},
        {"text": "reply", "question": "why"},
    ]:
        assert (
            await voice.http.post(URL, json=bad, headers=auth(token))
        ).status_code == 400
    assert (
        await voice.http.post(URL, content=b"a" * 20001, headers=auth(token))
    ).status_code == 413
    voice.row(phone)["revoked"] = True
    assert (await voice.http.post(URL, headers=auth(token))).status_code == 403
    assert not voice.google.requests


@pytest.mark.parametrize("fail", [307, 401, 429, 500, "timeout", "malformed"])
async def test_a_lost_or_refused_reply_cannot_spend_twice(voice, fail, caplog):
    _, token = await voice.signed_in()
    voice.google.fail = fail
    # Only this tiny allowance remains. Retry must fail before any provider request.
    await voice.store.commit(
        speech.PARTITION,
        [
            Write(
                "all",
                {
                    "days": json.dumps(
                        {
                            (voice.clock.date() - timedelta(days=i)).isoformat(): 100000
                            for i in range(1, 9)
                        }
                        | {(voice.clock.date() - timedelta(days=9)).isoformat(): 99997}
                    )
                },
            )
        ],
    )
    r = await voice.http.post(URL, json={"text": "猫"}, headers=auth(token))
    assert r.status_code == 503
    assert MARKER not in r.text + caplog.text
    assert (
        await voice.http.post(URL, json={"text": "x"}, headers=auth(token))
    ).status_code == 429
    assert len(voice.google.syntheses()) == 1


async def test_concurrent_devices_and_a_restart_share_one_limit():
    store = MemoryStore()

    def charge(i):
        return speech.reserve(store, lambda: CLOCK, str(i), 10, 30)

    outcomes = await asyncio.gather(
        *(charge(i) for i in range(12)), return_exceptions=True
    )
    assert outcomes.count(None) == 3
    assert sum(isinstance(e, CapReached) for e in outcomes) == 9
    with pytest.raises(CapReached):
        await charge("new-install")
    assert len(store.rows) == 4


async def test_boundaries_only_release_expired_bytes():
    store = MemoryStore()

    async def pay(when, amount):
        await speech.reserve(store, lambda: when, "phone", amount, 10)

    await pay(CLOCK, 6)
    await pay(CLOCK + timedelta(minutes=2), 4)
    with pytest.raises(CapReached):
        await pay(CLOCK + timedelta(days=32), 1)
    await pay(CLOCK + timedelta(days=33), 6)
    with pytest.raises(CapReached):
        await pay(CLOCK + timedelta(days=33), 1)
    with pytest.raises(StoreError):
        await pay(CLOCK, 1)


async def test_corrupt_or_unavailable_ledger_fails_closed(voice, monkeypatch):
    _, token = await voice.signed_in()

    async def fail(*args):
        raise StoreError

    async def post():
        return await voice.http.post(URL, json={"text": "hello"}, headers=auth(token))

    with monkeypatch.context() as m:
        m.setattr(voice.store, "commit", fail)
        assert (await post()).status_code == 503
    await voice.store.commit(speech.PARTITION, [Write("all", {"days": "{}"})])
    assert (await post()).status_code == 503
    assert not voice.google.syntheses()


async def test_install_and_daily_limits_are_in_addition_to_shared_cap():
    store = MemoryStore()

    async def pay(name, when, count=1000):
        for _ in range(count // 1000):
            await speech.reserve(store, lambda: when, name, 1000, speech.MAX_ALLOWANCE)

    for i in range(5):
        await pay(str(i), CLOCK, 20_000)
        with pytest.raises(CapReached):
            await pay(str(i), CLOCK)
    with pytest.raises(CapReached):
        await pay("different", CLOCK)
    for delta in range(1, 15):
        await pay("0", CLOCK + timedelta(days=delta), 20_000)
    with pytest.raises(CapReached):
        await pay("0", CLOCK + timedelta(days=15))
    await pay("different", CLOCK + timedelta(days=15))


async def test_two_phones_and_a_restart_at_the_last_byte(voice, monkeypatch):
    _, one = await voice.signed_in()
    _, two = await voice.signed_in()
    from dataclasses import replace

    config = replace(voice.gateway.speech.config, limit=3)
    monkeypatch.setattr(voice.gateway.speech, "config", config)

    async def ask(token):
        return await voice.http.post(URL, json={"text": "猫"}, headers=auth(token))

    assert sorted(r.status_code for r in await asyncio.gather(ask(one), ask(two))) == [
        200,
        429,
    ]
    voice.gateway.speech = speech.Speech(
        config,
        voice.gateway.client,
        voice.gateway.tokens,
        voice.store,
        lambda: voice.clock,
    )
    assert (await ask(one)).status_code == 429
    assert len(voice.google.syntheses()) == 1


async def test_cancellation_after_provider_receives_text_keeps_the_reservation(
    voice, monkeypatch
):
    _, token = await voice.signed_in()
    original = voice.gateway.client.post
    pending = asyncio.Event()

    async def hang(url, **opts):
        if url == speech.SYNTHESIZE:
            pending.set()
            await asyncio.Event().wait()
        return await original(url, **opts)

    monkeypatch.setattr(voice.gateway.client, "post", hang)
    req = asyncio.create_task(
        voice.http.post(URL, json={"text": "hello"}, headers=auth(token))
    )
    await asyncio.wait_for(pending.wait(), 2)
    req.cancel()
    with pytest.raises(asyncio.CancelledError):
        await req
    total = await voice.store.get(speech.PARTITION, "all")
    assert sum(json.loads(total.row["days"]).values()) == 5


@pytest.mark.parametrize(
    "host", ["identity.test", "sts.googleapis.com", "iamcredentials.googleapis.com"]
)
async def test_sign_in_outage_consumes_no_allowance(voice, host, caplog):
    _, token = await voice.signed_in()
    voice.google.fail = host
    r = await voice.http.post(URL, headers=auth(token), json={"text": MARKER})
    assert r.status_code == 503
    assert not voice.google.syntheses()
    assert await voice.store.get(speech.PARTITION, "all") is None
    assert MARKER not in r.text + caplog.text


async def test_speech_will_not_accept_a_computer_token(voice):
    # Even if a computer is authorized to ask questions for this app, speech
    # must go through the signed-in iPhone path.
    class Computer:
        async def caller(self, token):
            pytest.fail("unexpected computer sign-in")

    voice.gateway.tester = Computer()
    r = await voice.http.post(URL, json={"text": "Hello"}, headers=auth("a.b.c"))
    assert r.status_code == 401
    assert not voice.google.requests
