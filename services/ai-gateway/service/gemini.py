"""One call to a Gemini model at Google.

Like responses.py: the apps speak Claude's Messages format whoever answers.
This file writes the checked request again for Google's generateContent API,
and turns the reply back into Claude's events while it arrives.

What does not carry over:
- temperature, top_p and top_k are left out, as for OpenAI's models.
- Claude's thinking in an earlier turn is left out, and Gemini's own thoughts
  are not asked for.
- cache_control is left out. Gemini caches a long prompt by itself.

What has to carry over: when Gemini asks for a tool it adds a signature, and
refuses the next request when that is missing. Claude's format has no place for
it, so it travels inside the tool call's ID, which the app sends back as it is.

Sources, read 26 December 2026, all on docs.cloud.google.com: the reference of
streamGenerateContent, GenerateContentResponse and GenerationConfig, and the
pages "Thinking", "Thought signatures", "Function calling", "Structured output",
"Image understanding", "API errors" and "Locations". `alt=sse` is not in that
reference; it is what Google's own Python client sends.

A first real call, a short text question to gemini-3.5-flash-lite, was answered
and counted on 26 December 2026.

Not confirmed: that text may follow a tool's result in one message, and
anything else with tools, pictures or forms.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from typing import Any

import httpx

from . import messages, providers
from .messages import BadRequest, Checked, Cut
from .responses import BY_STATUS, EFFORTS, _arguments, _blocks, _object, _sent, _string, _text, _texts

# Google does not list GIF.
IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})

# Google's words for what went wrong, in the words the gateway already knows.
ERRORS = {
    "INVALID_ARGUMENT": "invalid_request_error",
    "FAILED_PRECONDITION": "invalid_request_error",
    "UNAUTHENTICATED": "authentication_error",
    "PERMISSION_DENIED": "permission_error",
    "NOT_FOUND": "not_found_error",
    "RESOURCE_EXHAUSTED": "rate_limit_error",
    "UNAVAILABLE": "overloaded_error",
    "DEADLINE_EXCEEDED": "timeout_error",
    "INTERNAL": "api_error",
    "UNKNOWN": "api_error",
}
# Stopped because of what was said. Any other reason that is not STOP or
# MAX_TOKENS means the answer is broken.
DECLINED = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "MODEL_ARMOR"}
)

# A tool call's ID as this file makes it, with Google's signature at the end.
_SIGNED = re.compile(r"gemini_[0-9a-f]{32}_([A-Za-z0-9_-]+)")
_BASE64 = re.compile(r"[A-Za-z0-9+/_-]+={0,2}")
# Google's own word for a call that has none, such as one Claude made before the
# model was changed.
UNSIGNED = "skip_thought_signature_validator"


# --------------------------------------------------------------- the request


def ready(checked: Checked, model: str) -> tuple[bytes, int]:
    """The exact bytes to send, and the most tokens they could be. The model's
    name is not in them: it is part of the address."""
    _, name = providers.split_model(model)
    body = checked.body
    contents = _contents(body["messages"])
    request: dict[str, Any] = {"contents": contents}
    if system := _texts(body.get("system")):
        request["systemInstruction"] = {"parts": [{"text": text} for text in system]}
    if tools := body.get("tools"):
        request["tools"] = [{"functionDeclarations": [_tool(tool) for tool in tools]}]
        if (choice := _tool_choice(body.get("tool_choice"))) is not None:
            request["toolConfig"] = {"functionCallingConfig": choice}
    # Thinking counts towards this limit, so it also limits the cost.
    config: dict[str, Any] = {"maxOutputTokens": checked.max_tokens}
    options = _object(body.get("output_config"), "output_config")
    if level := _level(options.get("effort"), body.get("thinking"), name):
        config["thinkingConfig"] = {"thinkingLevel": level}
    if (wanted := options.get("format")) is not None:
        config["responseFormat"] = {"text": _format(_object(wanted, "output_config"))}
    request["generationConfig"] = config
    return messages.encoded(request, _pictures(contents))


def _pictures(contents: list[dict[str, Any]]) -> tuple[int, ...]:
    """The length of each picture's data, read from what is really sent."""
    return tuple(
        len(piece["inlineData"]["data"])
        for content in contents
        for part in content["parts"]
        for piece in (part, *part.get("functionResponse", {}).get("parts", ()))
        if "inlineData" in piece
    )


