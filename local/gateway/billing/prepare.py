"""Operator-only local commands. No actions here are exposed to an MCP client."""

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import accounts
import server
from authority import private, save


def prepare(action, data):
    if not isinstance(data, dict) or not data:
        raise ValueError
    root = server.ROOT
    if action == "pin":
        # Confirm the chosen accounts before storing the pins. No billing identity creation.
        if set(data) - {"azure", "google"}:
            raise ValueError
        required = {
            "azure": {"subscription", "tenant", "profile"},
            "google": {"project", "account"},
        }
        for k, v in data.items():
            if not isinstance(v, dict) or set(v) != required[k]:
                raise ValueError
        if (root / "accounts.json").exists():
            raise ValueError
        checks = accounts.check(data)
        if not all(checks[k]["status"] == "read" for k in data):
            raise ValueError
        target = "accounts.json"
    elif action == "observe":
        # Only change the named providers. A missing observation must never erase another one.
        changed = server.validate(data)
        previous = server.observations()
        if any(
            lab in previous and entry.checked <= previous[lab].checked
            for lab, entry in changed.items()
        ):
            raise ValueError
        data = server.read("observations.json") | data
        target = "observations.json"
    else:
        raise ValueError
    root.mkdir(mode=0o700, exist_ok=True)
    private(root, True)
    save(root / target, json.dumps(data).encode(), replace=action == "observe")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if sys.stdin.isatty():
            raise ValueError
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError
        prepare(sys.argv[1], json.loads(raw))
        print("Saved private billing input. No gateway settings changed.")
    except Exception:
        sys.exit(
            "No billing input saved. Check the private data, sign-in and existing files."
        )
