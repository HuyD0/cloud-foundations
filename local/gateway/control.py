"""Mac lifecycle. Infrastructure approval, service installation and DNS are separate operations."""

import fcntl
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import authority
import origin
import provision
from authority import private, save

REPO = HERE.parents[1]
ROOT = Path.home() / "Library/Application Support/Gateway"
AGENTS = Path.home() / "Library/LaunchAgents"
DOMAIN = f"gui/{os.getuid()}"
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
LABEL = "local.gateway."
JOBS = ("connector", "serve", "bridge")


def run(*args, timeout=90, env=None):
    return subprocess.run(
        args, capture_output=True, check=True, env=env, timeout=timeout
    ).stdout


def clean():
    return dict(PATH=PATH, HOME=str(Path.home()))


def profile():
    return json.loads(private(ROOT / "profile.json").read_bytes())


def release(which="current"):
    rev = private(ROOT / which).read_text()
    if not re.fullmatch("[0-9a-f]{40}", rev):
        raise ValueError("Unknown release")
    return private(ROOT / "releases" / rev, True)


# The models the service may use. Kept in each release, so going back brings back its own.
MODELS = "ai-gateway/models.auto.tfvars"


def models(rev, repo=None):
    """The reviewed choices in that commit, as the worker reads them."""
    text = run("git", "-C", repo or REPO, "show", f"{rev}:{MODELS}").decode()
    return json.dumps(provision.chosen(text)).encode()


def stage(repo, root, *, publish=True):
    def git(*args):
        return run("git", "-C", repo, *args)

    rev = git("rev-parse", "HEAD").decode().strip()
    dest = root / "releases" / rev
    if git(
        "status", "--porcelain", "--", "local/gateway", "services/ai-gateway/service", MODELS
    ):
        raise ValueError("Commit and review the gateway first")
    if dest.exists():
        private(dest, True)
        if private(dest / "complete").read_text() != rev:
            raise ValueError("Incomplete release. Inspect before trying again.")
        if publish:
            save(root / "staged", rev.encode(), replace=True)
        return dest
    dest.mkdir(mode=0o700)
    # A virtual environment cannot be moved after creation. Publish the pointer last.
    for base, where in (
        ("services/ai-gateway/service", dest / "service"),
        ("local/gateway", dest),
    ):
        where.mkdir(exist_ok=True, mode=0o700)
        for path in (
            git("ls-tree", "--name-only", rev + ":" + base).decode().splitlines()
        ):
            if re.fullmatch(
                r"[a-z_0-9]+\.py|apple_app_attest_root\.pem|requirements\.txt", path
            ):
                save(where / path, git("show", f"{rev}:{base}/{path}"))
    save(dest / "models.json", models(rev, repo))
    run("uv", "venv", "--offline", "--python", "3.12", dest / "venv")
    run(
        "uv",
        "pip",
        "sync",
        "--offline",
        "--link-mode",
        "copy",
        "--only-binary",
        ":all:",
        "--python",
        dest / "venv/bin/python",
        dest / "requirements.txt",
        timeout=360,
    )
    for file in dest.rglob("*"):
        if not file.is_symlink():
            file.chmod(0o700 if file.is_dir() or file.stat().st_mode & 0o100 else 0o600)
    run(dest / "venv/bin/python", "-IB", "-c", "import mlflow, psycopg, uvicorn, jwt")
    save(dest / "complete", rev.encode())
    if publish:
        save(root / "staged", rev.encode(), replace=True)
    return dest


def command(folder, action, *args):
    return [
        str(folder / "venv/bin/python"),
        "-IB",
        str(folder / "runtime.py"),
        action,
        *args,
    ]


def plist(name, args):
    return {
        "Label": LABEL + name,
        "ProgramArguments": args,
        "EnvironmentVariables": clean(),
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 20,
        "Umask": 0o077,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }


def loaded(job):
    result = subprocess.run(
        ["launchctl", "print", f"{DOMAIN}/{LABEL}{job}"], capture_output=True
    )
    return result.returncode == 0, b"state = running" in result.stdout


