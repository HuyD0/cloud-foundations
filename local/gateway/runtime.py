"""Runs only from the private, staged release. No credentials in launchd arguments."""

import fcntl
import json
import logging
import logging.handlers
import os
import socket
import stat
import sys
import threading
import uuid
from pathlib import Path

RELEASE = Path(__file__).resolve().parent
ROOT = RELEASE.parents[1]
sys.path.insert(0, str(RELEASE))

import authority
import bridge
import database
import origin


def read(name):
    return json.loads(authority.private(ROOT / name).read_bytes())


def worker_settings(first=None):
    """What is read at each start, and by the offline checks. Before a first install there is no apps.json: give the profile."""
    env = {"GATEWAY_APPS": first["GATEWAY_APPS"] if first else json.dumps(read("apps.json"))}
    if (ROOT / "credits.json").exists():
        env["GATEWAY_CREDITS"] = json.dumps(read("credits.json"))
    if os.path.lexists(RELEASE / "models.json"):
        # Put there by "make gateway-stage", from the commit of this release. It replaces the
        # first choices in the profile, which stay there for an older release to go back to.
        models = json.loads(authority.private(RELEASE / "models.json").read_bytes())
        env |= {
            "ANTHROPIC_MODEL": models["default"],
            "GATEWAY_MODELS": json.dumps(models["by_feature"]),
            "GATEWAY_CHOICES": json.dumps(models["choices"]),
        }
    for filename, key in (("tester-models.json", "GATEWAY_TESTER_MODELS"),
                          ("alpha-apps.json", "GATEWAY_ALPHA_APPS")):
        path = ROOT / filename
        if path.exists() or path.is_symlink():
            # Preserve duplicate keys so the service can reject ambiguous choices.
            env[key] = authority.private(path).read_text()
    # A launch environment alone must never grant an extra phone access.
    env.setdefault("GATEWAY_ALPHA_APPS", "{}")
    return env


def check_settings():
    """Whether this release could start with the saved settings. Nothing is stopped or asked."""
    from service import credits
    from service.settings import Settings

    env = read("profile.json")["env"]
    # The profile's apps, as an install makes apps.json from them after this. They have no trace
    # experiment yet, which provider checks need: check_tester reads those.
    skip = {"GATEWAY_APPS", "GATEWAY_TESTER_MODELS"}
    env |= {name: value for name, value in worker_settings(env).items() if name not in skip}
    settings = Settings.from_env(env)
    if settings is None:
        raise ValueError("No apps")
    credits.read(env.get("GATEWAY_CREDITS", ""), settings.models)


def check_tester():
    from service import credits
    from service.settings import Settings

    profile = read("profile.json")["env"]
    env = profile | worker_settings()
    # Installation regenerates the app records. Never validate stale permissions.
    apps = json.loads(env["GATEWAY_APPS"])
    for app in apps.values():
        app.pop("trace_experiment", None)
    if apps != json.loads(profile["GATEWAY_APPS"]):
        raise ValueError("Install the app settings before enabling provider checks")
    settings = Settings.from_env(env)
    if not settings or not settings.tester or not settings.tester.test_models:
        raise ValueError("No provider checks configured")
    credits.read(env.get("GATEWAY_CREDITS", ""), settings.models)
    return settings


def allowed(env):
    from service import providers, tokens

    result = {
        tokens.STORAGE_RESOURCE,
        env["ANTHROPIC_WIF_AUDIENCE"],
        env["OPENAI_WIF_AUDIENCE"],
    }
    for key in ("GOOGLE_WIF_AUDIENCE", "DRILL_SPEECH_AUDIENCE"):
        if key in env:
            result.add(env[key])
    if env.get("FOUNDRY_ENDPOINT"):
        result.add(providers.FOUNDRY_RESOURCE)
    return result


class SafeEvents(logging.Filter):
    """Persist only fixed event names. Discard even exception messages and URLs."""

    def filter(self, record):
        try:
            event = json.loads(record.getMessage())["event"]
        except (ValueError, KeyError, TypeError):
            return False
        if event not in (
            "registered",
            "call",
            "usage",
            "refused",
            "warm_failed",
            "cap_reached",
            "store_failed",
            "internal_error",
            "trace_failed",
            "unsettled",
            "settle_failed",
            "not_configured",
            "speech_disabled",
        ):
            return False
        record.msg, record.args, record.exc_info, record.exc_text = (
            event,
            (),
            None,
            None,
        )
        return True


