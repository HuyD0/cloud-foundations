"""Reports about answers the phone's own model gave. No model is called, and no text gets in."""

from __future__ import annotations

import json
import logging
import time

import pytest
from test_gateway import MARKER, PLAY, apple, make, problem, w  # noqa: F401 - fixtures

from service import usage

pytestmark = pytest.mark.anyio


def event(number: int = 1, **change) -> dict:
    made = {
        "id": f"{number:032x}", "feature": "reminder", "outcome": "ok", "verdict": "kept",
        "at": int(time.time()) - 60, "total_ms": 640, "input_tokens": 210, "output_tokens": 35,
        "os": "27.3.1",
    }  # fmt: skip
    return {**made, **change}


async def send(w, token: str, *events, **headers):  # noqa: F811
    reply = await w.http.post("/usage", json={"events": list(events)}, headers={
        "Authorization": f"Bearer {token}", "X-Gateway-Build": "20261226.279", **headers,
    })  # fmt: skip
    await w.quiet()
    return reply


async def test_a_report_is_recorded_and_costs_nothing(w):  # noqa: F811
    phone, token = await w.signed_in()
    sent = event()
    assert (await send(w, token, sent)).status_code == 204
    [(experiment, record)] = w.traces.written
    assert experiment == "4242"
    assert len(record.pop("install")) == 12
    assert record == {
        "request_id": f"od_{1:032x}", "source": "on_device", "app": "play", "feature": "reminder",
        "provider": "apple", "model": "apple/on-device", "outcome": "ok", "verdict": "kept",
        "total_ms": 640, "input_tokens": 210, "output_tokens": 35, "cost_micros": 0,
        "cost_basis": "real", "build": "20261226.279", "os_version": "27.3.1",
    }  # fmt: skip
    assert w.spent() == 0 and not w.fakes.requests_to("anthropic_call")


async def test_device_reports_use_the_signed_channel_only(make):  # noqa: F811
    alpha = PLAY + ".dev"
    world = make(settings={"GATEWAY_ALPHA_APPS": json.dumps({"play": alpha})})
    for identity, channel in [(alpha, "alpha"), (PLAY, None)]:
        _, token = await world.signed_in(identity)
        assert (await send(world, token, event(app_channel="alpha"))).status_code == 204
        experiment, record = world.traces.written[-1]
        assert experiment == "4242" and record["app"] == "play"
        assert record.get("app_channel") == channel
    assert world.spent() == 0 and not world.fakes.requests_to("anthropic_call")


async def test_text_has_no_way_in(w, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    _, token = await w.signed_in()
    await send(
        w, token,
        event(1, prompt=MARKER, verdict=MARKER, os=MARKER, total_ms=MARKER, input_tokens=True),
        event(2, feature=MARKER), event(3, outcome=MARKER), event(id=MARKER), MARKER, None, [],
    )  # fmt: skip
    [(_, record)] = w.traces.written
    assert not {"verdict", "os_version", "total_ms", "input_tokens"} & set(record)
    kept = json.dumps(w.traces.written) + "".join(r.getMessage() for r in caplog.records)
    assert MARKER not in kept
    assert '"taken":1,"ignored":6' in kept


@pytest.mark.parametrize("feature", ["capture", "note"])
def test_no_number_that_hints_at_what_was_written(feature):
    record, start, end = usage.read(event(feature=feature), time.time())
    assert not {"total_ms", "input_tokens", "output_tokens"} & set(record)
    assert end - start == 10**6


@pytest.mark.parametrize("off", [-32 * 86_400, 3600])
def test_a_time_that_cannot_be_right_is_left_out(off):
    assert usage.read(event(at=int(time.time()) + off), time.time()) is None


async def test_too_many_too_often_or_not_signed_in(w):  # noqa: F811
    _, token = await w.signed_in()
    problem(await send(w, "nothing"), 401, "authentication_error")
    events = [event(n) for n in range(usage.MOST + 1)]
    problem(await send(w, token, *events), 400, "invalid_request_error")
    problem(await send(w, token, event()), 429, "rate_limit_error")
    assert not w.traces.written


async def test_a_failure_to_record_does_not_reach_the_phone(w):  # noqa: F811
    _, token = await w.signed_in()
    w.traces.fail = True
    assert (await send(w, token, event())).status_code == 204