def stop(job):
    service = f"{DOMAIN}/{LABEL}{job}"
    if loaded(job)[0]:
        info = run("launchctl", "print", service)
        pid = re.search(rb"(?m)^\s*pid = ([1-9][0-9]*)\s*$", info)
        run("launchctl", "bootout", service)
        # launchd can return while the old worker is still draining requests.
        end = time.monotonic() + 45
        while True:
            alive = bool(pid)
            if pid:
                try:
                    os.kill(int(pid[1]), 0)
                except ProcessLookupError:
                    alive = False
            if not alive and not loaded(job)[0]:
                break
            if time.monotonic() >= end:
                raise RuntimeError("Previous job has not stopped")
            time.sleep(0.25)
    (AGENTS / (LABEL + job + ".plist")).unlink(missing_ok=True)


def start(job, args):
    stop(job)
    path = AGENTS / (LABEL + job + ".plist")
    # LaunchAgents is shared with other apps. Only create our own file.
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as out:
        out.write(plistlib.dumps(plist(job, args)))
    run("launchctl", "bootstrap", DOMAIN, path)


def ready(folder, wait=60):
    import httpx

    host = profile()["host"]
    end = time.monotonic() + wait
    with httpx.Client(
        transport=httpx.HTTPTransport(uds=str(ROOT / "app.sock")),
        timeout=3,
        trust_env=False,
    ) as http:
        while time.monotonic() < end:
            try:
                if (
                    loaded("serve")[1]
                    and loaded("bridge")[1]
                    and http.get("http://" + host + "/healthz").status_code == 204
                    and http.get("http://" + host + "/probe/identity").status_code
                    == 404
                ):
                    run(*command(folder, "check-db"), env=clean(), timeout=12)
                    return
            except (httpx.HTTPError, subprocess.SubprocessError):
                pass
            time.sleep(2)
    raise RuntimeError("No healthy local gateway")


def activate(which):
    target = release(which)
    old = release() if (ROOT / "current").exists() else None
    config = ROOT / "tester-models.json"
    if config.exists() or config.is_symlink():
        # A typo or an incompatible release must not take down a working host.
        run(*command(target, "check-tester"), env=clean())
    if (target / "models.json").exists():
        # The same for the models, in every release that has them.
        run(*command(target, "check-settings"), env=clean())
    # Stop ingress while changing releases. Reconnecting is always explicit.
    stop("connector")
    stop("serve")
    start("bridge", command(target, "bridge"))
    try:
        run(*command(target, "experiments"), env=clean(), timeout=180)
        start("serve", command(target, "serve"))
        ready(target)
    except Exception:
        stop("serve")
        stop("bridge")
        raise
    if old and old != target:
        save(ROOT / "previous", old.name.encode(), replace=True)
    save(ROOT / "current", target.name.encode(), replace=True)


def tunnel_command(*args):
    binary = shutil.which("cloudflared", path=PATH)
    if not binary:
        raise ValueError("Missing connector binary")
    return [binary, "tunnel", *map(str, args)]


def manager():
    # Only this command can use the temporary management certificate. Never a login job.
    cert = private(Path(os.environ["TUNNEL_ORIGIN_CERT"]))
    return dict(PATH=PATH, HOME=str(ROOT), TUNNEL_ORIGIN_CERT=str(cert))


def connector(action):
    data = profile()
    host = origin.hostname(data["host"])
    creds = ROOT / "tunnel.json"
    config = ROOT / "ingress.json"
    ready(release())
    if action == "create":
        if creds.exists() or (ROOT / "tunnel-id").exists():
            raise ValueError("Never replace existing credentials")
        run(
            *tunnel_command(
                "create", "--credentials-file", creds, "personal-ai-gateway"
            ),
            env=manager(),
        )
        value = str(uuid.UUID(json.loads(private(creds).read_bytes())["TunnelID"]))
        save(ROOT / "tunnel-id", value.encode())
        return
    tunnel = str(uuid.UUID(private(ROOT / "tunnel-id").read_text()))
    if json.loads(private(creds).read_bytes())["TunnelID"] != tunnel:
        raise ValueError("Different tunnel")
    expected = origin.config(ROOT, host, tunnel)
    if action == "connect":
        save(config, json.dumps(expected).encode(), replace=True)
        run(*tunnel_command("--config", config, "ingress", "validate"), env=clean())
        start("connector", tunnel_command("--config", config, "run", tunnel))
    elif action == "dns":
        if (
            not loaded("connector")[1]
            or json.loads(private(config).read_bytes()) != expected
        ):
            raise ValueError("Verify connector first")
        # Never pass --overwrite-dns or inherit the environment flag that enables it.
        for kind in ("A", "AAAA", "CNAME", "TXT", "MX", "NS", "HTTPS", "CAA"):
            result = run("dig", "+noall", "+comments", "+answer", host, kind)
            if (
                b"status: NXDOMAIN" not in result and b"status: NOERROR" not in result
            ) or b"ANSWER: 0," not in result:
                raise ValueError("DNS is occupied or uncertain")
        run(*tunnel_command("route", "dns", tunnel, host), env=manager())


