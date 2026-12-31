"""Google's Gemini models, seen from an app that speaks Claude's format.

The replies are shaped like GenerateContentResponse in Google's reference.
"""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from conftest import FULL_ENV, GOOGLE_ACCESS, GOOGLE_FEDERATED
from test_gateway import (  # noqa: F401 - apple and make are fixtures
    MARKER,
    apple,
    body,
    make,
    photo_question,
    problem,
    stream,
)
from test_responses import events

from service import gateway, gemini, messages, providers

pytestmark = pytest.mark.anyio

FLASH, LITE = "google/gemini-3.8-flash", "google/gemini-3.5-flash-lite"
USAGE = {
    "promptTokenCount": 3000,
    "cachedContentTokenCount": 1000,
    "candidatesTokenCount": 100,
    "thoughtsTokenCount": 300,
    "totalTokenCount": 3400,
    "trafficType": "ON_DEMAND",
}
# 2,000 at $1.50, 1,000 cached at $0.15, 400 out at $7.50 per million
COST = 6150
SIGNATURE = "ab+/cd=="


def sse(*pieces: dict) -> bytes:
    """Google sends no event names, and ends its lines with CRLF."""
    return "".join(f"data: {json.dumps(piece)}\r\n\r\n" for piece in pieces).encode()


def piece(*parts: dict, reason: str | None = None, usage: dict | None = None) -> dict:
    candidate: dict = {"content": {"role": "model", "parts": list(parts)}}
    if reason:
        candidate["finishReason"] = reason
    made = {"candidates": [candidate], "modelVersion": "gemini-3.8-flash", "responseId": "r1"}
    return made if usage is None else {**made, "usageMetadata": usage}


def last(reason: str = "STOP", usage: dict | None = USAGE) -> dict:
    return piece(reason=reason, usage=usage)


WHOLE = sse(
    piece({"text": "hidden", "thought": True}, usage={"trafficType": "ON_DEMAND"}),
    piece({"text": f"{MARKER}\u2028"}),
    piece({"text": "caf\u00e9"}),
    piece({"text": "", "thoughtSignature": SIGNATURE}, reason="STOP", usage=USAGE),
)


@pytest.fixture
def ask(make):  # noqa: F811
    async def start(model: str = FLASH, reply: httpx.Response | None = None, **change):
        w = make(settings={"GATEWAY_MODELS": json.dumps({"play-planner": model})})
        w.fakes.reply("google_call", reply or stream(WHOLE))
        _, token = await w.signed_in()
        answer = await w.ask(token, **change)
        await w.quiet()
        sent = [json.loads(r.content) for r in w.fakes.requests_to("google_call")]
        return w, answer, sent[0] if sent else None

    return start


def ready(model: str = FLASH, **change) -> dict:
    checked = messages.check(json.dumps(body(**change)).encode(), 16_000)
    return json.loads(gemini.ready(checked, model)[0])


# --------------------------------------------------------------- a good call


async def test_photo_and_json_together(ask):
    question = photo_question()
    w, reply, sent = await ask(**question)
    assert reply.status_code == 200 and w.spent() == COST
    assert sent["contents"][0]["parts"][-1]["inlineData"] == {"data": "QUJD", "mimeType": "image/png"}
    assert sent["generationConfig"]["responseFormat"]["text"]["schema"] == question["output_format"]["schema"]
    [(_, record)] = w.traces.written
    assert record["prompt_cache"] == "hit" and record["first_chunk_us"] <= record["provider_us"]
    assert "first_text_ms" in record and MARKER not in str(record)


async def test_hidden_thought_is_a_chunk_but_never_visible_text(ask):
    count = {"promptTokenCount": 10, "totalTokenCount": 20}
    w, reply, _ = await ask(reply=stream(sse(piece({"thought": True, "text": MARKER}), last(usage=count))))
    [(_, record)] = w.traces.written
    assert "first_chunk_us" in record and "first_text_ms" not in record
    assert "prompt_cache" not in record and "cache_read_tokens" not in record
    assert MARKER not in reply.text + str(record)