def _contents(asked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Google wants all calls of one step in one message and all their results in
    the next, in the same order. Neighbours with the same role become one."""
    turns: list[tuple[str, list[tuple[int, dict[str, Any]]]]] = []
    calls: dict[str, tuple[int, str]] = {}  # ID: (which call it was, the tool's name)
    for message in asked:
        role = message.get("role")
        if role not in ("user", "assistant"):
            raise BadRequest("a message's role must be user or assistant")
        parts = [
            _said(block, calls) if role == "assistant" else _given(block, calls)
            for block in _blocks(message.get("content"))
            # Google refuses empty text.
            if not (block["type"] == "text" and block.get("text") == "")
            and not (role == "assistant" and block["type"] in ("thinking", "redacted_thinking"))
        ]
        if turns and turns[-1][0] == role:
            turns[-1][1].extend(parts)
        elif parts:
            turns.append((role, parts))
    if not turns:
        raise BadRequest("messages is missing")
    contents = []
    for role, parts in turns:
        if role == "user":
            parts.sort(key=lambda part: part[0])  # results first; the rest keeps its order
        made = [part for _, part in parts]
        first = next((part for part in made if "functionCall" in part), None)
        if first is not None:
            first.setdefault("thoughtSignature", UNSIGNED)
        contents.append({"role": "model" if role == "assistant" else "user", "parts": made})
    return contents


def _said(block: dict[str, Any], calls: dict[str, tuple[int, str]]) -> tuple[int, dict[str, Any]]:
    """One block of an earlier answer."""
    if block["type"] == "text":
        return 0, {"text": _string(block.get("text"), "text")}
    if block["type"] != "tool_use":
        raise BadRequest("a message holds a kind of block that does not belong there")
    call_id, name = _string(block.get("id"), "id"), _string(block.get("name"), "name")
    calls[call_id] = len(calls), name
    part: dict[str, Any] = {
        "functionCall": {"name": name, "args": _object(block.get("input"), "input")}
    }
    if signed := _SIGNED.fullmatch(call_id):
        text = signed[1].replace("-", "+").replace("_", "/")
        part["thoughtSignature"] = text + "=" * (-len(text) % 4)
    return 0, part


def _given(block: dict[str, Any], calls: dict[str, tuple[int, str]]) -> tuple[int, dict[str, Any]]:
    """One block from the app, and its place: a tool's result goes where its call was."""
    if block["type"] != "tool_result":
        return len(calls), _part(block)
    call = calls.get(_string(block.get("tool_use_id"), "tool_use_id"))
    if call is None:
        raise BadRequest("a tool's result has no call before it")
    parts = [_part(inner) for inner in _blocks(block.get("content"))]
    text = "\n".join(part["text"] for part in parts if "text" in part)
    made: dict[str, Any] = {
        "name": call[1],
        "response": {"error" if block.get("is_error") else "output": text},
    }
    if pictures := [part for part in parts if "inlineData" in part]:
        made["parts"] = pictures
    return call[0], {"functionResponse": made}


def _part(block: dict[str, Any]) -> dict[str, Any]:
    if block["type"] == "text":
        return {"text": _string(block.get("text"), "text")}
    if block["type"] != "image":
        raise BadRequest("a message holds a kind of block that does not belong there")
    kind = block["source"].get("media_type")
    if not isinstance(kind, str) or kind not in IMAGE_TYPES:
        raise BadRequest("a picture must be a JPEG, PNG or WebP")
    # Up to 1,120 tokens each at the default size.
    return {"inlineData": {"mimeType": kind, "data": block["source"]["data"]}}


def _tool(tool: dict[str, Any]) -> dict[str, Any]:
    made: dict[str, Any] = {"name": _string(tool.get("name"), "name")}
    schema = _object(tool.get("input_schema"), "input_schema")
    # A tool without inputs is sent without a form. Google warns that an open
    # one makes some models write a call that cannot be read.
    if schema.get("properties"):
        made["parametersJsonSchema"] = schema
    if tool.get("description") is not None:
        made["description"] = _string(tool["description"], "description")
    return made


def _tool_choice(value: Any) -> dict[str, Any] | None:
    choice = _object(value, "tool_choice")
    if not choice:
        return None
    if choice.get("type") == "tool":
        return {"mode": "ANY", "allowedFunctionNames": [_string(choice.get("name"), "name")]}
    for theirs, ours in (("auto", "AUTO"), ("any", "ANY"), ("none", "NONE")):
        if choice.get("type") == theirs:
            return {"mode": ours}
    raise BadRequest("tool_choice is not one this gateway accepts")


def _level(asked: Any, thinking: Any, name: str) -> str | None:
    """How much to think. It cannot be switched off. The lowest level, MINIMAL, is
    never used: some models refuse it, and others then refuse a conversation
    without signatures. Flash-Lite would pick it by itself, so there LOW is said."""
    if asked is None:
        off = _object(thinking, "thinking").get("type") == "disabled"
        return "LOW" if off or name.endswith("-lite") else None
    if asked not in EFFORTS:
        raise BadRequest("effort is not one this gateway accepts")
    return {"low": "LOW", "medium": "MEDIUM"}.get(asked, "HIGH")


def _format(wanted: dict[str, Any]) -> dict[str, Any]:
    if wanted.get("type") != "json_schema":
        raise BadRequest("output_config.format must be json_schema")
    return {"mimeType": "APPLICATION_JSON", "schema": _object(wanted.get("schema"), "schema")}


# ----------------------------------------------------------------- the reply


class Call(messages.Call):
    """Like messages.Call, for Google. A reply is a row of pieces, each shaped like
    a whole answer, and the piece with a finishReason is the last."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        config: providers.GoogleConfig,
        token: str,
        body: bytes,
        name: str,
    ) -> None:
        request = client.build_request(
            "POST",
            f"{config.models_url}/{name}:streamGenerateContent?alt=sse",
            headers={
                "authorization": f"Bearer {token}",
                "accept": "text/event-stream",
                "content-type": "application/json",
            },
            content=body,
            # Nothing is sent while the model thinks (see responses.py).
            timeout=httpx.Timeout(240.0, connect=10.0),
        )
        super().__init__(client, request)
        self._begun = False
        self._writing = False  # a block of text is open
        self._blocks = 0
        self._tools = False

    def _error(self, value: Any, status: int | None = None) -> str:
        # Without alt=sse Google answers with a list, so an error may stand in one.
        value = value[0] if isinstance(value, list) and value else value
        error = value.get("error") if isinstance(value, dict) else None
        word = error.get("status") if isinstance(error, dict) else None
        if isinstance(word, str) and word in ERRORS:
            return ERRORS[word]
        return BY_STATUS.get(status or 0, "http_error")

    def _refused(self, status: int, value: Any, retry_after: str | None) -> messages.Refused:
        kind = self._error(value, status)
        # Google's price page: only a request answered with 200 is charged.
        return messages.Refused(529 if status == 503 else status, kind, False, retry_after)

    def _translate(self, frame: bytes) -> Iterator[tuple[dict[str, Any], bytes]]:
        piece = messages.parsed(frame)
        if "error" in piece:
            raise Cut(self._error(piece))
        if not self._begun:
            self._begun = True
            yield _sent(self._begin(piece))
        candidates = piece.get("candidates")
        candidate = candidates[0] if isinstance(candidates, list) and candidates else None
        candidate = candidate if isinstance(candidate, dict) else {}
        content = candidate.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        for part in parts if isinstance(parts, list) else ():
            if not isinstance(part, dict):
                continue
            if part.get("thought") is True:
                if _text(part.get("text")):
                    self.reply.output()
            else:
                yield from self._part(part)
        reason = candidate.get("finishReason")
        feedback = piece.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            reason = "SAFETY"  # the question itself was refused; there is no answer
        if reason:
            yield from self._end(reason, piece.get("usageMetadata"))

    def _begin(self, piece: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "message_start",
            "message": {
                "id": _text(piece.get("responseId")),
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": f"google/{_text(piece.get('modelVersion'))}",
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        }

    def _part(self, part: dict[str, Any]) -> Iterator[tuple[dict[str, Any], bytes]]:
        call = part.get("functionCall")
        if isinstance(call, dict):
            yield from self._close()
            self._tools = True
            tool = {
                "type": "tool_use",
                "id": _call_id(part.get("thoughtSignature")),
                "name": _text(call.get("name")),
                "input": {},
            }
            yield self._start(tool)
            args = call.get("args")
            written = json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False)
            yield self._delta(_arguments(written))
            yield self._stop()
        elif text := _text(part.get("text")):
            if not self._writing:
                yield self._start({"type": "text", "text": ""})
                self._writing = True
            yield self._delta({"type": "text_delta", "text": text})

    def _start(self, block: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        self._blocks += 1
        index = self._blocks - 1
        return _sent({"type": "content_block_start", "index": index, "content_block": block})

    def _delta(self, delta: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        return _sent({"type": "content_block_delta", "index": self._blocks - 1, "delta": delta})

    def _stop(self) -> tuple[dict[str, Any], bytes]:
        return _sent({"type": "content_block_stop", "index": self._blocks - 1})

    def _close(self) -> Iterator[tuple[dict[str, Any], bytes]]:
        if self._writing:
            self._writing = False
            yield self._stop()

    def _end(self, why: Any, counts: Any) -> Iterator[tuple[dict[str, Any], bytes]]:
        if why == "STOP":
            reason = "tool_use" if self._tools else "end_turn"
        elif why == "MAX_TOKENS":
            reason = "max_tokens"
        elif isinstance(why, str) and why in DECLINED:
            reason = "refusal"
        else:
            raise Cut("ended_early")
        yield from self._close()
        usage = _usage(counts)
        end = {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None}}
        # The app needs a number. The gateway must know when there was none.
        yield {**end, "usage": usage}, _sent({**end, "usage": messages.app_usage(usage)})[1]
        yield _sent({"type": "message_stop"})


def _call_id(signature: Any) -> str:
    """A new ID that brings the signature back with the tool's result. Only
    letters that Claude's own IDs may have, in case the model is changed."""
    made = f"gemini_{uuid.uuid4().hex}"
    if not isinstance(signature, str) or not _BASE64.fullmatch(signature):
        return made
    return f"{made}_{signature.rstrip('=').replace('+', '-').replace('/', '_')}"


def _usage(value: Any) -> dict[str, int]:
    """Google's counts in Claude's words. Empty when the final count is missing.

    Google's prompt count holds the cached tokens too. Thinking is counted apart
    from the answer and costs the same. Writing to the cache costs nothing extra."""

    def number(name: str) -> int | None:
        found = value.get(name) if isinstance(value, dict) else None
        ok = isinstance(found, int) and not isinstance(found, bool) and found >= 0
        return found if ok else None

    prompt, total = number("promptTokenCount"), number("totalTokenCount")
    if prompt is None or total is None or total < prompt:
        return {}
    # Whatever is in the total and not in the prompt counts as output, the dearer kind.
    said = (number("candidatesTokenCount") or 0) + (number("thoughtsTokenCount") or 0)
    cached = number("cachedContentTokenCount")
    read = min(cached or 0, prompt)
    return {
        "input_tokens": prompt - read,
        **({"cache_read_input_tokens": read} if cached is not None else {}),
        "output_tokens": max(said, total - prompt),
    }
