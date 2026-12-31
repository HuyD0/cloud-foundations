#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==2.0.1"]
# ///
"""Copy the AI traces from Databricks to this Mac, and query the copy for nothing.

    make sync                      copy now
    make query                     which tables there are; fetches new rows first, at most hourly
    make query SQL="from calls"    any DuckDB SQL
    make query OFFLINE=1           use the copy as it is
    make sync-auto                 look once a day, and fetch only when there are new rows
    make sync-auto OFF=1           stop doing that

The copy reads the tables' files directly, so no SQL warehouse is started.
How it is set up: docs/TRACES.md.
"""

from __future__ import annotations

import configparser
import contextlib
import fcntl
import json
from itertools import batched
import os
import plistlib
import shutil
import subprocess
import sys
import time
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/ai-gateway"))
from service.allowance import Balance, LABS

PROFILE = "platform-dev"
CATALOG = "platform_dev"
SCHEMAS = ("ai_gateway_traces", "drill_traces")
DATABRICKS = "2ff814a6-3304-4ab8-85cb-cd0e6f879c1d"  # Azure's own ID for Databricks, the same for everyone

HOME = Path(os.environ.get("TRACES_HOME") or Path.home() / "Databricks traces")
COPY = HOME / "traces.duckdb"
CHECKED = HOME / "checked"  # its time says when Databricks was last asked
LABEL = "com.cloud-foundations.traces"
JOB = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"

# One row for each call to a model, from the gateway's own notes (services/ai-gateway/service/traces.py).
# A phone that heard no answer sends its report again, so of equal reports one counts.
CALLS = """
create or replace view calls as
select time, coalesce(attributes['gw.source']::varchar, 'gateway') as source,
  attributes['gw.app']::varchar as app, attributes['gw.feature']::varchar as feature,
  attributes['gw.provider']::varchar as provider,
  attributes['gw.model']::varchar as model, attributes['gw.outcome']::varchar as outcome,
  attributes['gw.input_kind']::varchar as input_kind,
  attributes['gw.image_count']::bigint as image_count,
  attributes['gw.output_format']::varchar as output_format,
  attributes['gw.first_event_ms']::bigint as first_event_ms,
  attributes['gw.first_text_ms']::bigint as first_text_ms,
  attributes['gw.first_chunk_us']::bigint / 1000 as first_chunk_ms,
  attributes['gw.provider_offset_us']::bigint / 1000 as preflight_ms,
  attributes['gw.provider_us']::bigint / 1000 as provider_ms,
  attributes['gw.prompt_cache']::varchar as prompt_cache,
  attributes['gw.cache_read_tokens']::bigint as cache_read_tokens,
  attributes['gw.cache_write_tokens']::bigint as cache_write_tokens,
  attributes['gw.input_tokens']::bigint as input_tokens,
  attributes['gw.output_tokens']::bigint as output_tokens,
  attributes['gw.cost_micros']::bigint / 1e6 as usd,
  attributes['gw.cost_basis']::varchar as cost_basis,
  attributes['gw.verdict']::varchar as verdict, attributes['gw.os_version']::varchar as os_version,
  attributes['gw.build']::varchar as build, attributes['gw.cap']::varchar as cap,
  attributes['gw.total_ms']::bigint as total_ms, attributes['gw.request_id']::varchar as request_id
from ({spans}) where name in ('gateway.call', 'device.call')
qualify name = 'gateway.call' or row_number() over (partition by request_id order by time) = 1
order by time
"""


LIST = "select schema_name as schema, table_name as table, estimated_size as rows from duckdb_tables() order by all"


Table = tuple[str, str]  # its schema and its name


class Stop(Exception):
    pass


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def full(name: Table) -> str:
    return ".".join(quoted(part) for part in name)


def text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def host() -> str:
    path = Path(os.environ.get("DATABRICKS_CONFIG_FILE") or Path.home() / ".databrickscfg")
    settings = configparser.ConfigParser(interpolation=None)
    settings.read(path)
    if not settings.has_option(PROFILE, "host"):
        raise Stop(f"No {PROFILE} profile with a host in {path}.")
    return settings.get(PROFILE, "host").rstrip("/")


def token() -> str:
    try:
        done = subprocess.run(
            ["az", "account", "get-access-token", "--resource", DATABRICKS, "--query", "accessToken", "-o", "tsv"],
            capture_output=True, text=True,
        )  # fmt: skip
    except OSError:
        raise Stop("The Azure command line (az) is not installed, or not on the PATH.") from None
    if done.returncode or not done.stdout.strip():
        raise Stop("Not signed in to Azure. Run: az login")
    return done.stdout.strip()