def main(action):
    os.umask(0o077)
    if os.path.lexists(ROOT / "delivery-pending.json") and action not in ("logs", "check"):
        raise RuntimeError("Review the interrupted delivery first")
    if action == "tester-send":
        # Use the installed client. Never hold the maintenance lock at a prompt.
        private(ROOT, True)
        subprocess.run(command(release(), "tester-send"), env=clean(), check=True)
        return
    ROOT.mkdir(mode=0o700, exist_ok=True)
    private(ROOT, True)
    for name in ("certificates", "releases", "backups"):
        (ROOT / name).mkdir(mode=0o700, exist_ok=True)
        private(ROOT / name, True)
    with (ROOT / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(ROOT / "delivery-pending.json") and action not in ("logs", "check"):
            raise RuntimeError("Review the interrupted delivery first")
        if action == "stage":
            stage(REPO, ROOT)
        elif action == "tester-check":
            reply = run(*command(release("staged"), "check-tester"), env=clean())
            print(reply.decode().strip())
        elif action == "prepare":
            provision.prepare(ROOT, REPO, os.environ["GATEWAY_HOST"])
        elif action == "renew":
            provision.renew(ROOT)
        elif action == "bind":
            provision.bind(ROOT, REPO)
        elif action == "revert-cert":
            provision.revert_certificate(ROOT)
        elif action in ("retention", "expire"):
            days = os.environ.get("TRACE_RETENTION_DAYS", "0")
            if action == "expire" and any(loaded(job)[0] for job in JOBS):
                raise ValueError("Stop this gateway first")
            state = "running" if loaded("bridge")[0] else "stopped"
            reply = run(
                *command(release("staged"), action, days, state), env=clean(), timeout=600
            )
            print(reply.decode().strip())
        elif action in ("database", "recover", "backup"):
            if loaded("serve")[0]:
                raise ValueError("Stop this gateway first")
            extra = [os.environ["SNAPSHOT"]] if action == "recover" else []
            reply = run(
                *command(release("staged"), action, *extra), env=clean(), timeout=420
            )
            if action == "backup":
                print("Verified snapshot", reply.decode().strip())
        elif action in ("install", "rollback"):
            activate("previous" if action == "rollback" else "staged")
        elif action in ("create", "connect", "dns"):
            connector(action)
        elif action == "check":
            ready(release())
            if loaded("connector")[0]:
                if not loaded("connector")[1]:
                    raise ValueError("Connector is not running")
                wanted = origin.config(
                    ROOT, profile()["host"], private(ROOT / "tunnel-id").read_text()
                )
                if json.loads(private(ROOT / "ingress.json").read_bytes()) != wanted:
                    raise ValueError("Unexpected ingress rules")
            authority.pair(
                ROOT / "certificates" / str(uuid.UUID(profile()["active"])), margin=30
            )
            print("Gateway and database ready. Certificate valid beyond 30 days.")
        elif action == "logs":
            print(
                "".join(private(ROOT / "events.log").read_text().splitlines(True)[-50:])
            )
        elif action in ("stop", "uninstall"):
            for job in JOBS:
                stop(job)
            if action == "uninstall":
                for file in (
                    "app.sock",
                    ".s.PGSQL.56433",
                    "current",
                    "previous",
                    "staged",
                ):
                    (ROOT / file).unlink(missing_ok=True)
                for folder in (ROOT / "releases").iterdir():
                    if re.fullmatch("[0-9a-f]{40}", folder.name):
                        shutil.rmtree(private(folder, True))
        else:
            raise ValueError("Unknown gateway command")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as error:
        sys.exit(
            "Gateway operation stopped ("
            + type(error).__name__
            + "). Review private prerequisites."
        )
