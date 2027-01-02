"""The model a person picks in the app's settings: that one answers, or the app is told why not."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from test_gateway import (  # noqa: F401
    COST, SETTINGS, START, TEXT, WHOLE, apple, lab_error, make, photo_question, problem, sse, stream, w,
)
from test_gemini import WHOLE as GEMINI_WHOLE

from service import credits
from service.identity import IdentityError
from service.providers import ConfigError, ProviderError
from service.settings import Settings
from service.tokens import Tokens

pytestmark = pytest.mark.anyio

HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-6"
LUNA, LITE = "openai/gpt-6-luna", "google/gemini-3.5-flash-lite"
CHOICES = {"GATEWAY_CHOICES": json.dumps([HAIKU, LUNA, LITE, SONNET])}
ROUTES = {HAIKU: "anthropic_call", SONNET: "anthropic_call", LUNA: "openai_call", LITE: "google_call"}


def pick(model):
    return {"X-Gateway-Model": model}


def asked(w, route):  # noqa: F811
    return len(w.fakes.requests_to(route))


@pytest.mark.parametrize("model", [HAIKU, LUNA, LITE, SONNET])
async def test_the_picked_model_is_asked_priced_and_recorded(make, model):  # noqa: F811
    # The gateway's own choice is another model each time, so only the pick can explain the result.
    other = SONNET if model != SONNET else HAIKU
    w = make(settings=CHOICES | {"GATEWAY_MODELS": json.dumps({"play-planner": other})})  # noqa: F811
    if model == LITE:
        w.fakes.reply("google_call", stream(GEMINI_WHOLE))
    _, token = await w.signed_in()
    await w.ask(token, pick(model), output_config=...)
    await w.quiet()
    assert {r: asked(w, r) for r in set(ROUTES.values())} == {
        r: int(r == ROUTES[model]) for r in set(ROUTES.values())
    }
    [(_, record)] = w.traces.written
    assert record["provider"] == ROUTES[model].removesuffix("_call")
    assert record["requested_model"] == model.rpartition("/")[2]
    # Each at its own listed prices: Gemini's answer also reads 1,000 of its tokens from the cache.
    cost = {HAIKU: 300, LUNA: 3, LITE: 600 + 30 + 1000, SONNET: 6000}[model]
    assert w.spent() == record["cost_micros"] == cost
    if ROUTES[model] == "anthropic_call":
        sent = json.loads(w.fakes.requests_to("anthropic_call")[0].content)
        assert sent["model"] == model
    dear = make(settings=CHOICES)
    _, token = await dear.signed_in()
    await dear.ask(token, pick(SONNET), output_config=...)
    assert (w.held[0] == dear.held[0]) is (model == SONNET)


async def test_no_pick_keeps_the_gateways_own_choice(make):  # noqa: F811
    """An app from before the setting, and a phone where nobody has chosen."""
    w = make(settings=CHOICES)  # noqa: F811
    _, token = await w.signed_in()
    assert (await w.ask(token)).status_code == 200
    await w.quiet()
    assert w.spent() == COST and w.traces.written[0][1]["model"] == HAIKU


@pytest.mark.parametrize("model", ["claude-opus-5-6", "made-up", "", "openai/", "CLAUDE-HAIKU-5-5"])
async def test_a_model_that_is_not_offered_is_refused_before_spending(make, model):  # noqa: F811
    w = make(settings=CHOICES)  # noqa: F811
    _, token = await w.signed_in()
    problem(await w.ask(token, pick(model)), 400, "invalid_request_error", "gateway_model_not_offered")
    assert w.held == [] and asked(w, "anthropic_call") == 0


async def test_nothing_can_be_picked_while_nothing_is_offered(w):  # noqa: F811
    _, token = await w.signed_in()
    problem(await w.ask(token, pick(HAIKU)), 400, "invalid_request_error", "gateway_model_not_offered")


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        (lab_error(403, "permission_error"), "provider google refused"),
        (lab_error(401, "authentication_error"), "provider google refused"),
        (lab_error(500, "api_error"), "provider google did not answer"),
        (httpx.ConnectError("x"), "provider google did not answer"),
        (httpx.ReadTimeout("x"), "provider google did not answer"),
    ],
)
async def test_a_failure_names_the_company_and_never_moves_to_another(make, reply, says):  # noqa: F811
    w = make(settings=CHOICES)  # noqa: F811
    w.fakes.reply("google_call", reply)
    _, token = await w.signed_in()
    problem(await w.ask(token, pick(LITE), output_config=...), 502, "api_error", f"gateway_unavailable: {says}")
    await w.quiet()
    assert asked(w, "google_call") == 1
    assert asked(w, "anthropic_call") == asked(w, "openai_call") == 0


async def test_a_pick_does_not_get_round_a_credit_only_feature(make, apple, monkeypatch):  # noqa: F811
    other = "openai/gpt-5.4-mini"
    monkeypatch.setenv("GATEWAY_CREDITS", json.dumps({
        "balances": {"openai": {
            "checked": apple.now.isoformat(), "expires": (apple.now + timedelta(hours=1)).isoformat(),
            "remaining_micros": 1_000_000, "enabled_models": [other],
        }},
        "routes": {"play-planner": {"order": [other], "allow_standard": False}},
    }))
    w = make(settings=CHOICES)  # noqa: F811
    _, token = await w.signed_in()
    problem(await w.ask(token, pick(HAIKU)), 400, "invalid_request_error", "gateway_model_not_offered")
    assert w.held == [] and asked(w, "openai_call") == asked(w, "anthropic_call") == 0


def test_no_botlane_feature_can_be_moved_by_credit():
    """The app says which model answers, also while nobody has picked."""
    text = json.dumps({"balances": {}, "routes": {"botlane-ask": {"order": [LUNA], "allow_standard": True}}})
    with pytest.raises(ConfigError):
        credits.read(text, {"botlane-ask": HAIKU})


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (ProviderError("exchange", 403, "x"), "gateway_unavailable: provider google refused"),
        (ProviderError("exchange", 400, "x"), "gateway_unavailable: provider google refused"),
        (ProviderError("exchange", 503, "x"), "gateway_unavailable: provider google did not answer"),
        (ProviderError("exchange", None, "x"), "gateway_unavailable: provider google did not answer"),
        (IdentityError("identity_endpoint_unreachable"), "gateway_unavailable: the gateway could not"),
        (ValueError("x"), "gateway_unavailable: the gateway could not"),
    ],
)
async def test_only_a_company_that_was_asked_is_blamed(make, monkeypatch, error, says):  # noqa: F811
    w = make(settings=CHOICES)  # noqa: F811
    _, token = await w.signed_in()

    async def fail(*args):
        raise error

    monkeypatch.setattr(Tokens, "google", fail)
    reply = await w.ask(token, pick(LITE), output_config=...)
    assert reply.json()["error"]["message"].startswith(says)
    assert asked(w, "google_call") == 0


async def test_a_busy_sign_in_is_named_as_busy(make, monkeypatch):  # noqa: F811
    w = make(settings=CHOICES)  # noqa: F811
    _, token = await w.signed_in()

    async def fail(*args):
        raise ProviderError("exchange", 429, "x")

    monkeypatch.setattr(Tokens, "google", fail)
    problem(await w.ask(token, pick(LITE), output_config=...), 429, "rate_limit_error", "provider google is busy")


async def test_a_company_that_stops_in_the_middle_is_named(make):  # noqa: F811
    w = make(settings=CHOICES)  # noqa: F811
    w.fakes.reply("anthropic_call", stream(sse(START, TEXT), httpx.ReadError("x")))
    _, token = await w.signed_in()
    assert b"gateway_stream_cut: provider anthropic stopped early" in (await w.ask(token, pick(HAIKU))).content


@pytest.mark.parametrize(("status", "kind"), [(429, "rate_limit_error"), (529, "overloaded_error")])
async def test_a_busy_company_is_named(make, status, kind):  # noqa: F811
    w = make(settings=CHOICES)  # noqa: F811
    w.fakes.reply("anthropic_call", lab_error(status, kind))
    _, token = await w.signed_in()
    problem(await w.ask(token, pick(HAIKU)), status, kind, "provider anthropic is busy")


async def test_a_dear_pick_still_meets_the_limit(make):  # noqa: F811
    w = make(settings=CHOICES | {"INSTALL_DAY_USD": "0.0001"})  # noqa: F811
    _, token = await w.signed_in()
    problem(await w.ask(token, pick(SONNET)), 429, "rate_limit_error", "gateway_cap_reached")
    assert asked(w, "anthropic_call") == 0


async def test_the_app_can_read_what_is_offered(make):  # noqa: F811
    w = make(settings=CHOICES)  # noqa: F811
    _, token = await w.signed_in()
    reply = await w.http.get("/models", headers={"Authorization": f"Bearer {token}"})
    assert reply.status_code == 200
    data = reply.json()
    assert data["default"] == HAIKU and [m["id"] for m in data["models"]] == [HAIKU, LUNA, LITE, SONNET]
    assert data["models"][2] == {
        "id": LITE, "name": "Gemini 3.5 Flash-Lite", "company": "Google",
        "input_usd": 0.3, "cached_usd": data["models"][2]["cached_usd"], "output_usd": 2.5,
    }
    assert 0 < data["models"][2]["cached_usd"] < 0.3
    assert w.held == []
    problem(await w.http.get("/models"), 401, "authentication_error")


@pytest.mark.parametrize("value", ["{}", "nope", '["no-price"]', f'["{HAIKU}", "{HAIKU}"]', "[1]", "[[]]"])
def test_a_wrong_list_is_refused_at_the_start(value, apple, make):  # noqa: F811
    with pytest.raises(ConfigError) as caught:
        Settings.from_env(SETTINGS | {"GATEWAY_CHOICES": value})
    assert "GATEWAY_CHOICES" in caught.value.invalid