def ask(address: str, key: str, path: str, **values: str) -> dict:
    url = f"{address}/api/2.1/unity-catalog/{path}?{urllib.parse.urlencode(values)}"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        raise Stop(f"Databricks answered {error.code} for {path} {' '.join(values.values())}.") from None
    except OSError as error:
        raise Stop(f"Databricks could not be reached: {error}") from None


def tables(address: str, key: str) -> list[Table]:
    """The real tables. The views need a warehouse, and hold nothing the tables do not."""
    if not ask(address, key, "metastore_summary").get("external_access_enabled"):
        raise Stop("External data access is off for the metastore. See docs/TRACES.md, Setting it up.")
    found, page = [], ""
    for schema in SCHEMAS:
        while True:
            answer = ask(address, key, "tables", catalog_name=CATALOG, schema_name=schema, page_token=page)
            found += [(schema, t["name"]) for t in answer.get("tables", []) if t["table_type"] == "MANAGED"]
            page = answer.get("next_page_token") or ""
            if not page:
                break
    if not found:
        raise Stop("Databricks listed no trace tables.")
    return found


def connect(address: str, key: str) -> duckdb.DuckDBPyConnection:
    db = duckdb.connect()
    db.execute("install unity_catalog; load unity_catalog; install azure; load azure")
    db.execute(f"create secret (type unity_catalog, token {text(key)}, endpoint {text(address)})")
    db.execute(f"attach '{CATALOG}' as source (type unity_catalog, read_only)")
    return db


@contextlib.contextmanager
def alone() -> Iterator[None]:
    """One sync at a time. A second one, such as the daily run, waits for the first."""
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(HOME / "sync.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def at_once(work: Callable, found: list[Table]) -> list:
    # Nearly all the time goes on waiting for Databricks.
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(work, found))


def rows(db: duckdb.DuckDBPyConnection, where: str, found: list[Table]) -> dict[Table, int]:
    def one(name: Table) -> int:
        with db.cursor() as own:
            try:
                return own.execute(f"select count(*) from {where}.{full(name)}").fetchone()[0]
            except duckdb.Error as error:
                raise Stop(f"{'.'.join(name)} could not be read: {str(error).splitlines()[0]}") from None

    return dict(zip(found, at_once(one, found), strict=True))


def copy(db: duckdb.DuckDBPyConnection, found: list[Table], only: list[Table] | None = None) -> int:
    """All or nothing: the old copy stays until a whole new one is ready.

    With `only`, the other tables are taken from the old copy.
    """
    new = HOME / "traces.new.duckdb"
    new.unlink(missing_ok=True)
    if only is not None:
        shutil.copyfile(COPY, new)
    db.execute(f"attach {text(str(new))} as copy (storage_version 'latest')")
    for schema in sorted({schema for schema, _ in found}):
        db.execute(f"create schema if not exists copy.{quoted(schema)}")

    def one(name: Table) -> None:
        with db.cursor() as own:
            try:
                own.execute(f"create or replace table copy.{full(name)} as from source.{full(name)}")
            except duckdb.Error as error:
                raise Stop(f"{'.'.join(name)} could not be read: {str(error).splitlines()[0]}") from None

    try:
        at_once(one, found if only is None else only)
        total = sum(rows(db, "copy", found).values())
        spans = [f"from {full(name)}" for name in found if name[0] == SCHEMAS[0] and name[1].endswith("_otel_spans")]
        if spans:
            db.execute("use copy")
            db.execute(CALLS.format(spans=" union all by name ".join(spans)))
            db.execute("use memory")
    finally:
        db.execute("use memory")
        db.execute("detach copy")
    new.chmod(0o600)
    if only is None:
        keep(total)
    new.replace(COPY)
    return total


def held(path: Path) -> dict[Table, int]:
    with duckdb.connect(str(path), read_only=True) as db:
        names = db.execute("select schema_name, table_name from duckdb_tables()").fetchall()
        return {(s, t): db.execute(f"select count(*) from {full((s, t))}").fetchone()[0] for s, t in names}


def keep(total: int) -> None:
    """Fewer rows than last time means Databricks lost some, as after a rebuild. Keep the last copy too."""
    if COPY.exists() and sum(held(COPY).values()) > total:
        old = HOME / f"traces.before-{datetime.now():%Y-%m-%d-%H%M%S}.duckdb"
        COPY.rename(old)
        print(f"Databricks has fewer rows than the last copy, which is kept as {old.name}.", file=sys.stderr)


