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
        assert database.counts(execute, database.DB).split("|")[1] == "2"
        # The original and the expired trace are in the verified backup.
        assert database.sql(execute, "select count(*) from trace_tags where key='prompt_cache' and value='hit'",
                            database.DB) == "2"
        print("PASS restored both traces and cache tags into a second empty PostgreSQL instance")
        return
    database.setup(root, execute)
    (root / "artifacts").mkdir(mode=0o700)
    try:
        database.setup(root, execute)
    except ValueError:
        pass
    else:
        raise AssertionError("overwrote database")
    os.environ.update(database.environment(root), GATEWAY_TRACE_STORE="postgresql", GATEWAY_DEPLOYMENT="local")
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
            input_kind="image", image_count=1, output_format="json_schema",
            provider="openai", model="openai/sample", requested_model="sample",
            input_tokens=80, output_tokens=20, cache_read_tokens=15, prompt_cache="hit",
            provider_offset_us=1000, provider_us=10000, first_chunk_us=3000, first_text_ms=5,
            image="must not persist", schema="must not persist", answer="must not persist",
        )
        now = time.time_ns()
        writer = MlflowTraces(None)
        number = apps["sample"]["trace_experiment"]

        def emit(end):
            asyncio.run(writer.write(number, record, end - 15_000_000, end))

        emit(now)
        import mlflow

        client = mlflow.MlflowClient(tracking_uri=database.URI)
        [trace] = client.search_traces(locations=[number])
        assert trace.info.tags["gateway_host"] == "local" and trace.info.tags["prompt_cache"] == "hit"
        assert trace.info.token_usage["total_tokens"] == 100
        assert "must not persist" not in trace.to_json()
        spans = {s.name: s for s in trace.data.spans}
        assert len(spans) == 2 and spans["chat sample"].parent_id == spans["gateway.call"].span_id
        assert spans["chat sample"].attributes["gen_ai.response.time_to_first_chunk"] == 0.003
        rows = list(database.export(root))
        assert len(rows) == 1 and rows[0]["attributes"]["gw.cost_micros"] == 3000
        assert "must not persist" not in str(rows)
        assert rows[0]["attributes"]["gw.first_text_ms"] == 5
        for invalid in ("-1", "all", "", "1.5", "999999", True):
            try:
                database.retention_days(invalid)
            except ValueError:
                continue
            raise AssertionError("accepted invalid retention")
        assert "disabled" in database.retention(root, "0")
        assert "0 eligible" in database.retention(root, "90")
        emit(now - 120 * database.DAY_MS * 1_000_000)

        def refused(days, runner=execute):
            try:
                database.retention(root, days, execute=runner)
            except (ValueError, FileNotFoundError):
                return
            raise AssertionError("unexpected deletion")

        refused("90")  # an old record arrived after the preview
        assert "1 eligible" in database.retention(root, "90")
        refused("10")
        refused("0")
        def no_backup(*args):
            raise ValueError("cannot back up")
        refused("90", no_backup)
        assert len(list(database.export(root))) == 2
        result = database.retention(root, "90", execute=execute)
        assert result.startswith("Removed 1 local traces.")
        refused("90")  # receipt is single use
        assert "0 eligible" in database.retention(root, "90")
        [fresh] = database.export(root)
        assert fresh["ns"] == now - 15_000_000 and fresh["attributes"]["gw.image_count"] == 1
        path = root / "backups" / result.split()[-1].removesuffix(".")
        print("PASS one nested provider span, one token total, expiry preview, fail closed, keep recent")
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
