"""Offline proof of recovery using an isolated, disposable PostgreSQL server."""
from contextlib import contextmanager
import gzip
import json
import os
import subprocess
import time
import uuid

from records import ordered
from runtime import validate_receipts
from setup import TABLES, require

POSTGRES = "postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"
PSQL = ("psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "course")
DUMP = ("pg_dump", "-U", "postgres", "-d", "course", "-Fc")
EXPORT = ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
          "SELECT json_build_object(" + ",".join(
              f"'{t}', coalesce((SELECT json_agg(r) FROM drill.{t} AS r),'[]')" for t in TABLES)
          + ");\nCOMMIT;\n").encode()


def docker(*args, data=None):
    result = subprocess.run(["docker", "--context", "desktop-linux", *args],
                            input=data, capture_output=True, timeout=90, check=True)
    return result.stdout


@contextmanager
def isolated():
    require(not os.getenv("DOCKER_HOST") and docker("context", "inspect", "desktop-linux",
            "--format", "{{.Endpoints.docker.Host}}").startswith(b"unix:"), "Use local Docker Desktop.")
    name = "course-restore-" + uuid.uuid4().hex
    identifier = docker("run", "--rm", "--pull=never", "-d", "--name", name, "--network", "none",
                        "--memory=384m", "--tmpfs", "/var/lib/postgresql/data:rw,size=192m",
                        "-e", "POSTGRES_DB=course", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                        POSTGRES, "-c", "listen_addresses=").decode().strip()

    def inside(*args, data=None):
        return docker("exec", "-i", identifier, *args, data=data)

    try:
        for attempt in range(100):
            try:
                # The entrypoint starts a temporary server before replacing itself.
                inside("sh", "-ec", 'test "$(cat /proc/1/comm)" = postgres && pg_isready -U postgres -d course')
                break
            except subprocess.CalledProcessError:
                if attempt == 99:
                    raise
                time.sleep(.25)
        yield inside
    finally:
        docker("stop", "-t", "3", identifier)
        require(not docker("ps", "-aq", "--filter", "id=" + identifier).strip(), "Check scratch cleanup.")


def restored(dump):
    require(dump.startswith(b"PGDMP"), "Not a PostgreSQL archive.")
    with isolated() as run:
        run("pg_restore", "--exit-on-error", "--no-owner", "--no-privileges",
            "-U", "postgres", "-d", "course", data=dump)
        return ordered(json.loads(run(*PSQL, data=EXPORT)))


def recover_snapshot(archive, dump):
    """Rebuild all five collections in an isolated scratch database."""
    rows = ordered(json.loads(gzip.decompress(archive)))
    for name, group in rows.items():
        for row in group:
            validate_receipts(name, row)
    receipts = any("saves" in row for row in rows["docs"])
    with isolated() as run:
        run("pg_restore", "--exit-on-error", "--no-owner", "--no-privileges", "--schema-only",
            "-U", "postgres", "-d", "course", data=dump)
        if receipts:
            # json_populate_recordset would silently skip this Tables-only field.
            run(*PSQL, data=b"ALTER TABLE drill.docs ADD COLUMN saves text;")
        for name in TABLES:
            for group in range(0, len(rows[name]), 100):
                # Only hex enters the SQL syntax. Never interpolate learner text.
                encoded = json.dumps(rows[name][group:group + 100], allow_nan=False).encode().hex()
                sql = (f"INSERT INTO drill.{name} SELECT * FROM json_populate_recordset(NULL::drill.{name},"
                       f"convert_from(decode('{encoded}', 'hex'), 'UTF8')::json);")
                run(*PSQL, data=sql.encode())
        recovered = ordered(json.loads(run(*PSQL, data=EXPORT)))
        if receipts:
            # An absent property becomes SQL NULL. Explicit nulls were rejected above.
            for row in recovered["docs"]:
                if row["saves"] is None:
                    del row["saves"]
        require(recovered == rows, "Restored rows differ.")
        # PostgreSQL exports whole seconds as 2 even for a double stored as 2.0.
        # Equality above must hold before restoring the archived number type.
        for name in TABLES:
            for original, actual in zip(rows[name], recovered[name], strict=True):
                for field, value in actual.items():
                    if type(value) is int and type(original[field]) is float:
                        actual[field] = float(value)
        require(json.dumps(recovered, sort_keys=True, allow_nan=False) ==
                json.dumps(rows, sort_keys=True, allow_nan=False), "Restored types differ.")
    return recovered
