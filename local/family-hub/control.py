"""Install an isolated, Google-authenticated MCP origin and named tunnel on macOS."""

import argparse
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
    tmp = path.with_suffix(".tmp")
    with tmp.open("xb") as f:
        f.write(content)
    tmp.replace(path)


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


def check_database(release, config):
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
    start(
        job(
            WEB,
            [release / ".venv/bin/python", "-Es", "-m", "family_hub.remote"],
            {"FAMILY_HUB_DATABASE": str(ROOT / "postgres.json")},
            release,
        )
    )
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
        choices=["install", "route", "check", "stop", "backup", "migrate", "prepare"],
    )
    action = parser.parse_args().command
    pg = postgres()
    if action == "prepare":
        pg.setup()
        return
    if action == "stop":
        stop(TUNNEL)
        stop(WEB)
        stop(pg.BRIDGE)
        for name in (TUNNEL, WEB, pg.BRIDGE):
            (AGENTS / (name + ".plist")).unlink(missing_ok=True)
        return
    if action == "backup":
        private(ROOT)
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
    if action == "install":
        private(pg.CONFIG)
        release = stage()
        if not registered(pg.BRIDGE):
            pg.install_bridge()
        check_database(release, pg.CONFIG)
        install(host, tunnel, release)
        return
    if not registered(pg.BRIDGE):
        raise SystemExit("Database bridge unavailable.")
    release = Path(
        plistlib.loads(private(AGENTS / (WEB + ".plist")).read_bytes())[
            "WorkingDirectory"
        ]
    )
    check_database(release, private(pg.CONFIG))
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
