"""A local model in place of a lab: Ollama on this machine.

Ollama's chat completions path is used ("OpenAI compatibility" in Ollama's
documentation, https://docs.ollama.com/api/openai-compatibility, read on
26 December 2026). That page lists `response_format`, `stream_options` with
`include_usage`, `reasoning_effort` and pictures as base64. Ollama's own
Messages path was tried first and ignores the form an answer must have, so it
cannot give the apps their structured answers.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx

from service import messages
from service.messages import BadRequest, Cut
from service.providers import split_model

# Ollama's own words for why a reply ended, in Claude's.
ENDS = {"stop": "end_turn", "length": "max_tokens"}


def ready(checked: messages.Checked, model: str) -> tuple[bytes, int]:
    """Claude's request as a chat completions request."""
    asked = checked.body
    if asked.get("tools"):
        raise BadRequest("the local model takes no tools")
    turns: list[dict[str, Any]] = []
    if asked.get("system"):
        turns.append({"role": "system", "content": _parts(asked["system"])})
    for message in asked["messages"]:
        role = message.get("role")
        if role not in ("user", "assistant"):
            raise BadRequest("a message must come from the user or the assistant")
        turns.append({"role": role, "content": _parts(message.get("content"))})
    body: dict[str, Any] = {
        "model": split_model(model)[1],
        "messages": turns,
        "max_tokens": checked.max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        # Thinking makes a small model on a laptop too slow for the apps' time limits.
        "reasoning_effort": "none",
    }
    for ours, theirs in (("temperature", "temperature"), ("top_p", "top_p"), ("stop_sequences", "stop")):
        if ours in asked:
            body[theirs] = asked[ours]
    config = asked.get("output_config")
    wanted = config.get("format") if isinstance(config, dict) else None
    if isinstance(wanted, dict):
        if wanted.get("type") != "json_schema" or not isinstance(wanted.get("schema"), dict):
            raise BadRequest("the answer's form must be a JSON schema")
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": wanted["schema"]},
        }
    return messages.encoded(body, checked.pictures)


def _parts(content: Any) -> Any:
    if isinstance(content, str):
        return content
    parts: list[dict[str, Any]] = []
    for block in content or []:
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            parts.append({"type": "text", "text": block["text"]})
        elif kind == "image":
            source = block["source"]
            kind_of_picture = source.get("media_type")
            if not isinstance(kind_of_picture, str):
                raise BadRequest("a picture must say what kind it is")
            url = f"data:{kind_of_picture};base64,{source['data']}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        else:
            raise BadRequest("the local model takes text and pictures only")
    return parts


def _sent(event: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return event, f"event: {event['type']}\ndata: {data}\n\n".encode(errors="replace")


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class Call(messages.Call):
    """One call to Ollama. Its pieces go to the app as Claude's events."""

    def __init__(self, client: httpx.AsyncClient, base_url: str, body: bytes, model: str) -> None:
        request = client.build_request(
            "POST",
            f"{base_url}/v1/chat/completions",
            headers={"accept": "text/event-stream", "content-type": "application/json"},
            content=body,
        )
        super().__init__(client, request)
        self._model = model
        self._begun = False
        self._writing = False
        self._end: str | None = None
        self._usage: dict[str, int] = {}

    def _translate(self, frame: bytes) -> Iterator[tuple[dict[str, Any], bytes]]:
        if frame.strip() == b"data: [DONE]":
            yield from self._finish()
            return
        piece = messages.parsed(frame)
        if "error" in piece:
            raise Cut("api_error")
        if not self._begun:
            self._begun = True
            yield _sent(
                {
                    "type": "message_start",
                    "message": {
                        "id": piece["id"] if isinstance(piece.get("id"), str) else "",
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "model": self._model,
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": {"input_tokens": 0, "output_tokens": 0},
                    },
                }
            )
        choices = piece.get("choices")
        for choice in choices if isinstance(choices, list) else []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta")
            text = delta.get("content") if isinstance(delta, dict) else None
            if isinstance(text, str) and text:
                if not self._writing:
                    self._writing = True
                    block = {"type": "text", "text": ""}
                    yield _sent({"type": "content_block_start", "index": 0, "content_block": block})
                delta = {"type": "text_delta", "text": text}
                yield _sent({"type": "content_block_delta", "index": 0, "delta": delta})
            if choice.get("finish_reason") is not None:
                self._end = ENDS.get(choice["finish_reason"])
                if self._end is None:
                    raise Cut("ended_early")
        usage = piece.get("usage")
        if isinstance(usage, dict):
            prompt, output = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
            if prompt is not None and output is not None:
                self._usage = {"input_tokens": prompt, "output_tokens": output}

    def _finish(self) -> Iterator[tuple[dict[str, Any], bytes]]:
        if not self._begun or self._end is None:
            raise Cut("ended_early")
        if self._writing:
            yield _sent({"type": "content_block_stop", "index": 0})
        end = {"type": "message_delta", "delta": {"stop_reason": self._end, "stop_sequence": None}}
        # The app needs a number. The gateway must know when there was none.
        yield {**end, "usage": self._usage}, _sent({**end, "usage": self._usage or {"output_tokens": 0}})[1]
        yield _sent({"type": "message_stop"})
