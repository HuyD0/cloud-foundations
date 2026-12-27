"""Reports from the phone about answers its own model gave.

Those answers never pass through here, so the app says afterwards how they went.
Only fixed words and numbers are read. Anything else in a report is ignored, so
text has no way in, and a report that makes no sense is left out.
"""

from __future__ import annotations

import re
from typing import Any

MOST = 20  # in one request
BODY_BYTES = 16 * 1024
OLDEST_SECONDS = 31 * 86_400
AHEAD_SECONDS = 300  # a phone's clock may be a little fast

FEATURES = frozenset(
    {
        "planner", "ask", "capture", "reminder", "explain", "sprint", "test",
        "brief", "receipt", "photo", "measure", "note",
    }
)  # fmt: skip
OUTCOMES = frozenset({"ok", "failed", "timeout", "cancelled", "fallback"})
VERDICTS = frozenset({"kept", "edited", "rejected"})
# For these, how long an answer took or was could hint at what was written.
PRIVATE = frozenset({"capture", "note"})

_ID = re.compile(r"[0-9a-f]{32}")
_OS = re.compile(r"[0-9]{1,2}(\.[0-9]{1,2}){1,2}")


def read(found: Any, now: float) -> tuple[dict[str, Any], int, int] | None:
    """One report as a record, with its start and end in nanoseconds."""
    if not isinstance(found, dict):
        return None
    name, at = found.get("id"), _number(found.get("at"), 10**11)
    feature, outcome = _word(found, "feature", FEATURES), _word(found, "outcome", OUTCOMES)
    if not isinstance(name, str) or not _ID.fullmatch(name) or not feature or not outcome:
        return None
    if at is None or not now - OLDEST_SECONDS <= at <= now + AHEAD_SECONDS:
        return None
    record: dict[str, Any] = {
        "request_id": f"od_{name}",
        "source": "on_device",
        "feature": feature,
        "provider": "apple",
        "model": "apple/on-device",
        "outcome": outcome,
        "cost_micros": 0,
        "cost_basis": "real",
    }
    if verdict := _word(found, "verdict", VERDICTS):
        record["verdict"] = verdict
    system = found.get("os")
    if isinstance(system, str) and _OS.fullmatch(system):
        record["os_version"] = system
    if feature not in PRIVATE:
        for field, most in (("total_ms", 600_000), ("input_tokens", 10**6), ("output_tokens", 10**6)):
            if (value := _number(found.get(field), most)) is not None:
                record[field] = value
    start = at * 10**9
    return record, start, start + max(1, record.get("total_ms", 0)) * 10**6


def _word(found: dict[str, Any], name: str, allowed: frozenset[str]) -> str | None:
    value = found.get(name)
    return value if isinstance(value, str) and value in allowed else None


def _number(value: Any, most: int) -> int | None:
    whole = isinstance(value, int) and not isinstance(value, bool)
    return value if whole and 0 <= value <= most else None