def refresh(db: duckdb.DuckDBPyConnection, found: list[Table]) -> str:
    """Copy only the tables that have new rows. Counting them is free too."""
    here, there = held(COPY), rows(db, "source", found)
    if set(here) != set(there) or any(there[name] < here[name] for name in here):
        return f"Databricks was changed or rebuilt: copied everything, {copy(db, found)} rows."
    changed = [name for name in found if there[name] > here[name]]
    if not changed:
        return "Nothing new in Databricks."
    copy(db, found, changed)
    return f"Fetched {sum(there[n] - here[n] for n in changed)} new rows from {len(changed)} tables."


def sync(everything: bool = True) -> str:
    with alone():
        address, key = host(), token()
        found = tables(address, key)
        with connect(address, key) as db:
            if everything or not COPY.exists():
                said = f"Copied {len(found)} tables, {copy(db, found)} rows."
            else:
                said = refresh(db, found)
        CHECKED.touch()
    return said


def freshen() -> None:
    """Before a query, at most once an hour. If it cannot, the copy is still there to use."""
    if os.environ.get("OFFLINE") or (CHECKED.exists() and time.time() - CHECKED.stat().st_mtime < 3600):
        return
    print("Looking for new traces (OFFLINE=1 skips this)...", file=sys.stderr)
    try:
        print(sync(everything=False), file=sys.stderr)
    except (Stop, duckdb.Error, OSError) as error:
        if not COPY.exists():
            raise
        print(f"Could not check, so this is the last copy. {str(error).splitlines()[0]}", file=sys.stderr)


def gateway_rows():
    """Only the installed, private release may read the local MLflow store."""
    root = Path.home() / "Library/Application Support/Gateway"
    if not (root / "apps.json").exists():
        return None
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise Stop("Check the private gateway folder.")
    try:
        rev = (root / "current").read_text()
        if len(rev) != 40 or any(c not in "0123456789abcdef" for c in rev):
            raise Stop("Check the private gateway release.")
        folder = root / "releases" / rev
        with tempfile.TemporaryFile() as rows:
            subprocess.run([folder / "venv/bin/python", "-IB", folder / "runtime.py", "export"],
                           env={"PATH": os.defpath}, timeout=120, check=True, stdout=rows,
                           stderr=subprocess.DEVNULL)
            rows.seek(0)
            for line in rows:
                row = json.loads(line)
                yield row["ns"], row["name"], json.dumps(row["attributes"])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise Stop("Local traces unavailable. No partial total shown. Check the gateway database.") from None


def combined(db):
    """Leave the archive read-only. Derive calls afresh so an older copy works too."""
    names = [r[0] for r in db.execute(
        "select table_name from duckdb_tables() where schema_name=? and ends_with(table_name, '_otel_spans')",
        [SCHEMAS[0]],
    ).fetchall()]
    batches = batched(gateway_rows(), 500)
    batch = next(batches, ())
    db.execute("create temp table local_spans (time timestamp, name varchar, attributes variant)")
    while batch:
        db.executemany("insert into local_spans values (make_timestamp_ns(?), ?, ?::json::variant)", batch)
        batch = next(batches, ())
    sources = ["select time, name, attributes, 'local' as origin from local_spans"]
    for table in names:
        sources.append("select time, name, attributes, 'azure' as origin from " + full((SCHEMAS[0], table)))
    statement = CALLS.replace("create or replace view calls", "create temp view calls").replace(
        "select time,", "select origin, attributes['gw.route']::varchar as route, time,"
    )
    db.execute(statement.format(spans=" union all ".join(sources)))


def monthly_totals(db, now):
    """Only fixed monthly aggregates. Never return a raw provider label from an old trace."""
    totals = db.execute("""
        select provider, sum(coalesce(usd, 0)), count(*) filter (where cost_basis='reserved'),
               sum(case when route='credit_estimate' then coalesce(usd, 0) else 0 end)
        from calls where source='gateway' and strftime(time, '%Y-%m') = ? group by provider
    """, [now.strftime("%Y-%m")]).fetchall()
    spent = {lab: (0, 0, 0) for lab in (*LABS, "unassigned")}
    for lab, usd, reserved, credit in totals:
        key = lab if lab in LABS else "unassigned"
        a, b, c = spent[key]
        spent[key] = (a + round(usd * 1_000_000), b + reserved, c + round(credit * 1_000_000))
    return spent


