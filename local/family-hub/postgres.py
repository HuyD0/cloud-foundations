"""Shared local PostgreSQL. Credentials and dumps stay under Application Support."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from control import APP, ROOT, WEB, job, private, save, start, registered

PORT = 56432
NAME = "family_hub"
ROLES = ("family_shop", "family_identity")
BRIDGE = WEB + ".postgres"
CONFIG = ROOT / "postgres.json"
PENDING = ROOT / "postgres.pending.json"
KUBE = ["kubectl", "--namespace=local-course"]
PYTHON = APP / ".venv/bin/python"


def bridge():
    if not all(shutil.which(n) for n in ("kubectl", "k3d")):
        raise SystemExit("Install the local cluster tools first.")
    return job(
        BRIDGE,
        ["/usr/bin/python3", "-IB", ROOT / "bridge.py"],
        {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
    )


def install_bridge():
    save(ROOT / "bridge.py", Path(__file__).with_name("bridge.py").read_bytes())
    start(bridge())


@contextmanager
def admin():
    """Use the named local cluster only. Keep bootstrap material out of argv and logs."""
    private(ROOT)
    with tempfile.NamedTemporaryFile(dir=ROOT) as file:
        subprocess.run(
            ["k3d", "kubeconfig", "get", "foundations"],
            check=True,
            stdout=file,
            timeout=15,
        )
        file.flush()

        def execute(args, data=b""):
            outcome = subprocess.run(
                KUBE
                + ["--kubeconfig", file.name, "exec", "-i", "deploy/postgres", "--"]
                + args,
                input=data,
                capture_output=True,
                timeout=60,
            )
            if outcome.returncode:
                # Database errors can echo statements, row values or credentials.
                raise RuntimeError("Private database operation failed: " + args[0])
            return outcome.stdout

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


def ddl():
    return subprocess.check_output(
        [PYTHON, "-B", "-m", "family_hub.migrate", "schema"], cwd=APP, text=True
    )


def setup():
    if CONFIG.exists() or PENDING.exists():
        raise SystemExit("Existing settings detected. Reuse the original installation.")
    schema = ddl()
    config = {"port": PORT, "database": NAME}
    with admin() as execute:
        if (
            sql(
                execute,
                "SELECT current_setting('server_version_num')::int/10000,has_database_privilege('course','course','CONNECT'),NOT EXISTS(SELECT 1 FROM aclexplode(coalesce(datacl,acldefault('d',datdba))) a WHERE a.grantee=0 AND a.privilege_type='CONNECT') FROM pg_database WHERE datname='course';",
            )
            != "17|t|t"
        ):
            raise SystemExit("Check the local course database and grants.")
        if sql(
            execute,
            "SELECT datname FROM pg_database WHERE datname='family_hub';SELECT rolname FROM pg_roles WHERE rolname IN ('family_shop','family_identity');",
        ):
            raise SystemExit("Existing database or logins. No replacements.")
        statements = ["BEGIN;", "SET LOCAL password_encryption='scram-sha-256';"]
        for key, role in zip(("shopping", "identity"), ROLES):
            secret = secrets.token_urlsafe(40)
            config[key] = {"user": role, "password": secret}
            statements.append(
                f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 5 PASSWORD '{secret}';"
            )
        save(PENDING, json.dumps(config).encode())
        statements.append("""COMMIT;
        CREATE DATABASE family_hub ALLOW_CONNECTIONS false;
        REVOKE ALL ON DATABASE family_hub FROM PUBLIC;
        ALTER DATABASE family_hub ALLOW_CONNECTIONS true;""")
        sql(execute, "\n".join(statements))
        sql(
            execute,
            "BEGIN; REVOKE ALL ON SCHEMA public FROM PUBLIC;\n"
            + schema
            + """
           GRANT USAGE ON SCHEMA public TO family_shop, family_identity;
           GRANT SELECT, INSERT, UPDATE ON items TO family_shop;
           GRANT SELECT, INSERT ON selected_deals TO family_shop;
           GRANT SELECT, INSERT, DELETE ON offers,shopping_checks TO family_shop;
           GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO family_shop;
           GRANT SELECT, INSERT, DELETE ON clients, grants, browser_sessions TO family_identity;
           GRANT CONNECT ON DATABASE family_hub TO family_shop, family_identity;
           COMMIT;""",
            NAME,
        )
        acl(execute)
    install_bridge()
    print("Dedicated database created. Private socket started. Live service unchanged.")


def acl(execute):
    checks = sql(
        execute,
        """SELECT NOT has_database_privilege('course','family_hub','CONNECT'),
        NOT has_database_privilege('family_shop','course','CONNECT'),
        NOT has_database_privilege('family_identity','course','CONNECT'),
        NOT has_table_privilege('family_shop','grants','SELECT'),
        NOT has_table_privilege('family_identity','items','SELECT'),
        NOT has_schema_privilege('family_shop','public','CREATE'),
        NOT has_schema_privilege('family_identity','public','CREATE'),
        has_table_privilege('family_shop','offers','INSERT'),
        has_table_privilege('family_identity','grants','SELECT'),
        (SELECT count(*)=2 FROM pg_roles WHERE rolname IN ('family_shop','family_identity')
        AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls));""",
        NAME,
    )
    if checks != "|".join(["t"] * 10):
        raise SystemExit("Database access check failed.")
    print("Course, shopping and identity access checks passed.")


def backup(execute):
    folder = ROOT / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    private(folder)
    dump = execute(["pg_dump", "-U", "postgres", "--format=custom", "--dbname", NAME])
    if not dump.startswith(b"PGDMP"):
        raise SystemExit("Invalid backup.")
    path = folder / time.strftime("family-%Y%m%d-%H%M%S.dump")
    with path.open("xb") as file:
        file.write(dump)
    scratch = "family_restore_" + secrets.token_hex(8)
    sql(
        execute,
        f"CREATE DATABASE {scratch} ALLOW_CONNECTIONS false; REVOKE ALL ON DATABASE {scratch} FROM PUBLIC; ALTER DATABASE {scratch} ALLOW_CONNECTIONS true;",
    )
    try:
        execute(
            [
                "pg_restore",
                "--exit-on-error",
                "--no-privileges",
                "-U",
                "postgres",
                "-d",
                scratch,
            ],
            path.read_bytes(),
        )
        counts = (
            "SELECT "
            + ",".join(
                f"(SELECT count(*) FROM {t})"
                for t in (
                    "items",
                    "offers",
                    "selected_deals",
                    "shopping_checks",
                    "clients",
                    "grants",
                    "browser_sessions",
                )
            )
            + ";"
        )
        restored = sql(execute, counts, scratch)
        if restored != sql(execute, counts, NAME):
            raise SystemExit("Counts changed during backup. Repeat and compare.")
    finally:
        sql(execute, f"DROP DATABASE {scratch};")
    print("Private PostgreSQL dump restored in isolation and all table counts matched.")
    return path


def activate():
    with admin() as execute:
        acl(execute)
        sql(
            execute,
            """SELECT setval('items_id_seq', COALESCE(max(id),1),count(*)>0) FROM items;
            SELECT setval('offers_rowid_seq', COALESCE(max(rowid),1),count(*)>0) FROM offers;""",
            NAME,
        )
        backup(execute)
    if CONFIG.exists() or not registered(BRIDGE):
        raise SystemExit("Check the bridge and existing configuration.")
    private(PENDING).rename(CONFIG)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["setup"]:
        setup()
    elif sys.argv[1:] == ["bridge"]:
        private(ROOT)
        install_bridge()
    elif sys.argv[1:] == ["backup"]:
        with admin() as execute:
            acl(execute)
            backup(execute)
    elif sys.argv[1:] == ["check"]:
        with admin() as execute:
            acl(execute)
    else:
        sys.exit("Choose setup, check or backup")
