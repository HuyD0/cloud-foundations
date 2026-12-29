"""On-demand stdio billing tools. No listening socket, generic query or write tool."""

import json
import os
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path[:0] = [str(HERE), str(REPO / "tools"), str(REPO / "services/ai-gateway")]

import accounts
import traces
from service.allowance import Balance, LABS
from service.prices import PRICES

ROOT = Path.home() / "Library/Application Support/Gateway Billing"
SERVER = FastMCP("Gateway billing", log_level="ERROR")
LOCAL = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
CLOUD = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
)


def read(name):
    """The client cannot choose the directory, file or provider scope."""
    if not ROOT.exists():
        return {}
    info = ROOT.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError
    path = ROOT / name
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 65536
        ):
            raise ValueError
        result = json.loads(stream.read(65537))
    if not isinstance(result, dict):
        raise ValueError
    return result


def observations():
    return validate(read("observations.json"))


def validate(data):
    if not isinstance(data, dict) or set(data) - set(LABS):
        raise ValueError
    result = {}
    for lab, item in data.items():
        balance = Balance.parse(item)
        for model in balance.enabled:
            provider = model.split("/", 1)[0] if "/" in model else "anthropic"
            if model not in PRICES or provider != lab:
                raise ValueError
        result[lab] = balance
    return result


def dollars(micros):
    return f"{micros // 1000000}.{micros % 1000000:06d}"


def grants(now):
    records = observations()
    result = {}
    for lab in LABS:
        if lab not in records:
            result[lab] = {"status": "unknown", "balance_usd": None}
            continue
        balance = records[lab]
        rows = []
        active = 0
        for grant in balance.grants:
            expired = grant.expires <= now
            if not expired:
                active += grant.remaining
            rows.append(
                {
                    "expires_utc": grant.expires.isoformat(),
                    "kind": grant.kind,
                    "observed_usd": dollars(grant.remaining),
                    "expired": expired,
                    "within_30_days": not expired
                    and grant.expires <= now + timedelta(days=30),
                    "approved": grant.approved,
                }
            )
        result[lab] = {
            "status": "observed" if balance.fresh(now) else "recheck",
            "checked_utc": balance.checked.isoformat(),
            "refresh_by_utc": balance.refresh.isoformat(),
            "balance_usd": dollars(active) if balance.fresh(now) else None,
            "grants": rows,
        }
    return {
        "source": "private dashboard snapshots, before subsequent spending",
        "providers": result,
    }


def totals(now):
    """Use only the same local archive and private export as make query OFFLINE=1."""
    archive = traces.COPY.exists()
    if (
        not archive
        and not (Path.home() / "Library/Application Support/Gateway/apps.json").exists()
    ):
        raise ValueError
    with (
        traces.duckdb.connect(str(traces.COPY), read_only=True)
        if archive
        else traces.duckdb.connect()
    ) as db:
        traces.combined(db)
        spent = traces.monthly_totals(db, now)
    checked = None
    if archive and traces.CHECKED.exists():
        checked = datetime.fromtimestamp(traces.CHECKED.stat().st_mtime, UTC)
    return spent, checked


def spending(now):
    spent, checked = totals(now)
    return {
        "month_utc": now.strftime("%Y-%m"),
        "archive_checked_utc": checked.isoformat() if checked else None,
        "source": "Recorded gateway costs only. Other usage and missing traces are excluded.",
        "total_usd": dollars(sum(row[0] for row in spent.values())),
        "providers": {
            lab: {
                "tracked_usd": dollars(used),
                "uncertain_calls": held,
                "credit_route_usd": dollars(credit),
                "other_usd": dollars(used - credit),
            }
            for lab, (used, held, credit) in spent.items()
        },
    }


def priority(now):
    balances = observations()
    spent, checked = totals(now)
    if spent["unassigned"][:2] != (0, 0):
        return {"status": "reconcile unassigned charges first", "choices": []}
    if (
        checked is None
        or checked.month != now.month
        or not timedelta(0) <= now - checked < timedelta(days=1)
    ):
        return {"status": "refresh the local archive", "choices": []}
    choices = []
    skipped = []
    for lab, entry in balances.items():
        used, held, _ = spent[lab]
        if held or not entry.available(now, used):
            skipped.append(lab)
            continue
        for end in sorted(
            {g.expires for g in entry.grants if g.approved and g.expires > now}
        ):
            left = entry.available(now, used, end)
            if left:
                choices.append(
                    {
                        "provider": lab,
                        "models": list(entry.enabled),
                        "expires_utc": end.isoformat(),
                        "estimated_usd_in_next_grant": dollars(left),
                    }
                )
                break
    return {
        "status": "estimates only; recheck feature eligibility, actual limits and availability",
        "choices": sorted(
            choices, key=lambda c: datetime.fromisoformat(c["expires_utc"])
        ),
        "unavailable_or_uncertain": skipped,
    }


def safe(reader):
    try:
        return reader(datetime.now(UTC))
    except Exception:
        # No paths, CLI errors, SQL or variable data leave this process on error.
        return {"status": "unavailable; check local inputs, permissions and archive"}


@SERVER.tool(annotations=LOCAL, structured_output=True)
def credit_grants() -> dict[str, Any]:
    """List last observed USD grants and upcoming expirations. No live API calls."""
    return safe(grants)


@SERVER.tool(annotations=LOCAL, structured_output=True)
def gateway_spending() -> dict[str, Any]:
    """Summarize this UTC month's local gateway costs without reading provider dashboards."""
    return safe(spending)


@SERVER.tool(annotations=LOCAL, structured_output=True)
def credit_priority() -> dict[str, Any]:
    """Rank approved, fresh model allowances by expiry. Never change routing or call a model."""
    return safe(priority)


@SERVER.tool(annotations=CLOUD, structured_output=True)
def check_billing_accounts() -> dict[str, Any]:
    """Read only the pinned Azure credit balance and Google billing link via signed-in CLIs."""
    return safe(lambda now: accounts.check(read("accounts.json")))


if __name__ == "__main__":
    os.umask(0o077)
    SERVER.run(transport="stdio")