def serve(profile):
    import uvicorn
    from service import gateway
    from service.app import app

    path = ROOT / "app.sock"
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Unexpected socket path")
        path.unlink()
    handler = logging.handlers.RotatingFileHandler(
        ROOT / "events.log", maxBytes=262144, backupCount=3
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    handler.addFilter(SafeEvents())
    gateway.log.handlers = [handler]
    gateway.log.propagate = False
    folder = ROOT / "certificates" / str(uuid.UUID(profile["active"]))
    authority.pair(folder)
    client = str(uuid.UUID(profile["client"]))
    resources = allowed(profile["env"])

    def fetch(resource):
        return authority.exchange(
            profile["tenant"], client, resource, resources, folder
        )

    with (
        authority.endpoint(client, resources, fetch) as env,
        socket.socket(socket.AF_UNIX) as sock,
    ):
        os.environ.update(
            env, GATEWAY_CLIENT_ADDRESS="cloudflare", GATEWAY_TRACE_STORE="postgresql",
            GATEWAY_DEPLOYMENT="local",
        )
        os.environ.update(worker_settings())
        if gateway._get(app) is None:
            raise ValueError("Gateway settings missing")
        sock.bind(str(path))
        path.chmod(0o600)
        config = uvicorn.Config(
            origin.public(app, origin.hostname(profile["host"])),
            workers=1,
            proxy_headers=False,
            log_config=None,
            access_log=False,
            server_header=False,
            timeout_graceful_shutdown=25,
        )
        uvicorn.Server(config).run(sockets=[sock])


def run(action):
    os.umask(0o077)
    authority.private(ROOT, True)
    os.chdir(ROOT)
    path, home = os.environ["PATH"], Path.home()
    os.environ.clear()
    os.environ.update(PATH=path, HOME=str(ROOT), MLFLOW_DISABLE_AGENT_HINT="true")
    if action in ("bridge", "database", "recover", "backup", "retention", "expire"):
        # Only cluster utilities need the operator's local Docker context.
        os.environ["HOME"] = str(home)
    if action == "check-tester":
        settings = check_tester()
        print("Valid tester choices:", ", ".join(sorted(settings.tester.test_models)))
    elif action == "check-settings":
        check_settings()
    elif action == "tester-send":
        import try_provider

        try_provider.confirm(check_tester(), origin.hostname(read("profile.json")["host"]), home)
    elif action == "bridge":
        with bridge.listen(ROOT) as server:
            server.serve_forever()
    elif action in ("retention", "expire"):
        os.environ.update(database.environment(ROOT))
        days = sys.argv[2]
        if action == "retention" and sys.argv[3] == "running":
            print(database.retention(ROOT, days))
            return
        with bridge.listen(ROOT) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                if action == "expire":
                    with database.admin(ROOT) as execute:
                        print(database.retention(ROOT, days, execute=execute))
                else:
                    print(database.retention(ROOT, days))
            finally:
                server.shutdown()
    elif action in ("database", "recover", "backup"):
        with database.admin(ROOT) as execute:
            if action == "database":
                database.setup(ROOT, execute)
                (ROOT / "artifacts").mkdir(mode=0o700)
            if action == "recover":
                name = sys.argv[2]
                if len(name) != 16 or not name.isalnum():
                    raise ValueError("Invalid snapshot")
                database.recover(ROOT, execute, ROOT / "backups" / name)
            if action == "backup":
                print(database.backup(ROOT, execute).name)
    else:
        os.environ.update(database.environment(ROOT))
        if action == "export":
            for row in database.export(ROOT):
                print(json.dumps(row))
            return
        if action == "check-db":
            import psycopg

            with psycopg.connect(database.URI, connect_timeout=5) as conn:
                if conn.execute(
                    "select current_database(), current_user"
                ).fetchone() != (database.DB, database.DB):
                    raise ValueError("Unexpected connection")
            return
        profile = read("profile.json")
        if action == "experiments":
            from service.settings import Settings

            apps = json.loads(profile["env"]["GATEWAY_APPS"])
            if Settings.from_env(profile["env"]) is None:
                raise ValueError("No apps")
            updated = database.experiments(ROOT, apps)
            authority.save(
                ROOT / "apps.json", json.dumps(updated).encode(), replace=True
            )
        elif action == "serve":
            with (ROOT / "worker.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                from provision import ENV_KEYS

                if set(profile["env"]) - ENV_KEYS:
                    raise ValueError("Unexpected setting")
                os.environ.update(profile["env"])
                serve(profile)
        else:
            raise ValueError("Unexpected command")


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except Exception:
        sys.exit(
            "Private gateway operation failed. Check dependencies and local settings."
        )
