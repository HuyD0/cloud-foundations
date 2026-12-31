"""One database and one limited login on the apps' existing PostgreSQL 17 instance."""

import hashlib
import json
import secrets
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from contextlib import contextmanager

from authority import private, save

DB = "gateway_traces"
PORT = "56433"
URI = "postgresql:///" + DB


@contextmanager
def admin(root):
    # Never select a cluster from the operator's current Kubernetes context.
    private(root, True)
    with tempfile.NamedTemporaryFile(dir=root) as kube:
        subprocess.run(
            ["k3d", "kubeconfig", "get", "foundations"],
            check=True,
            stdout=kube,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        kube.flush()

        def execute(args, data=b""):
            cmd = [
                "kubectl",
                "--kubeconfig",
                kube.name,
                "-n",
                "local-course",
                "exec",
                "-i",
                "deploy/postgres",
                "--",
                *args,
            ]
            result = subprocess.run(cmd, input=data, capture_output=True, timeout=180)
            if result.returncode:
                raise RuntimeError("Private database operation failed")
            return result.stdout

        yield execute


def sql(execute, query, db="postgres"):
    return (
        execute(
            ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", db],
            query.encode(),
        )
        .decode()
        .strip()
    )


def create(execute, name):
    sql(
        execute,
        f"""CREATE DATABASE {name} OWNER {DB} ALLOW_CONNECTIONS false;
        REVOKE ALL ON DATABASE {name} FROM PUBLIC;
        ALTER DATABASE {name} ALLOW_CONNECTIONS true;""",
    )


def setup(root, execute):
    file = root / "pgpass"
    if file.exists() or sql(
        execute,
        f"""SELECT 1 FROM pg_roles WHERE rolname='{DB}';
        SELECT 1 FROM pg_database WHERE datname='{DB}';""",
    ):
        raise ValueError("Existing database, role or login. Inspect before continuing.")
    if (
        sql(
            execute,
            """SELECT current_setting('server_version_num')::int / 10000,
        EXISTS(SELECT FROM pg_database WHERE datname='course'),
        NOT EXISTS(SELECT FROM pg_database, LATERAL aclexplode(coalesce(datacl,acldefault('d',datdba))) a
        WHERE datallowconn AND NOT datistemplate AND datname <> 'postgres'
        AND a.grantee=0 AND a.privilege_type='CONNECT');""",
        )
        != "17|t|t"
    ):
        raise ValueError("Check database isolation first")
    password = secrets.token_urlsafe(40)
    save(file, f"*:{PORT}:{DB}:{DB}:{password}\n".encode())
    # psql's password command sends a SCRAM verifier to PostgreSQL. No secret in SQL or argv.
    sql(
        execute,
        f"""SET password_encryption='scram-sha-256';
CREATE ROLE {DB} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 4;
\\password {DB}
{password}
{password}
""",
    )
    create(execute, DB)
    if (
        sql(
            execute,
            f"""SELECT has_database_privilege('{DB}', 'course', 'CONNECT'),
        EXISTS(SELECT FROM pg_roles WHERE rolcanlogin AND NOT rolsuper AND rolname <> '{DB}'
        AND has_database_privilege(rolname,'{DB}','CONNECT'));""",
        )
        != "f|f"
    ):
        raise ValueError("Check database grants")


def environment(root):
    return dict(
        PGHOST=str(root),
        PGPORT=PORT,
        PGUSER=DB,
        PGDATABASE=DB,
        PGCONNECT_TIMEOUT="8",
        PGPASSFILE=str(private(root / "pgpass")),
        MLFLOW_SQLALCHEMYSTORE_POOL_SIZE="1",
        MLFLOW_SQLALCHEMYSTORE_MAX_OVERFLOW="1",
        MLFLOW_SQLALCHEMYSTORE_POOL_RECYCLE="300",
        MLFLOW_DISABLE_TELEMETRY="true",
        MLFLOW_MODEL_CATALOG_URI="",
        MLFLOW_ENABLE_ASYNC_TRACE_LOGGING="false",
    )


def experiments(root, apps):
    import mlflow

    mlflow.set_tracking_uri(URI)
    result = {}
    for name, app in apps.items():
        experiment = mlflow.get_experiment_by_name(name)
        location = (root / "artifacts" / name).as_uri()
        if experiment and (
            experiment.lifecycle_stage != "active"
            or experiment.artifact_location != location
        ):
            raise ValueError("Unexpected trace location")
        number = (
            experiment.experiment_id
            if experiment
            else mlflow.create_experiment(name, artifact_location=location)
        )
        result[name] = dict(app, trace_experiment=str(number))
    return result


def counts(execute, name):
    return sql(
        execute,
        """SELECT (SELECT count(*) FROM experiments),
        (SELECT count(*) FROM trace_info), (SELECT count(*) FROM runs);""",
        name,
    )


def restore(execute, target, dump):
    execute(
        [
            "pg_restore",
            "--exit-on-error",
            "--no-privileges",
            "--no-owner",
            "--role",
            DB,
            "-U",
            "postgres",
            "-d",
            target,
        ],
        dump,
    )


def backup(root, execute):
    path = root / "backups" / secrets.token_hex(8)
    path.mkdir(parents=True, mode=0o700)
    before = counts(execute, DB)
    dump = execute(["pg_dump", "-Fc", "-U", "postgres", "-d", DB])
    save(path / "traces.dump", dump)
    shutil.copytree(root / "artifacts", path / "artifacts")
    scratch = "gw_check_" + secrets.token_hex(8)
    create(execute, scratch)
    try:
        restore(execute, scratch, (path / "traces.dump").read_bytes())
        if counts(execute, scratch) != before or counts(execute, DB) != before:
            raise ValueError("Recheck a quiet database")
    finally:
        sql(execute, f"DROP DATABASE {scratch};")
    save(path / "verified", before.encode())
    return path


def recover(root, execute, path):
    # No DROP or overwrite on restore. Original artifact URIs require the same private root.
    private(path, True)
    verified = private(path / "verified").read_text()
    if (root / "artifacts").exists():
        raise ValueError("Existing artifacts")
    dump = private(path / "traces.dump").read_bytes()
    setup(root, execute)
    restore(execute, DB, dump)
    if counts(execute, DB) != verified:
        raise ValueError("Restored counts differ")
    shutil.copytree(private(path / "artifacts", True), root / "artifacts")


DAY_MS = 86_400_000


def retention_days(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 5:
        raise ValueError("Use a whole number of days")
    return int(value)


def retention(root, days, *, execute=None):
    """Preview by default. Only the stopped maintenance command supplies execute."""
    import mlflow

    path = root / "retention-preview.json"
    now = time.time_ns() // 1_000_000
    days = retention_days(days)
    if not days:
        if execute is not None:
            raise ValueError("Expiry disabled")
        path.unlink(missing_ok=True)
        return "Expiry disabled. No traces removed."
    # A shorter window would under-report this month's credit estimates.
    month = datetime.fromtimestamp(now / 1000, UTC).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    cutoff = min(now - days * DAY_MS, int(month.timestamp()) * 1000)
    if execute is not None:
        prior = json.loads(private(path).read_bytes())
        if (prior["days"] != days or not 0 <= now - prior["at"] < 3_600_000
                or prior["cutoff"] > cutoff):
            raise ValueError("Preview again")
        cutoff = prior["cutoff"]

    client = mlflow.MlflowClient(tracking_uri=URI)
    targets = {}
    for name, app in json.loads(private(root / "apps.json").read_bytes()).items():
        number = app["trace_experiment"]
        experiment = client.get_experiment(number)
        if (experiment.name != name or experiment.lifecycle_stage != "active"
                or experiment.artifact_location != (root / "artifacts" / name).as_uri()):
            raise ValueError("Unexpected trace location")
        token = None
        ids = []
        while True:
            page = client.search_traces(
                locations=[number], include_spans=False, max_results=100, page_token=token,
                filter_string=f"attributes.timestamp_ms < {cutoff}",
            )
            for trace in page:
                info = trace.info
                if (info.request_time < cutoff and info.experiment_id == number
                        and info.tags.get("app") == name
                        and info.tags.get("mlflow.traceName") in {"gateway.call", "device.call"}):
                    ids.append(info.trace_id)
            token = page.token
            if not token:
                break
        targets[number] = sorted(ids)
    count = sum(map(len, targets.values()))
    digest = hashlib.sha256(json.dumps(targets, sort_keys=True).encode()).hexdigest()
    if execute is None:
        receipt = dict(days=days, at=now, cutoff=cutoff, digest=digest)
        save(path, json.dumps(receipt).encode(), replace=True)
        date = datetime.fromtimestamp(cutoff / 1000, UTC).isoformat()
        return f"Preview only. {count} eligible local traces before {date}. No traces removed."
    if not count or prior["digest"] != digest:
        raise ValueError("Nothing eligible or selection changed")
    # Backup includes a scratch restore. Invalidate the receipt before the
    # first deletion so a partial failure always needs a fresh review.
    snapshot = backup(root, execute)
    path.unlink()
    for number, ids in targets.items():
        for i in range(0, len(ids), 100):
            batch = ids[i:i+100]
            if client.delete_traces(experiment_id=number, trace_ids=batch) != len(batch):
                raise ValueError("Partial expiry. Preview again")
    return f"Removed {count} local traces. Verified backup {snapshot.name}."


def export(root):
    """Only for the local SQL store. Read through MLflow's public client, never Databricks."""
    import mlflow

    client = mlflow.MlflowClient(tracking_uri=URI)
    ids = [
        v["trace_experiment"]
        for v in json.loads(private(root / "apps.json").read_text()).values()
    ]
    token = None
    while True:
        page = client.search_traces(locations=ids, max_results=100, page_token=token)
        for trace in page:
            for span in trace.data.spans:
                if span.name in ("gateway.call", "device.call"):
                    yield dict(
                        ns=span.start_time_ns,
                        name=span.name,
                        attributes={
                            k: v
                            for k, v in span.attributes.items()
                            if k.startswith("gw.")
                        },
                    )
        token = page.token
        if not token:
            break