async def test_the_app_gets_claudes_events(ask):
    w, reply, sent = await ask()
    assert reply.status_code == 200
    start, block, one, two, stop, delta, end = events(reply)
    assert start["message"]["model"] == FLASH and start["message"]["id"] == "r1"
    assert block["content_block"] == {"type": "text", "text": ""}
    assert one["delta"] == {"type": "text_delta", "text": f"{MARKER}\u2028"}
    assert two["delta"]["text"] == "caf\u00e9"
    assert stop == {"type": "content_block_stop", "index": 0}
    assert delta["delta"]["stop_reason"] == "end_turn"
    assert delta["usage"] == {
        "input_tokens": 2000, "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 1000, "output_tokens": 400,
    }  # fmt: skip
    assert end == {"type": "message_stop"}
    assert "hidden" not in reply.text

    assert sent == {
        "contents": [{"role": "user", "parts": [{"text": MARKER}]}],
        "systemInstruction": {"parts": [{"text": "Be brief."}]},
        "generationConfig": {
            "maxOutputTokens": 16_000,
            "thinkingConfig": {"thinkingLevel": "LOW"},
            **{k: v for k, v in sent["generationConfig"].items() if k == "responseFormat"},
        },
    }
    assert w.spent() == COST
    [(_, record)] = w.traces.written
    assert (record["provider"], record["model"], record["outcome"]) == ("google", FLASH, "ok")
    assert (record["input_tokens"], record["output_tokens"]) == (3000, 400)
    assert MARKER not in json.dumps(record)


async def test_the_two_steps_of_signing_in(ask):
    w, _, _ = await ask()
    [first] = w.fakes.requests_to("google_exchange")
    assert "authorization" not in first.headers
    asked = json.loads(first.content)
    assert asked["subjectToken"] == w.fakes.identity_token
    assert asked["audience"] == f"//iam.googleapis.com/{FULL_ENV['GOOGLE_WIF_PROVIDER']}"
    assert FULL_ENV["GOOGLE_WIF_AUDIENCE"] in [
        r.url.params["resource"] for r in w.fakes.requests_to("identity")
    ]
    [second] = w.fakes.requests_to("google_account")
    assert second.headers["authorization"] == f"Bearer {GOOGLE_FEDERATED}"
    assert FULL_ENV["GOOGLE_SERVICE_ACCOUNT"] in str(second.url)
    [call] = w.fakes.requests_to("google_call")
    assert call.headers["authorization"] == f"Bearer {GOOGLE_ACCESS}"
    assert str(call.url) == (
        "https://aiplatform.googleapis.com/v1/projects/project-test/locations/global"
        "/publishers/google/models/gemini-3.8-flash:streamGenerateContent?alt=sse"
    )
    assert [k for p, k in w.store.rows if k.startswith("provider_google_")]


async def test_a_whole_answer_in_one_piece(ask):
    w, reply, _ = await ask(reply=stream(sse(piece({"text": "Hi"}, reason="STOP", usage=USAGE))))
    assert [e["type"] for e in events(reply)] == [
        "message_start", "content_block_start", "content_block_delta",
        "content_block_stop", "message_delta", "message_stop",
    ]  # fmt: skip
    assert w.spent() == COST and w.traces.written[0][1]["outcome"] == "ok"


async def test_a_reply_in_tiny_pieces(ask):
    _, whole, _ = await ask()
    _, small, _ = await ask(reply=stream(*(WHOLE[i : i + 1] for i in range(len(WHOLE)))))
    assert small.content == whole.content


# --------------------------------------------------------------------- tools


async def test_a_tool_call_and_the_way_back(ask):
    """Google's signature reaches the app inside the ID, and comes back whole."""
    a = {"functionCall": {"name": "find", "args": {"q": "\u00e9"}}, "thoughtSignature": SIGNATURE}
    b = {"functionCall": {"name": "find"}}
    _, reply, _ = await ask(reply=stream(sse(piece({"text": "Wait."}), piece(a, b), last())))
    got = events(reply)
    assert got[-2]["delta"]["stop_reason"] == "tool_use"
    blocks = [e["content_block"] for e in got if e["type"] == "content_block_start"]
    assert [b["type"] for b in blocks] == ["text", "tool_use", "tool_use"]
    assert [e["index"] for e in got if e["type"] == "content_block_stop"] == [0, 1, 2]
    inputs = [json.loads(e["delta"]["partial_json"]) for e in got if "partial_json" in e.get("delta", {})]
    assert inputs == [{"q": "\u00e9"}, {}]
    one, two = blocks[1]["id"], blocks[2]["id"]
    assert one != two
    assert all(c.isascii() and (c.isalnum() or c in "_-") for c in one)

    picture = {"type": "base64", "media_type": "image/png", "data": "QUJD"}
    sent = ready(messages=[
        {"role": "user", "content": "Find"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": MARKER, "signature": "x"},
            {"type": "text", "text": "Wait."},
            {"type": "tool_use", "id": one, "name": "find", "input": {"q": "\u00e9"}},
            {"type": "tool_use", "id": two, "name": "find", "input": {}}]},
        # The other way round, and one after a text: Google wants the order of the calls.
        {"role": "user", "content": [
            {"type": "text", "text": "And?"},
            {"type": "tool_result", "tool_use_id": two, "content": "broken", "is_error": True},
            {"type": "tool_result", "tool_use_id": one, "content": [
                {"type": "text", "text": "found"}, {"type": "image", "source": picture}]}]},
        {"role": "user", "content": "Well?"},
    ])["contents"]  # fmt: skip
    assert sent == [
        {"role": "user", "parts": [{"text": "Find"}]},
        {"role": "model", "parts": [{"text": "Wait."}, a, {"functionCall": {"name": "find", "args": {}}}]},
        {"role": "user", "parts": [
            {"functionResponse": {"name": "find", "response": {"output": "found"}, "parts": [
                {"inlineData": {"mimeType": "image/png", "data": "QUJD"}}]}},
            {"functionResponse": {"name": "find", "response": {"error": "broken"}}},
            {"text": "And?"}, {"text": "Well?"}]},
    ]  # fmt: skip


