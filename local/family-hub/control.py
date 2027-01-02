"""Install an isolated, Google-authenticated MCP origin and named tunnel on macOS."""

import argparse
import fcntl
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import sqlite3
from contextlib import closing
import time
import uuid
from pathlib import Path

ROOT = Path.home() / "Library/Application Support/Family Hub"
AGENTS = Path.home() / "Library/LaunchAgents"
DOMAIN = f"gui/{os.getuid()}"
APP = Path(
    os.environ.get("FAMILY_HUB_SOURCE", Path.home() / "Developer/family-hub")
).resolve()
WEB = "local.foundations.family-hub"
TUNNEL = WEB + ".tunnel"
PRICES = WEB + ".prices"
# The shared database (../database/household.py). Its own socket and its own agent, so nothing made for the old copy
# on the course's server can open it, and nothing made for this one can open the old copy.
SHARED_BRIDGE = WEB + ".shared"
SHARED_PORT = 56433
# Here while a move or an undo keeps the list closed.
CLOSED = Path.home() / "Library/Application Support/shared-database/family-hub/closed"
SOCKET = ROOT / "origin.sock"
CONFIG = ROOT / "connector.yml"
PATHS = r"^/(|sign-in|sign-out|shopping|shopping\.js|shopping\.css|mcp|authorize|register|token|revoke|oauth/consent|oauth/google/callback|\.well-known/oauth-(authorization-server|protected-resource(/mcp)?))$"


def run(*args, quiet=False):
    return subprocess.run(
        args,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if quiet else None,
        timeout=100,
    ).stdout.strip()


def private(path):
    if (
        path.is_symlink()
        or path.stat().st_uid != os.getuid()
        or path.stat().st_mode & 0o077
    ):
        raise SystemExit("Use owner-only settings outside Git.")
    return path


def save(path, content):
    """Whole or not at all. A new name each time, so one that was cut off never stops the next try."""
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def settings():
    private(ROOT)
    data = json.loads(private(ROOT / "household.json").read_text())
    host = data["host"]
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
        raise SystemExit("Check the private hostname.")
    private(ROOT / "google.json")
    credentials = json.loads(private(ROOT / "tunnel.json").read_text())
    return host, str(uuid.UUID(credentials["TunnelID"]))


def config(host, tunnel):
    return {
        "tunnel": tunnel,
        "credentials-file": str(ROOT / "tunnel.json"),
        "no-autoupdate": True,
        "metrics": "127.0.0.1:0",
        "loglevel": "warn",
        "ingress": [
            {
                "hostname": host,
                "path": PATHS,
                "service": "unix:" + str(SOCKET),
                "originRequest": {"httpHostHeader": host},
            },
            {"service": "http_status:404"},
        ],
    }


def job(name, arguments, environment=None, cwd=None):
    return {
        "Label": name,
        "ProgramArguments": list(map(str, arguments)),
        "EnvironmentVariables": environment or {},
        "WorkingDirectory": str(cwd or ROOT),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 15,
        "Umask": 0o077,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }


def registered(name):
    return (
        subprocess.run(
            ["launchctl", "print", f"{DOMAIN}/{name}"], capture_output=True, check=False
        ).returncode
        == 0
    )


def stop(name):
    if registered(name):
        run("launchctl", "bootout", f"{DOMAIN}/{name}")
        for _ in range(50):
            if not registered(name):
                return
            time.sleep(0.1)
        raise SystemExit("Existing agent is still stopping.")


def start(plist):
    name = plist["Label"]
    stop(name)
    AGENTS.mkdir(exist_ok=True)
    path = AGENTS / (name + ".plist")
    save(path, plistlib.dumps(plist))
    run("launchctl", "bootstrap", DOMAIN, path)


def price_job(release):
    # launchd uses Mac wall time. The job gates on the target time zone and
    # today's receipt before accessing any input or opening a database.
    return {
        "Label": PRICES,
        "ProgramArguments": [str(release / ".venv/bin/python"), "-EsB", "-m", "family_hub.mac_import"],
        "WorkingDirectory": str(release),
        "RunAtLoad": True,
        "StartCalendarInterval": {"Minute": 0},
        "ProcessType": "Background",
        "Umask": 0o077,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }


