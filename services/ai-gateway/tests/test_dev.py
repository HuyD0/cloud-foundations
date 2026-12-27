"""The gateway on a developer's machine (dev/): a local model, no proof at sign-in."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from dev import app as dev_app
from service import app as hosted
from service import prices

pytestmark = pytest.mark.anyio

INSTALL = "ab" * 32
HERE = Path(__file__).resolve().parent.parent


def piece(**fields) -> bytes:
    return b"data: " + json.dumps({"id": "chatcmpl-1", **fields}).encode() + b"\n\n"


def said(text: str, end: str = "stop") -> bytes:
    """A reply as Ollama streams it: the words, why it ended, the count, the end mark."""
    words = b"".join(piece(choices=[{"index": 0, "delta": {"content": w}}]) for w in text)
    last = piece(choices=[{"index": 0, "delta": {}, "finish_reason": end}])
    count = piece(choices=[], usage={"prompt_tokens": 21, "completion_tokens": 5})
    return words + last + count + b"data: [DONE]\n\n"


class Dev:
    def __init__(self, tmp_path: Path, **env: str) -> None:
        self.asked: list[httpx.Request] = []
        self.reply: httpx.Response | Exception = self.stream(said("hello"))
        self.records = tmp_path / "records.jsonl"
        settings = {"DEV_RECORDS": str(self.records), **env}
        self.app = dev_app.build(httpx.MockTransport(self.ollama), settings)
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(self.app), base_url="http://127.0.0.1:8080"
        )

    @staticmethod
    def stream(content: bytes) -> httpx.Response:
        return httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})

    def ollama(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    async def token(self, app: str = "my-app") -> str:
        reply = await self.http.post("/dev/session", json={"app": app, "install": INSTALL})
        assert reply.status_code == 200, reply.text
        return reply.json()["token"]

    async def ask(self, **fields) -> httpx.Response:
        body = {
            "model": "my-app-ask",
            "max_tokens": 100,
            "stream": True,
            "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
            **fields,
        }
        headers = {"authorization": f"Bearer {await self.token()}"}
        reply = await self.http.post("/ai-gateway/anthropic/v1/messages", json=body, headers=headers)
        await self.app.state.gateway.close()  # waits for the record
        return reply

    def sent(self) -> dict:
        return json.loads(self.asked[-1].content)

    def kept(self) -> list[dict]:
        return [json.loads(line) for line in self.records.read_text().splitlines()]


@pytest.fixture
def dev(tmp_path, monkeypatch) -> Dev:
    monkeypatch.setattr(prices, "PRICES", dict(prices.PRICES))
    return Dev(tmp_path)


def events(reply: httpx.Response) -> list[dict]:
    return [json.loads(line[5:]) for line in reply.text.splitlines() if line.startswith("data:")]


async def test_an_app_gets_claudes_events_from_the_local_model(dev):
    reply = await dev.ask(system="Be brief.")
    assert reply.status_code == 200, reply.text
    got = events(reply)
    assert [e["type"] for e in got] == [
        "message_start", "content_block_start", *["content_block_delta"] * 5,
        "content_block_stop", "message_delta", "message_stop",
    ]  # fmt: skip
    assert "".join(e["delta"]["text"] for e in got if e["type"] == "content_block_delta") == "hello"
    assert got[-2]["delta"]["stop_reason"] == "end_turn"
    assert got[-2]["usage"] == {"input_tokens": 21, "output_tokens": 5}
    assert str(dev.asked[-1].url) == "http://127.0.0.1:11434/v1/chat/completions"
    assert "authorization" not in dev.asked[-1].headers
    sent = dev.sent()
    assert sent["model"] == "llama3.1:8b" and sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}
    assert sent["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
    ]


async def test_the_form_of_the_answer_reaches_the_model(dev):
    schema = {"type": "object", "properties": {"hour": {"type": "integer"}}, "required": ["hour"]}
    await dev.ask(
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        thinking={"type": "adaptive", "display": "summarized"},
        cache_control={"type": "ephemeral"},
    )
    assert dev.sent()["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "schema": schema},
    }
    assert dev.sent()["reasoning_effort"] == "none"


async def test_a_picture_goes_as_a_data_address(dev):
    picture = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    await dev.ask(messages=[{"role": "user", "content": [picture]}])
    part = dev.sent()["messages"][0]["content"][0]
    assert part == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}


async def test_what_the_local_model_cannot_do_is_refused_plainly(dev):
    tool = {"name": "look", "description": "x", "input_schema": {"type": "object"}}
    reply = await dev.ask(tools=[tool])
    assert reply.status_code == 400 and "no tools" in reply.json()["error"]["message"]
    assert dev.asked == []


async def test_the_record_names_the_local_model_and_costs_nothing(dev):
    await dev.ask()
    (record,) = dev.kept()
    assert record["app"] == "my-app" and record["logical_model"] == "my-app-ask"
    assert (record["provider"], record["model"]) == ("ollama", "ollama/llama3.1:8b")
    assert (record["outcome"], record["cost_micros"], record["cost_basis"]) == ("ok", 0, "real")
    assert (record["input_tokens"], record["output_tokens"]) == (21, 5)
    assert record["install"] == INSTALL[:12]


async def test_a_feature_can_have_a_model_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(prices, "PRICES", dict(prices.PRICES))
    dev = Dev(tmp_path, DEV_MODEL="gemma3:12b", DEV_MODELS='{"my-app-ask": "qwen3:14b"}')
    await dev.ask()
    assert dev.sent()["model"] == "qwen3:14b"
    dev = Dev(tmp_path, DEV_MODEL="gemma3:12b")
    await dev.ask(model="my-app-other")
    assert dev.sent()["model"] == "gemma3:12b"


async def test_a_reply_that_ran_out_of_room_says_so(dev):
    dev.reply = dev.stream(said("he", end="length"))
    got = events(await dev.ask())
    assert got[-2]["delta"]["stop_reason"] == "max_tokens"
    assert dev.kept()[0]["outcome"] == "max_tokens"


async def test_a_reply_cut_short_is_never_passed_off_as_whole(dev):
    whole = said("hello")
    dev.reply = dev.stream(whole[: whole.index(b"data: [DONE]")])
    reply = await dev.ask()
    assert events(reply)[-1]["type"] == "error"
    assert dev.kept()[0]["outcome"] == "ended_early"


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (httpx.ConnectError("refused"), 502),
        (httpx.Response(404, json={"error": {"message": "model 'x' not found", "type": "not_found_error"}}), 502),
    ],
)
async def test_ollama_switched_off_or_without_the_model_is_an_error_not_a_hang(dev, reply, status):
    dev.reply = reply
    answer = await dev.ask()
    assert answer.status_code == status
    assert "not found" not in answer.text  # Ollama's words are not passed on


async def test_the_other_paths_work_with_a_dev_session(dev):
    headers = {"authorization": f"Bearer {await dev.token()}"}
    assert (await dev.http.get("/status", headers=headers)).status_code == 200
    assert (await dev.http.get("/healthz")).status_code == 204
    assert (await dev.http.get("/status")).status_code == 401
    wrong = {"authorization": f"Bearer {INSTALL}.{'x' * 43}"}
    assert (await dev.http.get("/status", headers=wrong)).status_code == 401


async def test_signing_in_again_replaces_the_session_of_the_same_install(dev):
    first, second = await dev.token(), await dev.token()
    assert first != second and first.split(".")[0] == second.split(".")[0] == INSTALL
    old = await dev.http.get("/status", headers={"authorization": f"Bearer {first}"})
    assert old.status_code == 401


@pytest.mark.parametrize(
    "body", [{}, {"app": "My App", "install": INSTALL}, {"app": "my-app", "install": "short"}]
)
async def test_a_sign_in_without_a_name_and_an_install_is_refused(dev, body):
    assert (await dev.http.post("/dev/session", json=body)).status_code == 400


async def test_only_this_machine_may_sign_in(dev):
    far = httpx.ASGITransport(dev.app, client=("203.0.113.9", 4000))
    async with httpx.AsyncClient(transport=far, base_url="http://gateway.test") as http:
        reply = await http.post("/dev/session", json={"app": "my-app", "install": INSTALL})
    assert reply.status_code == 404


@pytest.mark.parametrize("url", ["https://127.0.0.1:11434", "http://example.com:11434", "http://10.0.0.5:11434"])
def test_the_model_must_be_on_this_machine(tmp_path, url):
    with pytest.raises(ValueError):
        Dev(tmp_path, OLLAMA_URL=url)


async def test_the_hosted_service_has_no_such_sign_in():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(hosted.app), base_url="https://gateway.test"
    ) as http:
        reply = await http.post(dev_app.SESSION_PATH, json={"app": "my-app", "install": INSTALL})
    assert reply.status_code == 404


def test_nothing_of_dev_is_in_the_image_or_used_by_the_service():
    dockerfile = (HERE / "service" / "Dockerfile").read_text()
    assert "dev" not in [word for line in dockerfile.splitlines() if line.startswith("COPY") for word in line.split()]
    assert "image:\n\tdocker build --platform linux/amd64 --tag $(IMAGE):$(TAG) service\n" in (HERE / "Makefile").read_text()
    for file in (HERE / "service").glob("*.py"):
        text = file.read_text()
        assert "from dev" not in text and "import dev" not in text, file.name


@pytest.mark.parametrize("env", [{"DEV_MODEL": "big-model:120b-cloud"}, {"DEV_MODELS": '{"my-app-ask": "other:cloud"}'}])
def test_a_model_that_ollama_hosts_elsewhere_is_refused(tmp_path, env):
    with pytest.raises(ValueError):
        Dev(tmp_path, **env)


# What Tailscale puts on a request from one of the owner's devices.
PHONE = {"tailscale-user-login": "me@example.com", "x-forwarded-for": "100.64.0.7",
         "x-forwarded-host": "mac.example.ts.net:8444"}  # fmt: skip


async def sign_in_through(dev: Dev, headers: dict[str, str]) -> int:
    body = {"app": "my-app", "install": INSTALL}
    return (await dev.http.post("/dev/session", json=body, headers=headers)).status_code


async def test_the_owners_phone_may_sign_in_only_when_that_is_switched_on(tmp_path):
    assert await sign_in_through(Dev(tmp_path), PHONE) == 404
    assert await sign_in_through(Dev(tmp_path, DEV_PHONE_LOGIN="me@example.com"), PHONE) == 200


@pytest.mark.parametrize("headers", [
    {**PHONE, "tailscale-user-login": "other@example.com"},  # somebody a device was shared with
    {"x-forwarded-for": "100.64.0.7"},  # a tagged device has no login
    {**PHONE, "tailscale-funnel-request": "?1"},  # the public internet
    {"x-forwarded-for": "203.0.113.9", "tailscale-funnel-request": "?1"},
])  # fmt: skip
async def test_nobody_else_may_sign_in_through_tailscale(tmp_path, headers):
    dev = Dev(tmp_path, DEV_PHONE_LOGIN="me@example.com")
    assert await sign_in_through(dev, headers) == 404
    assert await sign_in_through(dev, {}) == 200  # this machine still may


async def test_a_web_page_that_points_its_own_name_here_gets_no_session(tmp_path):
    assert await sign_in_through(Dev(tmp_path), {"host": "page.example.com:8080"}) == 404