@pytest.mark.parametrize("signature", [None, 5, "", "not base64!"])
def test_a_call_without_a_usable_signature(signature):
    """Also what happens to a call that Claude made before the model was changed."""
    for call_id in (gemini._call_id(signature), "toolu_1"):
        sent = ready(messages=[
            {"role": "user", "content": "x"},
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": call_id, "name": "a", "input": {}},
                {"type": "tool_use", "id": "toolu_2", "name": "b", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id}]},
        ])  # fmt: skip
        first, second = sent["contents"][1]["parts"]
        assert first["thoughtSignature"] == gemini.UNSIGNED
        assert "thoughtSignature" not in second


def test_tools_and_the_choice():
    form = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
    tools = [{"name": "find", "description": "Finds.", "input_schema": form},
             {"name": "list", "input_schema": {"type": "object", "properties": {}}}]  # fmt: skip
    sent = ready(tools=tools)
    assert "toolConfig" not in sent
    assert sent["tools"] == [{"functionDeclarations": [
        {"name": "find", "description": "Finds.", "parametersJsonSchema": form}, {"name": "list"}]}]  # fmt: skip
    for choice, mode in [
        ({"type": "auto"}, {"mode": "AUTO"}),
        ({"type": "any"}, {"mode": "ANY"}),
        ({"type": "none"}, {"mode": "NONE"}),
        ({"type": "tool", "name": "find"}, {"mode": "ANY", "allowedFunctionNames": ["find"]}),
    ]:
        assert ready(tools=tools, tool_choice=choice)["toolConfig"] == {"functionCallingConfig": mode}


# --------------------------------------------------------- forms, effort, limits


def test_an_answer_in_a_form():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False}
    sent = ready(output_config={"format": {"type": "json_schema", "schema": schema}})
    assert sent["generationConfig"]["responseFormat"] == {
        "text": {"mimeType": "APPLICATION_JSON", "schema": schema}
    }


@pytest.mark.parametrize(("model", "change", "level"), [
    (FLASH, {"output_config": {"effort": "max"}}, "HIGH"),
    (FLASH, {"output_config": {"effort": "medium"}}, "MEDIUM"),
    (FLASH, {"output_config": ..., "thinking": {"type": "disabled"}}, "LOW"),
    (FLASH, {"output_config": ...}, None),
    (LITE, {"output_config": ...}, "LOW"),
    (LITE, {"output_config": {"effort": "high"}}, "HIGH"),
])  # fmt: skip
def test_how_much_to_think(model, change, level):
    config = ready(model, **change)["generationConfig"]
    assert config.get("thinkingConfig", {}).get("thinkingLevel") == level


def test_only_known_fields_are_sent():
    sent = ready(temperature=0.5, top_p=0.9, top_k=5, cache_control={"type": "ephemeral"})
    assert set(sent) == {"contents", "systemInstruction", "generationConfig"}
    assert set(sent["generationConfig"]) <= {"maxOutputTokens", "thinkingConfig", "responseFormat"}