def prices(enable):
    path = AGENTS / (PRICES + ".plist")
    if not enable:
        stop(PRICES)
        path.unlink(missing_ok=True)
        return
    private(ROOT)
    web = plistlib.loads(private(AGENTS / (WEB + ".plist")).read_bytes())
    release = Path(web["WorkingDirectory"])
    if (release.parent != ROOT / "releases" or not re.fullmatch(r"[a-f0-9]{40}", release.name)
            or not (release / "family_hub/mac_import.py").is_file()
            or not registered(WEB) or (active_store().name == "postgres.json" and not registered(bridge_name()))
            or web["EnvironmentVariables"]["FAMILY_HUB_DATABASE"] != str(active_store())):
        raise SystemExit("Install the reviewed shopping release and check its database first.")
    inbox = ROOT / "public-flyers"
    inbox.mkdir(mode=0o700, exist_ok=True)
    private(inbox)
    start(price_job(release))
    if not registered(PRICES):
        raise SystemExit("The scheduled price check is not registered.")


def stage():
    if run(
        "git",
        "-C",
        APP,
        "status",
        "--porcelain",
        "--",
        "family_hub",
        "pyproject.toml",
        "uv.lock",
    ):
        raise SystemExit("Commit the reviewed app before staging.")
    revision = run("git", "-C", APP, "rev-parse", "HEAD")
    release = ROOT / "releases" / revision
    release.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Stage only the reviewed package and its lock. No credentials, local data or working files.
    for src in run(
        "git", "-C", APP, "ls-files", "--", "family_hub", "pyproject.toml", "uv.lock"
    ).splitlines():
        if src.endswith(".py") or src in (
            "uv.lock",
            "pyproject.toml",
            "family_hub/shopping.js",
            "family_hub/shopping.css",
            "family_hub/helpers.webp",
        ):
            target = release / src
            target.parent.mkdir(exist_ok=True)
            content = subprocess.check_output(
                ["git", "-C", APP, "show", revision + ":" + src]
            )
            if target.exists():
                if target.read_bytes() != content:
                    raise SystemExit(
                        "Staged code does not match the approved revision."
                    )
            else:
                save(target, content)
    run(
        "uv",
        "sync",
        "--directory",
        release,
        "--python",
        "3.12",
        "--offline",
        "--locked",
        "--no-dev",
    )
    return release


def probe(host, public=False):
    base = "https://" + host if public else "http://localhost"
    curl = ["curl", "--noproxy", "*", "-sS", "--max-time", "8"]
    if not public:
        curl += ["--unix-socket", str(SOCKET), "-H", "Host: " + host]
    response = run(
        *curl,
        "-i",
        "-H",
        "Content-Type: application/json",
        "-d",
        "{}",
        base + "/mcp",
        quiet=True,
    )
    if (
        " 401" not in response.splitlines()[0]
        or "www-authenticate: bearer" not in response.lower()
    ):
        raise ValueError("Missing MCP authentication challenge.")
    server = json.loads(
        run(*curl, "-f", base + "/.well-known/oauth-authorization-server", quiet=True)
    )
    resource = json.loads(
        run(*curl, "-f", base + "/.well-known/oauth-protected-resource/mcp", quiet=True)
    )
    origin = "https://" + host
    if (
        server["issuer"] != origin
        or server["registration_endpoint"] != origin + "/register"
        or resource["resource"] != origin + "/mcp"
        or resource["authorization_servers"] != [origin]
    ):
        raise ValueError("MCP identity metadata did not match the private settings.")

    landing = run(*curl, "-f", base + "/", quiet=True)
    if 'action="/sign-in"' not in landing or "Continue with Google" not in landing:
        raise ValueError("Missing household sign-in.")
    for path, expected in (
        ("/shopping", "401"),
        ("/data", "404"),
        ("/shopping.js", "200"),
        ("/shopping.css", "200"),
    ):
        status = run(
            *curl, "-o", os.devnull, "-w", "%{http_code}", base + path, quiet=True
        )
        if status != expected:
            raise ValueError("Unexpected access response for " + path)


