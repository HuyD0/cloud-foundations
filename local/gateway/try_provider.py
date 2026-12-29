"""One operator-approved text check through the installed gateway's public address."""

import json
import os
import subprocess
import sys

import httpx

import origin
from service import gemini, messages, prices, responses


def preview(alias, model, limit):
    body = {
        "model": alias,
        "stream": True,
        "max_tokens": min(64, limit),
        "messages": [{"role": "user", "content": "Reply with the word Ready."}],
    }
    if limit < 16:
        raise ValueError("Output limit too low for this check")
    checked = messages.check(json.dumps(body).encode(), limit)
    adapter = gemini if model.startswith("google/") else responses
    _, tokens = adapter.ready(checked, model)
    return body, prices.worst_case(model, tokens, checked.max_tokens)


def sign_in(tester, home):
    # Same delegated scope as ai-gateway-foundation's tester_token_scope output.
    result = subprocess.run(
        ["az", "account", "get-access-token", "--tenant", tester.tenant_id,
         "--scope", f"api://{tester.audience}/.default",
         "--query", "accessToken", "--output", "tsv", "--only-show-errors"],
        env={"HOME": str(home), "PATH": os.environ["PATH"]},
        capture_output=True, check=True, timeout=30,
    )
    return result.stdout.decode("ascii").strip()


def confirm(settings, host, home):
    host = origin.hostname(host)
    if not sys.stdin.isatty():
        raise ValueError("Interactive confirmation required")
    choices = settings.tester.test_models
    for name, model in sorted(choices.items()):
        _, maximum = preview(name, model, settings.max_output_tokens)
        print(f"{name}  {model}  gateway reservation US${maximum / 1_000_000:.6f}")
    selected = input("Type one approved test name to send one paid call, or press Return to cancel. ")
    if selected not in choices:
        print("Cancelled. No request sent.")
        return

    send(settings, host, home, selected)
    print("Text received and stream complete. Verify the provider and cost in the local trace.")


def send(settings, host, home, selected, *, socket=None):
    """Single attempt. During delivery only the private socket reaches the candidate."""
    host = origin.hostname(host)
    model = settings.tester.test_models[selected]
    body, _ = preview(selected, model, settings.max_output_tokens)
    headers = {
        "Authorization": "Bearer " + sign_in(settings.tester, home),
        "X-Gateway-Test-Model": model,
        "X-Gateway-Feature": "test",
    }
    options = {}
    scheme = "https"
    if socket is not None:
        options["transport"] = httpx.HTTPTransport(uds=str(socket), retries=0)
        scheme = "http"
        # Only this local client connects directly. Public callers still go through Cloudflare.
        headers["CF-Connecting-IP"] = "127.0.0.1"
    url = f"{scheme}://{host}/ai-gateway/anthropic/v1/messages"
    print("Sending once. If interrupted, check the trace before considering another call.")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=90, **options) as client:
        with client.stream("POST", url, headers=headers, json=body) as response:
            if response.status_code != 200 or not response.headers.get("content-type", "").startswith("text/event-stream"):
                raise ValueError("Stream unavailable")
            result = messages.Reply()
            for line in response.iter_lines():
                if line.startswith("data:"):
                    event = json.loads(line[5:])
                    if event.get("type") == "error":
                        raise ValueError("Interrupted stream")
                    result.note(event)
    if not (result.finished and result.counted and result.first_text and result.stop_reason == "end_turn"):
        raise ValueError("Incomplete response")
    return response.headers.get("X-Request-Id")