@pytest.mark.parametrize("change", [
    {"system": [{"type": "image", "source": {
        "type": "base64", "media_type": "image/png", "data": "A" * 400_000}}]},
    {"messages": [{"role": "system", "content": "x"}]},
    {"messages": [{"role": "user", "content": ""}]},
    {"messages": [{"role": "user", "content": [{"type": "text", "text": 5}]}]},
    {"messages": [{"role": "user", "content": [{"type": "tool_use", "id": "a", "name": "b"}]}]},
    {"messages": [{"role": "assistant", "content": [{"type": "tool_result", "tool_use_id": "a"}]}]},
    {"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": MARKER}]}]},
    {"messages": [{"role": "assistant", "content": [
        {"type": "tool_use", "id": "a", "name": "b", "input": MARKER}]}]},
    {"messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/gif", "data": "QQ"}}]}]},
    {"tools": [{"input_schema": {}}]},
    {"tools": [{"name": "a", "input_schema": {}}], "tool_choice": {"type": MARKER}},
    {"output_config": {"effort": MARKER}},
    {"output_config": {"format": {"type": MARKER}}},
])  # fmt: skip
async def test_a_request_that_cannot_be_translated_is_refused_before_it_costs(ask, change):
    w, reply, sent = await ask(**change)
    problem(reply, 400, "invalid_request_error")
    assert MARKER not in reply.text
    assert sent is None and w.spent() == 0


def test_the_most_a_call_can_cost_counts_the_picture_not_its_data():
    data = "A" * 400_000
    picture = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}
    asked = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "b", "input": {}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": [picture]}, picture]},
    ]  # fmt: skip
    checked = messages.check(json.dumps(body(messages=asked)).encode(), 16_000)
    sent, tokens = gemini.ready(checked, FLASH)
    assert tokens == len(sent) - 2 * len(data) + 2 * messages.IMAGE_TOKENS + messages.EXTRA_TOKENS


# ------------------------------------------------------------ what goes wrong


@pytest.mark.parametrize(("why", "reason"), [("MAX_TOKENS", "max_tokens"), ("SAFETY", "refusal")])
async def test_an_answer_that_ran_out(ask, why, reason):
    w, reply, _ = await ask(reply=stream(sse(piece({"text": "a"}), last(why))))
    got = events(reply)
    assert [e["type"] for e in got[-3:]] == ["content_block_stop", "message_delta", "message_stop"]
    assert got[-2]["delta"]["stop_reason"] == reason
    assert w.spent() == COST


async def test_a_question_that_google_refuses(ask):
    blocked = {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT", "blockReasonMessage": MARKER},
               "usageMetadata": {"promptTokenCount": 1000, "totalTokenCount": 1000}}  # fmt: skip
    w, reply, _ = await ask(reply=stream(sse(blocked)))
    got = events(reply)
    assert [e["type"] for e in got] == ["message_start", "message_delta", "message_stop"]
    assert got[1]["delta"]["stop_reason"] == "refusal"
    assert MARKER not in reply.text and w.spent() == 1500


@pytest.mark.parametrize("usage", [
    None, {}, {"promptTokenCount": 5}, {"promptTokenCount": "5", "totalTokenCount": 9},
    {"promptTokenCount": 5, "totalTokenCount": 4},
])  # fmt: skip
async def test_without_a_final_count_the_full_amount_stays(ask, usage):
    w, reply, _ = await ask(reply=stream(sse(piece({"text": "a"}), last(usage=usage))))
    assert events(reply)[-2]["usage"] == {"output_tokens": 0}
    record = w.traces.written[0][1]
    assert record["outcome"] == "no_count"
    assert w.spent() == w.held[0]


def test_output_that_google_does_not_explain_still_counts():
    assert gemini._usage({"promptTokenCount": 10, "candidatesTokenCount": 1, "totalTokenCount": 50})[
        "output_tokens"] == 40  # fmt: skip


@pytest.mark.parametrize(("end", "outcome"), [
    ([{"error": {"code": 503, "status": "UNAVAILABLE", "message": MARKER}}], "overloaded_error"),
    ([{"error": {"code": 500, "status": MARKER, "message": MARKER}}], "http_error"),
    ([last("MALFORMED_FUNCTION_CALL")], "ended_early"),
    ([last(MARKER)], "ended_early"),
    ([], "ended_early"),
])  # fmt: skip
async def test_an_answer_that_breaks_off_is_never_taken_for_a_whole_one(ask, caplog, end, outcome):
    caplog.set_level(logging.DEBUG)
    w, reply, _ = await ask(reply=stream(sse(piece({"text": "a"}), *end)))
    got = events(reply)
    assert got[-1]["type"] == "error"
    assert got[-1]["error"]["message"].startswith(gateway.MARK_CUT)
    record = w.traces.written[0][1]
    assert record["outcome"] == outcome
    assert w.spent() == w.held[0]
    kept = "\n".join(r.getMessage() for r in caplog.records) + json.dumps(w.traces.written)
    assert MARKER not in kept + reply.text