def reachable(host, seconds=90):
    """The public address answers as it should, from this Mac out and back in."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return probe(host, public=True) is None
        except (subprocess.SubprocessError, ValueError, OSError, IndexError):
            if time.monotonic() > deadline:
                return False
            time.sleep(3)


def preflight(host):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        try:
            probe(host)
            print("Origin refuses anonymous requests. Discovery and issuer match.")
            return
        except (subprocess.SubprocessError, ValueError, OSError):
            time.sleep(2)
    raise SystemExit("Origin preflight failed. Leave the tunnel stopped.")


def postgres():
    folder = Path(__file__).resolve().parent
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    import postgres as pg

    return pg


def active_store():
    pointer = ROOT / "active-store.json"
    marker = ROOT / "tables-active"
    if pointer.exists() or pointer.is_symlink():
        name = json.loads(private(pointer).read_bytes())["store"]
        if name == "postgres.json" and json.loads(private(ROOT / name).read_bytes())["port"] != SHARED_PORT:
            raise SystemExit("These settings are for the old copy on the course's server. Its records are out of date.")
        if name not in ("tables.json", "postgres.json"):
            raise SystemExit("Unexpected private store selection.")
        return ROOT / name
    if marker.exists() or marker.is_symlink():
        raise SystemExit("Missing active store setting.")
    return ROOT / "postgres.json"


def shared():
    """Only the move to the shared database writes this choice. An installation that never left PostgreSQL has no such file."""
    return (ROOT / "active-store.json").exists() and active_store().name == "postgres.json"


def bridge_name():
    return SHARED_BRIDGE if shared() else postgres().BRIDGE


def shared_bridge():
    """A socket on this Mac only. Nothing listens on a network."""
    return job(SHARED_BRIDGE, ["/usr/bin/python3", "-IB", ROOT / "shared-bridge.py", "data", SHARED_PORT],
               {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"})


def install_shared_bridge():
    save(ROOT / "shared-bridge.py", Path(__file__).with_name("bridge.py").read_bytes())
    start(shared_bridge())


def table_operation(release, action, *args):
    return subprocess.run(
        [release / ".venv/bin/python", "-EsB", "-m", "family_hub.table_admin",
         action, private(ROOT / "tables.json"), *args],
        cwd=release, check=True, capture_output=True, text=True, timeout=150,
    ).stdout.strip()


def installed():
    web = plistlib.loads(private(AGENTS / (WEB + ".plist")).read_bytes())
    release = Path(web["WorkingDirectory"])
    if (release.parent != ROOT / "releases" or not re.fullmatch("[0-9a-f]{40}", release.name)
            or web["EnvironmentVariables"]["FAMILY_HUB_DATABASE"] != str(active_store())):
        raise SystemExit("Check the installed release and database selection.")
    return private(release)


def switch_tables(host, tunnel):
    """Requires separate approval to transfer data and restart the agents."""
    if shared():
        raise SystemExit("The list is in the shared database. Use make database-family-undo to go back to Azure.")
    pg = postgres()
    marker = ROOT / "tables-active"
    pointer = ROOT / "active-store.json"
    if (active_store() != private(pg.CONFIG) or not registered(pg.BRIDGE)
            or not registered(WEB) or not registered(TUNNEL)
            or json.loads(private(CONFIG).read_bytes()) != config(host, tunnel)):
        raise SystemExit("Start from the verified PostgreSQL installation.")
    previous = installed()
    release = stage()
    if not (release / "family_hub/table_admin.py").is_file():
        raise SystemExit("The pinned release must support Azure Tables.")
    check_database(release, pg.CONFIG)
    table_operation(release, "probe")
    names = [WEB, TUNNEL, pg.BRIDGE]
    prices_path = AGENTS / (PRICES + ".plist")
    if registered(PRICES) != prices_path.exists():
        raise SystemExit("Check the price agent registration.")
    if registered(PRICES):
        if "state = running" in run("launchctl", "print", f"{DOMAIN}/{PRICES}"):
            raise SystemExit("Wait for the price import to finish.")
        names.append(PRICES)
    original = {n: plistlib.loads(private(AGENTS / (n + ".plist")).read_bytes()) for n in names}
    if any(original[n]["Label"] != n for n in names):
        raise SystemExit("Unexpected agent.")
    folder = ROOT / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    rollback = private(folder) / time.strftime("before-tables-%Y%m%d-%H%M%S")
    rollback.mkdir(mode=0o700)
    for n in names:
        save(rollback / (n + ".plist"), plistlib.dumps(original[n]))
    snapshot = rollback / "household.json"
    try:
        if PRICES in names:
            stop(PRICES)
            prices_path.unlink()
        stop(TUNNEL)
        stop(WEB)
        with pg.admin() as execute:
            pg.acl(execute)
            pg.backup(execute)
        table_operation(release, "prepare", snapshot)
        # Block older, pinned operators from reaching the stale database.
        stop(pg.BRIDGE)
        (AGENTS / (pg.BRIDGE + ".plist")).unlink()
        save(marker, b"Require explicit selection")
        save(pointer, json.dumps({"store": "tables.json"}).encode())
        check_database(release, private(active_store()))
        start(web_job(release))
        preflight(host)
        table_operation(release, "compare", snapshot)
    except BaseException:
        # Never do this automatically once clients could have written to Azure.
        stop(WEB)
        pointer.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        if not registered(pg.BRIDGE):
            start(original[pg.BRIDGE])
        check_database(previous, pg.CONFIG)
        start(original[WEB])
        preflight(host)
        start(original[TUNNEL])
        if PRICES in names:
            start(original[PRICES])
        raise
    start(original[TUNNEL])
    if PRICES in names:
        prices(True)
    print("Tables active. Retain the PostgreSQL database and backups for recovery.")


def web_job(release):
    return job(WEB, [release / ".venv/bin/python", "-Es", "-m", "family_hub.remote"],
               {"FAMILY_HUB_DATABASE": str(active_store())}, release)


def check_database(release, config):
    if config.name == "tables.json":
        return table_operation(release, "check")
    subprocess.run(
        [
            release / ".venv/bin/python",
            "-Es",
            "-m",
            "family_hub.migrate",
            "check",
            config,
        ],
        cwd=release,
        check=True,
        capture_output=True,
        timeout=35,
    )


def install(host, tunnel, release=None):
    binary = shutil.which("cloudflared")
    if not binary:
        raise SystemExit("Install cloudflared first.")
    release = release or stage()
    save(CONFIG, json.dumps(config(host, tunnel), indent=2).encode())
    run(binary, "tunnel", "--config", CONFIG, "ingress", "validate")
    stop(TUNNEL)
    start(web_job(release))
    preflight(host)
    start(
        job(
            TUNNEL,
            [
                binary,
                "tunnel",
                "--config",
                CONFIG,
                "--no-autoupdate",
                "--metrics",
                "127.0.0.1:0",
                "run",
                tunnel,
            ],
        )
    )
    print("Installed separate login agents. DNS is unchanged.")


def backup(source, destination, name="household", tables=("items", "offers")):
    """SQLite online copy, with a restore test in a separate in-memory database."""
    private(source)
    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
    private(destination)
    path = destination / time.strftime(name + "-%Y%m%d-%H%M%S.sqlite3")
    with path.open("xb"):
        pass
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live,
        closing(sqlite3.connect(path)) as copy,
        closing(sqlite3.connect(":memory:")) as restored,
    ):
        live.backup(copy)
        copy.backup(restored)
        if restored.execute("pragma integrity_check").fetchone() != ("ok",):
            raise ValueError("Backup integrity failure.")
        for table in tables:
            restored.execute("SELECT 1 FROM " + table + " LIMIT 1")
    return path


def migrate(host, tunnel):
    pg = postgres()
    private(pg.PENDING)
    if pg.CONFIG.exists() or not registered(pg.BRIDGE):
        raise SystemExit("Check the database bridge and pending configuration.")
    release = stage()
    check_database(release, pg.PENDING)
    original = {
        name: plistlib.loads(private(AGENTS / (name + ".plist")).read_bytes())
        for name in (WEB, TUNNEL)
    }
    previous = private(CONFIG).read_bytes()
    rollback = ROOT / "backups" / time.strftime("rollback-%Y%m%d-%H%M%S")
    rollback.mkdir(mode=0o700, parents=True)
    save(rollback / CONFIG.name, previous)
    for name, plist in original.items():
        save(rollback / (name + ".plist"), plistlib.dumps(plist))
    try:
        stop(TUNNEL)
        stop(WEB)
        household = backup(APP / "data/household.sqlite3", rollback)
        sessions = backup(
            ROOT / "sessions.sqlite3", rollback, "sessions", ("clients", "grants")
        )
        for action in ("copy", "verify"):
            result = subprocess.run(
                [
                    release / ".venv/bin/python",
                    "-Es",
                    "-m",
                    "family_hub.migrate",
                    action,
                    pg.PENDING,
                    household,
                    sessions,
                ],
                capture_output=True,
                text=True,
                timeout=90,
                cwd=release,
            )
            if result.returncode:
                raise SystemExit(
                    "Snapshot comparison failed. Check destination before retrying."
                )
            print(result.stdout.strip())
        pg.activate()
        check_database(release, pg.CONFIG)
        install(host, tunnel, release)
    except (Exception, SystemExit, KeyboardInterrupt):
        stop(TUNNEL)
        stop(WEB)
        if pg.CONFIG.exists() and not pg.PENDING.exists():
            pg.CONFIG.rename(pg.PENDING)
        save(CONFIG, previous)
        start(original[WEB])
        # Restore the original protected MCP deployment, which can predate the web page.
        for _ in range(75):
            try:
                code = run(
                    "curl",
                    "--unix-socket",
                    SOCKET,
                    "-H",
                    "Host: " + host,
                    "--max-time",
                    "3",
                    "-s",
                    "-o",
                    os.devnull,
                    "-w",
                    "%{http_code}",
                    "-H",
                    "Content-Type: application/json",
                    "-d",
                    "{}",
                    "http://localhost/mcp",
                    quiet=True,
                )
                if code == "401":
                    start(original[TUNNEL])
                    break
            except subprocess.SubprocessError:
                pass
            time.sleep(2)
        raise


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command",
        choices=["tables-probe", "tables-switch", "prices", "prices-stop", "install", "route", "check", "stop", "backup", "migrate", "prepare"],
    )
    action = parser.parse_args().command
    pg = postgres()
    if CLOSED.exists() and action not in ("check", "stop"):
        raise SystemExit("A move keeps the list closed. Finish it first with make database-family-open or database-family-undo.")
    with (private(ROOT) / "operator.lock").open("a") as lock:
        # One change at a time, also while the shared database's own commands run.
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another Family Hub command is running.") from None
        act(action, pg)


def act(action, pg):
    if action == "tables-probe":
        private(ROOT)
        print(table_operation(APP, "probe"))
        return
    if action in ("prepare", "migrate") and (shared() or active_store() != pg.CONFIG):
        raise SystemExit("Refusing a legacy migration after the switch.")
    if action in ("prices", "prices-stop"):
        prices(action == "prices")
        return
    if action == "prepare":
        pg.setup()
        return
    if action == "stop":
        prices(False)
        stop(TUNNEL)
        stop(WEB)
        for name in (pg.BRIDGE, SHARED_BRIDGE):
            stop(name)
        for name in (TUNNEL, WEB, pg.BRIDGE, SHARED_BRIDGE):
            (AGENTS / (name + ".plist")).unlink(missing_ok=True)
        return
    if action == "backup":
        private(ROOT)
        if shared():
            raise SystemExit("The list is in the shared database, which makes a tested copy every night. For one now: make database-backup APPROVED=yes")
        if active_store().name == "tables.json":
            folder = ROOT / "backups"
            folder.mkdir(mode=0o700, exist_ok=True)
            table_operation(installed(), "backup", private(folder) / time.strftime("tables-%Y%m%d-%H%M%S.json"))
            print("Private Tables backup verified.")
            return
        if pg.CONFIG.exists():
            with pg.admin() as execute:
                pg.acl(execute)
                pg.backup(execute)
            return
        backup(APP / "data/household.sqlite3", ROOT / "backups")
        print("Local SQLite backup and restore test passed.")
        return
    host, tunnel = settings()
    if action == "migrate":
        migrate(host, tunnel)
        return
    if action == "tables-switch":
        switch_tables(host, tunnel)
        return
    database = private(active_store())
    if action == "install":
        release = stage()
        if database == pg.CONFIG and not registered(bridge_name()):
            (install_shared_bridge if shared() else pg.install_bridge)()
        check_database(release, database)
        install(host, tunnel, release)
        return
    if database == pg.CONFIG and not registered(bridge_name()):
        raise SystemExit("Database bridge unavailable.")
    check_database(installed(), database)
    if not registered(WEB) or not registered(TUNNEL):
        raise SystemExit("Both agents must be running.")
    if json.loads(private(CONFIG).read_text()) != config(host, tunnel):
        raise SystemExit("Connector settings have drifted.")
    preflight(host)
    if action == "route":
        cert = private(Path(os.environ["TUNNEL_ORIGIN_CERT"]))
        run(
            "cloudflared",
            "tunnel",
            "--origincert",
            cert,
            "route",
            "dns",
            tunnel,
            host,
            quiet=True,
        )
        print(
            "Created route without overwriting an existing record. Check after DNS propagation."
        )
    else:
        probe(host, public=True)
        print("Public authentication and discovery verified.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        if error.cmd[0] == "curl" and error.returncode == 6:
            sys.exit(
                "Local DNS has no answer yet. Wait for the cached result to expire and repeat the check."
            )
        sys.exit(
            f"Family Hub command failed with status {error.returncode}. Check the connector and sign-in configuration."
        )
    except (
        subprocess.SubprocessError,
        OSError,
        ValueError,
        KeyError,
        sqlite3.Error,
    ) as error:
        sys.exit(
            f"Family Hub {type(error).__name__}. Check private configuration and agent status."
        )
