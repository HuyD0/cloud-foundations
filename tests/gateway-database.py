"""Integration test. The entire database and its local network live only in this test."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "local/gateway"), str(BASE / "services/ai-gateway")]
import bridge
import database
from authority import save
from service.traces import MlflowTraces

IMAGE = "postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"


def exercise(root, container, snapshot=None):
    def execute(args, data=b""):
        r = subprocess.run(
            ["docker", "exec", "-i", container, *args],
            input=data,
            capture_output=True,
            timeout=60,
        )
        if r.returncode:
            raise RuntimeError("test failed at " + args[0])
        return r.stdout

    def forward(root, peer):
        subprocess.run(
            ["docker", "exec", "-i", container, "nc", "127.0.0.1", "5432"],
            stdin=peer,
            stdout=peer,
            timeout=100,
            stderr=subprocess.DEVNULL,
        )

    for _ in range(90):
        try:
            execute(["pg_isready", "-h", "127.0.0.1", "-U", "postgres"])
            break
        except RuntimeError:
            time.sleep(1)
    database.sql(
        execute, "CREATE DATABASE course; REVOKE ALL ON DATABASE course FROM PUBLIC;"
    )
    if snapshot:
        (root / "pgpass").rename(root / "previous-pass")
        (root / "artifacts").rename(root / "previous-artifacts")
        database.recover(root, execute, snapshot)
        assert database.counts(execute, database.DB).split("|")[1] == "1"
        print("PASS restored into a second empty PostgreSQL instance")
        return
    database.setup(root, execute)
    (root / "artifacts").mkdir(mode=0o700)
    try:
        database.setup(root, execute)
    except ValueError:
        pass
    else:
        raise AssertionError("overwrote database")
    os.environ.update(database.environment(root), GATEWAY_TRACE_STORE="postgresql")
    with bridge.listen(root, forward) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        apps = database.experiments(root, {"sample": {}})
        save(root / "apps.json", json.dumps(apps).encode())
        record = dict(
            app="sample",
            request_id="example",
            cost_micros=3000,
            outcome="ok",
            prompt="must not persist",
            route="credit_estimate",
        )
        now = time.time_ns()
        asyncio.run(
            MlflowTraces(None).write(
                apps["sample"]["trace_experiment"], record, now - 1000, now
            )
        )
        rows = list(database.export(root))
        assert len(rows) == 1 and rows[0]["attributes"]["gw.cost_micros"] == 3000
        assert "must not persist" not in str(rows)
        path = database.backup(root, execute)
        assert (path / "verified").is_file()
        assert (
            database.sql(
                execute,
                "SELECT has_database_privilege('gateway_traces','course','CONNECT')",
            )
            == "f"
        )
        assert database.counts(execute, database.DB).split("|")[1] == "1"
        server.shutdown()
    print(
        "PASS PostgreSQL isolation, MLflow write and read, backup and scratch restore"
    )

    return path


if __name__ == "__main__":
    os.umask(0o077)
    # Synthetic credentials only. Never enter the workstation cluster or expose a port.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        root = Path(tmp)
        os.chdir(tmp)
        os.environ.setdefault("DOCKER_CONFIG", str(Path.home() / ".docker"))
        os.environ["HOME"] = tmp
        for name in list(os.environ):
            if name.startswith(("PG", "MLFLOW_", "DATABRICKS_")):
                del os.environ[name]
        os.environ["MLFLOW_DISABLE_AGENT_HINT"] = "true"
        snapshot = None
        for attempt in range(2):
            cid = subprocess.check_output(
                [
                    "docker",
                    "run",
                    "--pull=never",
                    "--network=none",
                    "--rm",
                    "-d",
                    "--tmpfs",
                    "/var/lib/postgresql/data",
                    "-e",
                    "POSTGRES_PASSWORD",
                    IMAGE,
                ],
                text=True,
                env=dict(os.environ, POSTGRES_PASSWORD=secrets.token_urlsafe(48)),
            ).strip()
            try:
                snapshot = exercise(root, cid, snapshot)
            finally:
                subprocess.run(
                    ["docker", "rm", "-f", cid], stdout=subprocess.DEVNULL, check=True
                )