def _lab(status: int, word: str, headers: dict | None = None) -> httpx.Response:
    error = {"error": {"code": status, "status": word, "message": MARKER}}
    return httpx.Response(status, json=error, headers=headers or {})


@pytest.mark.parametrize(("lab", "status", "kind", "free"), [
    (_lab(400, "INVALID_ARGUMENT"), 400, "invalid_request_error", True),
    (httpx.Response(400, json=[{"error": {"status": "INVALID_ARGUMENT"}}]), 400, "invalid_request_error", True),
    (_lab(401, "UNAUTHENTICATED"), 502, "api_error", True),
    (_lab(403, "PERMISSION_DENIED"), 502, "api_error", True),
    (_lab(404, "NOT_FOUND"), 502, "api_error", True),
    (_lab(429, "RESOURCE_EXHAUSTED", {"retry-after": "7"}), 429, "rate_limit_error", True),
    (_lab(503, "UNAVAILABLE"), 529, "overloaded_error", True),
    # Google charges only for a request it answered with 200.
    (_lab(500, "INTERNAL"), 502, "api_error", True),
    (httpx.Response(502, text=MARKER), 502, "api_error", True),
    (httpx.Response(200, text=MARKER), 502, "api_error", False),
    (stream(sse({"error": {"status": "RESOURCE_EXHAUSTED"}})), 429, "rate_limit_error", False),
])  # fmt: skip
async def test_a_call_google_refuses(ask, lab, status, kind, free):
    w, reply, _ = await ask(reply=lab)
    assert reply.status_code == status
    assert reply.json()["error"]["type"] == kind
    assert MARKER not in reply.text + json.dumps(w.traces.written)
    assert w.spent() == (0 if free else w.held[0])


@pytest.mark.parametrize("step", ["google_exchange", "google_account"])
async def test_a_sign_in_google_refuses_costs_nothing_and_leaks_nothing(make, caplog, step):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    w = make(settings={"GATEWAY_MODELS": json.dumps({"play-planner": FLASH})})
    w.fakes.reply(step, httpx.Response(403, json={"error": {
        "code": 403, "status": "PERMISSION_DENIED", "message": f"{GOOGLE_FEDERATED} {MARKER}"}}))  # fmt: skip
    _, token = await w.signed_in()
    reply = await w.ask(token)
    await w.quiet()
    problem(reply, 503, "api_error", "gateway_unavailable")
    assert w.spent() == 0 and not w.fakes.requests_to("google_call")
    assert w.traces.written[0][1]["outcome"] == "exchange_PERMISSION_DENIED"
    kept = "\n".join(r.getMessage() for r in caplog.records) + json.dumps(w.traces.written) + reply.text
    assert GOOGLE_FEDERATED not in kept and MARKER not in kept


async def test_a_refused_token_is_not_used_again(make):  # noqa: F811
    w = make(settings={"GATEWAY_MODELS": json.dumps({"play-planner": FLASH})})
    _, token = await w.signed_in()
    w.fakes.reply("google_call", _lab(401, "UNAUTHENTICATED"))
    await w.ask(token)
    w.fakes.reply("google_call", stream(WHOLE))
    assert (await w.ask(token)).status_code == 200
    assert len(w.fakes.requests_to("google_account")) == 2


# ---------------------------------------------------------------- the settings


@pytest.mark.parametrize("name", list(providers._GOOGLE_SETTINGS))
def test_google_settings_are_checked_at_the_start(make, monkeypatch, name):  # noqa: F811
    chosen = {"GATEWAY_MODELS": json.dumps({"play-planner": LITE})}
    make(settings=chosen)
    for wrong in ("x/../y", FULL_ENV[name] + "/x", FULL_ENV[name] + "\n", FULL_ENV[name] + "?a=1"):
        with pytest.raises(providers.ConfigError) as caught:
            providers.GoogleConfig.from_env({**FULL_ENV, name: wrong})
        assert caught.value.invalid == [name]
    monkeypatch.delenv(name)
    make()  # Claude does not need it
    with pytest.raises(providers.ConfigError) as caught:
        make(settings=chosen)
    assert caught.value.missing == [name]
