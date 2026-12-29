"""The owner's way in from a computer. Microsoft is a fake with its own keys."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import timedelta
from pathlib import Path

import httpx
import jwt
import pytest
import test_gemini as gemini
import test_responses as responses
from conftest import CLIENT_ID, OBJECT_ID, TENANT_ID
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from test_gateway import (  # noqa: F401 - apple and make are fixtures
    COST,
    SETTINGS,
    apple,
    lab_error,
    lines,
    make,
    problem,
    stream,
    WHOLE,
)

from service import credits, tester
from service.providers import ConfigError
from service.settings import Settings
from service.signin import NotSignedIn

pytestmark = pytest.mark.anyio

AUDIENCE = "55555555-5555-5555-5555-555555555555"
STRANGER = "66666666-6666-6666-6666-666666666666"
TESTER = {
    "tenant_id": TENANT_ID, "audience": AUDIENCE, "client_id": CLIENT_ID,
    "scope": "Gateway.Test", "role": "Gateway.Tester", "app": "play", "day_usd": 0.5,
}  # fmt: skip
ON = {"GATEWAY_TESTER": json.dumps(TESTER)}
ISSUER = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"

KEY, OTHER_KEY = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


def listed(key, kid: str, **more) -> dict:
    return {**json.loads(RSAAlgorithm.to_jwk(key.public_key())), "kid": kid, "use": "sig", **more}


def keys(*entries) -> httpx.Response:
    return httpx.Response(200, json={"keys": list(entries)})


GOOD_KEYS = (
    listed(KEY, "k1", issuer="https://login.microsoftonline.com/{tenantid}/v2.0"),
    # For personal accounts: signed by Microsoft too, but not for our tenant.
    listed(OTHER_KEY, "personal", issuer=f"https://login.microsoftonline.com/{STRANGER}/v2.0"),
)


def token(key=KEY, kid: str = "k1", **change) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER, "aud": AUDIENCE, "tid": TENANT_ID, "ver": "2.0", "azp": CLIENT_ID,
        "oid": OBJECT_ID, "sub": "s", "iat": now, "nbf": now, "exp": now + 3600,
        "scp": "Gateway.Test", "roles": ["Gateway.Tester"], **change,
    }  # fmt: skip
    claims = {name: value for name, value in claims.items() if value is not ...}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


@pytest.fixture
def w(make):  # noqa: F811
    made = make(settings=ON)
    made.fakes.reply("entra_keys", keys(*GOOD_KEYS))
    return made


async def test_the_owner_can_ask_one_apps_models(w):
    reply = await w.ask(token(), headers={"X-Gateway-Feature": "test"})
    assert reply.status_code == 200 and reply.content == WHOLE
    [(experiment, record)] = w.traces.written
    # In the app's own experiment, but never mixed up with its phones.
    assert (experiment, record["app"], record["feature"]) == ("4242", "tester", "test")
    problem(await w.ask(token(), model="other-ask"), 404, "not_found_error")


EXAMPLE = Path(__file__).resolve().parents[3] / "local/gateway/tester-models.example.json"
CHECKS = {**ON, "GATEWAY_TESTER_MODELS": EXAMPLE.read_text()}
SMALL = dict(system=..., output_config=..., cache_control=..., max_tokens=64)
GEMINI_ANSWER = gemini.piece(
    {"text": "ok"}, reason="STOP",
    usage={"promptTokenCount": 20, "candidatesTokenCount": 4, "totalTokenCount": 24},
) | {"modelVersion": gemini.LITE.split("/")[1]}


@pytest.fixture
def enabled(make):  # noqa: F811
    made = make(settings=CHECKS)
    made.fakes.reply("entra_keys", keys(*GOOD_KEYS))
    return made


@pytest.mark.parametrize("alias,provider,model,answer,cost", [
    ("test-gemini", "google", gemini.LITE, gemini.sse(GEMINI_ANSWER), 16),
    ("test-openai", "openai", responses.LUNA, responses.sse(
        responses.CREATED, responses.text("ok"), responses.TEXT_DONE,
        responses.ended(usage={"input_tokens": 20, "output_tokens": 4})), 4),
])
async def test_one_paid_path_with_fake_providers(enabled, alias, provider, model, answer, cost):
    w = enabled
    w.fakes.reply(provider + "_call", stream(answer))
    reply = await w.ask(token(), model=alias, **SMALL)
    await w.quiet()
    assert reply.status_code == 200
    assert responses.events(reply)[-1]["type"] == "message_stop"
    [sent] = [r for r in w.fakes.seen if w.fakes._key(r).endswith("_call")]
    assert w.fakes._key(sent) == provider + "_call"
    if provider == "openai":
        assert json.loads(sent.content)["model"] == model.split("/")[1]
    else:
        assert sent.url.path.endswith("/" + model.split("/")[1] + ":streamGenerateContent")
    [(experiment, trace)] = w.traces.written
    assert (experiment, trace["app"], trace["feature"]) == ("4242", "tester", "test")
    assert (trace["provider"], trace["logical_model"], trace["model"]) == (provider, alias, model)
    assert (trace["outcome"], trace["route"], trace["cost_basis"]) == ("ok", "standard", "real")
    assert (trace["input_tokens"], trace["output_tokens"]) == (20, 4)
    assert trace["cost_micros"] == w.spent() == cost
    assert [v["spent"] for (_, k), (v, _) in w.store.rows.items()
            if k.startswith(f"provider_{provider}_")] == [cost]
    assert len(w.held) == 1 and w.held[0] >= cost
    assert "MARKER" not in json.dumps(trace)


async def test_tester_choices_are_private_and_optional(enabled):
    w = enabled
    assert w.gateway.settings.labs == {"anthropic"}
    _, phone = await w.signed_in()
    for name in ("test-gemini", "test-openai"):
        problem(await w.ask(phone, model=name, headers={"X-Gateway-Feature": "test"}, **SMALL),
                404, "not_found_error")
        problem(await w.ask(token(roles=[]), model=name, **SMALL), 401, "authentication_error")
    for name in (gemini.LITE, responses.LUNA, "other-ask", "test-other"):
        problem(await w.ask(token(), model=name, **SMALL), 404, "not_found_error")
    assert not w.held
    assert (await w.ask(phone)).content == WHOLE
    assert not w.fakes.requests_to("google_call") and not w.fakes.requests_to("openai_call")


async def test_no_tester_aliases_by_default(w):
    problem(await w.ask(token(), model="test-gemini", **SMALL), 404, "not_found_error")
    assert not w.held


async def test_one_enabled_choice_cannot_use_the_other_or_a_changed_price(make):  # noqa: F811
    w = make(settings=ON | {"GATEWAY_TESTER_MODELS": json.dumps({"test-gemini": gemini.LITE})})
    w.fakes.reply("entra_keys", keys(*GOOD_KEYS))
    problem(await w.ask(token(), model="test-openai", **SMALL), 404, "not_found_error")
    request = await w.ask(token(), model="test-gemini", headers={"X-Gateway-Test-Model": gemini.FLASH}, **SMALL)
    problem(request, 400, "invalid_request_error")
    assert not w.held and not w.fakes.requests_to("identity")


@pytest.mark.parametrize("change", [
    {"max_tokens": 129}, {"max_tokens": 15}, {"tools": []}, {"system": "extra"},
    {"messages": [{"role": "user", "content": "x" * 257}]},
    {"messages": [{"role": "assistant", "content": "extra"}]},
    {"messages": [{"role": "user", "content": "hello"}] * 2},
    {"messages": [{"role": "user", "content": [{"type": "text", "text": "extra"}]}]},
])
async def test_checks_only_allow_one_small_text(enabled, change):
    problem(await enabled.ask(token(), model="test-openai", **(SMALL | change)), 400, "invalid_request_error")
    assert not enabled.held and not enabled.fakes.requests_to("openai_call")


@pytest.mark.parametrize("limit", ["INSTALL_DAY_USD", "INSTALL_MONTH_USD", "PROVIDER_MONTH_USD", "tester"])
async def test_checks_cannot_overrun_any_budget(make, limit):  # noqa: F811
    cap = ({"GATEWAY_TESTER": json.dumps(dict(TESTER, day_usd=0.000001))}
           if limit == "tester" else {limit: "0.000001"})
    w = make(settings=CHECKS | cap)
    w.fakes.reply("entra_keys", keys(*GOOD_KEYS))
    problem(await w.ask(token(), model="test-gemini", **SMALL), 429, "rate_limit_error", "gateway_cap_reached")
    await w.quiet()
    assert w.spent() == 0 and not w.fakes.requests_to("identity")
    [(_, trace)] = w.traces.written
    assert trace["outcome"] == "cap_reached" and trace["feature"] == "test"


async def test_busy_tester_call_never_falls_back_or_pauses_phone_routes(apple, make, monkeypatch):  # noqa: F811
    policy = {
        "balances": {"openai": {
            "checked": apple.now.isoformat(), "expires": (apple.now + timedelta(hours=1)).isoformat(),
            "remaining_micros": 1_000_000, "enabled_models": [responses.LUNA],
        }},
        "routes": {"play-planner": {"order": [responses.LUNA], "allow_standard": True}},
    }
    monkeypatch.setenv("GATEWAY_CREDITS", json.dumps(policy))
    w = make(settings=CHECKS)
    w.fakes.reply("entra_keys", keys(*GOOD_KEYS))
    w.fakes.reply("openai_call", lab_error(429, "rate_limit_error"))
    problem(await w.ask(token(), model="test-openai", **SMALL), 429, "rate_limit_error")
    await w.quiet()
    assert [w.fakes._key(r) for r in w.fakes.seen if w.fakes._key(r).endswith("_call")] == ["openai_call"]
    assert not w.gateway.paused_until and w.spent() == 0
    policy["routes"]["test-openai"] = policy["routes"]["play-planner"]
    with pytest.raises(ConfigError):
        credits.read(json.dumps(policy), w.gateway.settings.models)


@pytest.mark.parametrize("value", [
    "[]", "{}", "", "null", "{", '{"test-openai": "openai/gpt-6-luna", "test-openai": "openai/gpt-6-luna"}',
    '{"test-gemini": []}', '{"test-openai": "openai/unknown"}',
    json.dumps({"test-openai": gemini.LITE}), json.dumps({"test-gemini": responses.LUNA}),
    json.dumps({"test-openai": responses.MINI}), json.dumps({"custom": gemini.LITE}),
])
def test_invalid_tester_choices_fail_closed(value):
    with pytest.raises(ConfigError) as caught:
        Settings.from_env(SETTINGS | ON | {"GATEWAY_TESTER_MODELS": value})
    assert caught.value.invalid == ["GATEWAY_TESTER_MODELS"]


def test_tester_models_require_a_tester_trace_and_disjoint_phone_names():
    apps = json.loads(SETTINGS["GATEWAY_APPS"])
    apps["other"]["models"].append("test-gemini")
    for change in ({"GATEWAY_TESTER": ""}, {"GATEWAY_TESTER": json.dumps(dict(TESTER, app="other"))},
                   {"GATEWAY_APPS": json.dumps(apps)}, {"GOOGLE_SERVICE_ACCOUNT": ""}, {"OPENAI_MODEL": ""}):
        with pytest.raises(ConfigError):
            Settings.from_env(SETTINGS | CHECKS | change)


async def test_the_tester_spends_from_a_counter_of_its_own(w):
    _, phone = await w.signed_in()
    await w.ask(token())
    w.fakes.reply("anthropic_call", stream(WHOLE))
    await w.ask(phone)
    spent = {k.split("_")[1]: r["spent"] for (p, k), (r, _) in w.store.rows.items()
             if p == "spend" and k.startswith("app_")}  # fmt: skip
    assert spent == {"tester": COST, "play": COST}


async def test_the_testers_limit_stops_the_tester_and_not_the_phones(make):  # noqa: F811
    w = make(settings={"GATEWAY_TESTER": json.dumps({**TESTER, "day_usd": 0.001})})
    w.fakes.reply("entra_keys", keys(*GOOD_KEYS))
    problem(await w.ask(token()), 429, "rate_limit_error", "gateway_cap_reached")
    assert not w.fakes.requests_to("anthropic_call")
    _, phone = await w.signed_in()
    assert (await w.ask(phone)).status_code == 200


@pytest.mark.parametrize(
    ("made", "reason"),
    [
        (lambda: token(key=OTHER_KEY), "tester_token"),  # signed by someone else
        (lambda: token(key=OTHER_KEY, kid="personal"), "tester_token"),
        (lambda: token(kid="unknown"), "tester_token"),
        (lambda: token(iss=ISSUER.replace(TENANT_ID, STRANGER)), "tester_token"),
        (lambda: token(tid=STRANGER), "tester_token"),
        (lambda: token(aud=STRANGER), "tester_token"),
        (lambda: token(aud=[AUDIENCE, STRANGER]), "tester_token"),
        (lambda: token(aud=f"api://{AUDIENCE}"), "tester_token"),
        (lambda: token(ver="1.0"), "tester_token"),
        (lambda: token(oid=...), "tester_token"),
        (lambda: token(exp=...), "tester_token"),
        (lambda: token(nbf=int(time.time()) + 600), "tester_token"),
        (lambda: token(exp=int(time.time()) - 61), "tester_token_over"),
        # A program signed in as itself: it has the role, but no person's scope.
        (lambda: token(scp=...), "tester_scope"),
        (lambda: token(idtyp="app"), "tester_scope"),
        (lambda: token(scp="Gateway.Testing"), "tester_scope"),
        (lambda: token(azp=STRANGER), "tester_client"),
        (lambda: token(roles=...), "tester_role"),
        (lambda: token(roles=["Reader"]), "tester_role"),
        (lambda: token(roles="Gateway.Tester"), "tester_role"),
    ],
)
async def test_every_other_token_is_refused_before_anything_is_spent(w, caplog, made, reason):
    caplog.set_level(logging.INFO)
    problem(await w.ask(made()), 401, "authentication_error")
    assert [x["reason"] for x in lines(caplog)] == [reason]
    assert not w.fakes.requests_to("anthropic_call") and not w.store.rows


async def test_the_token_cannot_choose_how_it_is_checked(w):
    def part(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    claims = token().split(".")[1]
    unsigned = part(b'{"alg":"none","kid":"k1"}')
    problem(await w.ask(f"{unsigned}.{claims}.x"), 401, "authentication_error")
    # The public key, used as if it were a shared secret. By hand: the library refuses to.
    public = KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    signed = f"{part(b'{"alg":"HS256","kid":"k1"}')}.{claims}"
    forged = part(hmac.new(public, signed.encode(), hashlib.sha256).digest())
    problem(await w.ask(f"{signed}.{forged}"), 401, "authentication_error")


async def test_switched_off_it_is_just_a_wrong_token(make, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    w = make()
    problem(await w.ask(token()), 401, "authentication_error")
    assert [x["reason"] for x in lines(caplog)] == ["no_session"]
    assert not w.fakes.seen


async def test_a_phone_signs_in_as_before_without_microsoft(w):
    w.fakes.reply("entra_keys", httpx.ConnectError("down"))
    _, phone = await w.signed_in()
    assert (await w.ask(phone)).status_code == 200
    assert not w.fakes.requests_to("entra_keys")


async def test_keys_are_kept_and_looked_for_again(w):
    clock = [1000.0]
    w.gateway.tester._clock = lambda: clock[0]
    good = {"Authorization": f"Bearer {token()}"}
    renewed = {"Authorization": f"Bearer {token(key=OTHER_KEY, kid='k2')}"}

    async def ask(headers) -> int:
        return (await w.http.get("/status", headers=headers)).status_code

    looks = lambda: len(w.fakes.requests_to("entra_keys"))  # noqa: E731
    assert [await ask(good), await ask(good), looks()] == [200, 200, 1]
    clock[0] += 60 * 60
    assert [await ask(good), looks()] == [200, 1]
    # A key we do not have makes us look again, once a minute at most.
    assert [await ask(renewed), await ask(renewed), looks()] == [401, 401, 2]
    clock[0] += 60
    w.fakes.reply("entra_keys", keys(*GOOD_KEYS, listed(OTHER_KEY, "k2")))
    assert [await ask(renewed), looks()] == [200, 3]
    # A day later, with Microsoft out of reach, the keys we have still work.
    clock[0] += 24 * 60 * 60
    w.fakes.reply("entra_keys", httpx.ConnectError("down"))
    assert [await ask(good), looks()] == [200, 4]
    # A key that Microsoft has withdrawn stops working.
    clock[0] += 60
    w.fakes.reply("entra_keys", keys(listed(OTHER_KEY, "k2")))
    assert [await ask(good), await ask(renewed), looks()] == [401, 200, 5]


async def test_a_strangers_key_does_not_make_a_good_token_wait(w, monkeypatch):
    clock = [1000.0]
    signin = w.gateway.tester
    signin._clock = lambda: clock[0]
    await signin.caller(token())
    clock[0] += 60
    waiting, release = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        waiting.set()
        await release.wait()
        raise httpx.ConnectError("down")

    monkeypatch.setattr(signin._client, "get", slow)
    stranger = asyncio.create_task(signin.caller(token(kid="unknown")))
    await waiting.wait()
    async with asyncio.timeout(1):
        assert (await signin.caller(token())).app.name == "tester"
    release.set()
    with pytest.raises(NotSignedIn):
        await stranger


async def test_a_slow_microsoft_is_given_up_on(w, monkeypatch):
    monkeypatch.setattr(tester, "FETCH_SECONDS", 0.01)

    async def never(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(w.gateway.tester._client, "get", never)
    with pytest.raises(tester.KeysUnavailable):
        await w.gateway.tester.caller(token())


async def test_the_limits_for_one_install_hold_for_each_person_too(make, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    w = make(settings={"GATEWAY_TESTER": json.dumps({**TESTER, "day_usd": 20}),
                       "INSTALL_DAY_USD": "0.001"})  # fmt: skip
    w.fakes.reply("entra_keys", keys(*GOOD_KEYS))
    problem(await w.ask(token()), 429, "rate_limit_error", "gateway_cap_reached")
    assert [x["cap"] for x in lines(caplog, "cap_reached")] == ["install_day"]
    one, other = [await w.gateway.tester.caller(token(oid=oid)) for oid in (OBJECT_ID, STRANGER)]
    assert one.install != other.install


@pytest.mark.parametrize("reply", [
    httpx.ConnectError("down"), httpx.Response(500), httpx.Response(200, text="x"),
    httpx.Response(200, json=[]), httpx.Response(200, json={"keys": [{"kty": "RSA", "kid": "k1"}, 5]}),
])  # fmt: skip
async def test_without_microsofts_keys_nobody_is_let_in(w, caplog, reply):
    caplog.set_level(logging.INFO)
    w.fakes.reply("entra_keys", reply)
    problem(await w.ask(token()), 503, "api_error", "gateway_unavailable")
    assert [x["reason"] for x in lines(caplog)] == ["tester_keys"]


async def test_no_token_and_no_person_in_logs_traces_or_storage(w, caplog):
    caplog.set_level(logging.DEBUG)
    made = token()
    await w.ask(made)
    await w.ask(token(roles=...))
    await w.quiet()
    kept = "\n".join(r.getMessage() for r in caplog.records if r.name != "asyncio")
    kept += json.dumps(w.traces.written) + json.dumps([(k, r) for (_, k), (r, _) in w.store.rows.items()])
    for secret in (*made.split("."), OBJECT_ID, TENANT_ID, AUDIENCE):
        assert secret not in kept


@pytest.mark.parametrize("change", [
    {"tenant_id": "common"}, {"audience": ""}, {"client_id": 5}, {"scope": "a b"}, {"role": ""},
    {"app": "nobody"}, {"app": ["play"]}, {"day_usd": 0}, {"day_usd": None}, {"extra": 1}, {"role": ...},
])  # fmt: skip
def test_a_wrong_setting_closes_the_gateway_and_is_named(change):
    entry = {name: value for name, value in {**TESTER, **change}.items() if value is not ...}
    with pytest.raises(ConfigError) as caught:
        Settings.from_env({**SETTINGS, "GATEWAY_TESTER": json.dumps(entry)})
    assert caught.value.invalid == ["GATEWAY_TESTER"]


def test_an_app_cannot_be_called_tester():
    apps = {**json.loads(SETTINGS["GATEWAY_APPS"]),
            "tester": {"app_id": "ABCDE12345.com.example.t", "models": ["t"]}}  # fmt: skip
    env = {**SETTINGS, "GATEWAY_APPS": json.dumps(apps)}
    assert Settings.from_env(env).tester is None
    with pytest.raises(ConfigError):
        Settings.from_env({**env, **ON})