def credit_report(db, balances, now):
    """Trace-based estimate. The real decision uses the atomic provider counter."""
    spent = monthly_totals(db, now)
    print("Estimated USD from recorded calls. Missing traces and outside use can lower the balance.")
    unassigned, pending, _ = spent["unassigned"]
    uncertain = unassigned > 0 or pending
    print(f"{now:%Y-%m} UTC  total tracked {sum(row[0] for row in spent.values()) / 1e6:.6f}")
    if uncertain:
        print(f"Unassigned provider {unassigned / 1e6:.6f}. Reconcile before relying on estimates.")
    for lab in LABS:
        used, reserved, credit = spent[lab]
        item = balances.get(lab)
        status = "no confirmed credit"
        if item:
            balance = Balance.parse(item)
            dates = [g.expires for g in balance.grants if g.approved and g.remaining and now < g.expires]
            if not balance.fresh(now) or not balance.enabled or not dates:
                status = "expired, stale or unavailable"
            elif uncertain or reserved or balance.included > used:
                status = "remaining unknown while costs are uncertain"
            else:
                left = balance.available(now, used)
                until = min(*dates, balance.refresh)
                status = f"estimated credit allowance left {left / 1e6:.6f}, recheck by {until.isoformat()}"
        print(f"{lab}  tracked {used / 1e6:.6f}  credit route {credit / 1e6:.6f}  other {(used-credit) / 1e6:.6f}  {status}")


def query(sql: str, *, credits=False) -> None:
    freshen()
    if not COPY.exists() and not (Path.home() / "Library/Application Support/Gateway/apps.json").exists():
        raise Stop("There is no copy yet. Run: make sync")
    if CHECKED.exists():
        minutes = int(time.time() - CHECKED.stat().st_mtime) // 60
        age = f"{minutes} minutes" if minutes < 120 else f"{minutes // 60} hours"
        print(f"Up to date as of {age} ago.", file=sys.stderr)
    connection = duckdb.connect(str(COPY), read_only=True) if COPY.exists() else duckdb.connect()
    with connection as db:
        try:
            combined(db)
            if credits:
                path = Path.home() / "Library/Application Support/Gateway/credits.json"
                try:
                    balances = json.loads(path.read_text())["balances"] if path.exists() else {}
                    credit_report(db, balances, datetime.now(UTC))
                except (OSError, TypeError, ValueError, AttributeError, KeyError):
                    raise Stop("Invalid credit snapshot.") from None
                return
            answer = db.sql(sql or LIST)
        except duckdb.Error as error:
            raise Stop(str(error)) from None
        if answer is not None:
            answer.show(max_width=int(os.environ.get("COLUMNS") or 200), max_rows=200)


def auto(off: bool) -> None:
    where = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{where}/{LABEL}"], capture_output=True)
    if off:
        JOB.unlink(missing_ok=True)
        print("The daily look is off. The files stay.")
        return
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    log = str(HOME / "sync.log")
    JOB.parent.mkdir(parents=True, exist_ok=True)
    JOB.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(Path(__file__).resolve()), "sync", "new"],
        # A Mac that is asleep at this time does it when it wakes.
        "StartCalendarInterval": {"Hour": 10, "Minute": 0},
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }))  # fmt: skip
    done = subprocess.run(["launchctl", "bootstrap", where, str(JOB)], capture_output=True, text=True)
    if done.returncode:
        raise Stop(f"macOS refused the daily look: {done.stderr.strip()}")
    print(f"Looks every day at 10:00, or when the Mac next wakes, and fetches only what is new. What it did: {log}")


def main(words: list[str]) -> None:
    if words in (["sync"], ["sync", "new"]):
        print(f"{datetime.now():%Y-%m-%d %H:%M}  {sync(everything=words == ['sync'])}")
    elif words == ["query"]:
        # From the environment, so that quotes in the SQL survive.
        query(os.environ.get("SQL", "").strip())
    elif words == ["credits"]:
        os.environ["OFFLINE"] = "1"
        query("", credits=True)
    elif words in (["auto"], ["auto", "off"]):
        auto(words[1:] == ["off"])
    else:
        raise Stop("Use make sync, make query or make sync-auto.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Stop as stop:
        print(f"Error: {stop}", file=sys.stderr)
        if sys.argv[1:] == ["sync", "new"]:
            # Nobody is watching the daily run. The words are fixed: an error may hold quotes.
            say = 'display notification "Run make sync to see why." with title "The trace copy failed"'
            subprocess.run(["osascript", "-e", say], capture_output=True)
        sys.exit(1)
