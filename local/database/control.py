"""Install, check and back up the shared database on this Mac. A merge never runs any of this.

Anything that changes the cluster or the Mac's timer needs --owner-approved, and that needs the owner's own yes.
"""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pg
from pg import KEPT_FREE, MOST_CONNECTIONS, NAMESPACE, Refused, name_ok, require, sql, talk

HOME = Path.home() / "Library/Application Support/shared-database"
LABEL = "local.foundations.shared-database"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
FREE = 5 * 1024**3
# The web update job's private note that Alpha saves here. Where it exists, a missing database is always a fault.
SELECTION = Path.home() / "Library/Application Support/foundations-web/alpha-shared.json"
# database: (login, the most connections it may hold). The door list and the network rules name the same ones.
APPS = {"drill_alpha": ("drill_alpha_app", 5)}


def nobody_but_named(text):
    """PostgreSQL lets every login into every database unless told otherwise."""
    return f"REVOKE ALL ON DATABASE {text} FROM PUBLIC"


def install(kube, apply_server, storage_class):
    """An empty server. It has no app, no login but the administrator's and no record."""
    require(not kube.get("namespace", NAMESPACE), "There is already something called data here. Nothing was changed.")
    volumes = json.loads(kube.run("get", "pv", "-o", "json"))["items"]
    require(not any(v["spec"].get("claimRef", {}).get("namespace") == NAMESPACE for v in volumes),
            "A disk from an earlier install is still here. Look at it before making an empty one.")
    if not kube.get("storageclass", "course-local-retain"):
        kube.run("create", "-f", "-", data=storage_class)
    kube.run("create", "-f", "-", data=(HERE / "foundation.yaml").read_bytes())
    kube.run("create", "-f", "-", data=(HERE / "claim.yaml").read_bytes())
    kube.create({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "administrator", "namespace": NAMESPACE},
                 "immutable": True, "stringData": {"password": secrets.token_hex(32)}})
    apply_server()
    wait_ready(kube)
    for db in ("postgres", "template1"):
        sql(kube, nobody_but_named(db))
    keep_disk(kube)


def wait_ready(kube, seconds=240):
    for _ in range(seconds // 3):
        found = kube.get("deployment", "postgres")
        if found and found.get("status", {}).get("readyReplicas") == 1 and found["status"].get("observedGeneration") == found["metadata"]["generation"]:
            return
        time.sleep(3)
    raise pg.Stop("The database did not get ready. Nothing uses it yet, so nothing else is affected.")


def keep_disk(kube):
    claim = kube.get("pvc", "shared-data")
    volume = kube.get("pv", claim["spec"]["volumeName"])
    require(volume["spec"]["persistentVolumeReclaimPolicy"] == "Retain", "The disk would be deleted with its claim. Stop here.")


def add(kube, db, apps=APPS):
    """A database and its login, still shut: the login cannot enter until `let_in`. Returns the login's password."""
    name_ok(db)
    require(db in apps, "Not an app this server knows.")
    login, most = apps[db]
    require(sum(n for _, n in apps.values()) <= MOST_CONNECTIONS - KEPT_FREE, "Together the apps could use every connection.")
    require(sql(kube, f"SELECT count(*) FROM pg_database WHERE datname = '{db}'") == "0"
            and sql(kube, f"SELECT count(*) FROM pg_roles WHERE rolname = '{name_ok(login)}'") == "0",
            "That database or login is already there. Nothing was changed.")
    password = secrets.token_hex(32)
    sql(kube, f"""CREATE ROLE {login} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS
        CONNECTION LIMIT {most} PASSWORD '{password}';
        ALTER ROLE {login} SET statement_timeout = '15s'; ALTER ROLE {login} SET lock_timeout = '5s';
        ALTER ROLE {login} SET idle_in_transaction_session_timeout = '30s'""")
    sql(kube, f"CREATE DATABASE {db} ALLOW_CONNECTIONS false")
    sql(kube, nobody_but_named(db))
    sql(kube, f"ALTER DATABASE {db} ALLOW_CONNECTIONS true")
    sql(kube, "REVOKE ALL ON SCHEMA public FROM PUBLIC", db)
    return password


def let_in(kube, db, apps=APPS):
    sql(kube, f"GRANT CONNECT ON DATABASE {name_ok(db)} TO {apps[db][0]}")


def shut_out(kube, db, apps=APPS):
    login = apps[db][0]
    sql(kube, f"REVOKE CONNECT ON DATABASE {name_ok(db)} FROM {login}; "
              f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '{login}'")


def doors(kube):
    """The server's own door list, as PostgreSQL read it. It must name exactly the apps in `APPS`."""
    return sql(kube, "SELECT concat_ws(' ', type, array_to_string(database, ','), array_to_string(user_name, ','), auth_method, error) "
                     "FROM pg_hba_file_rules ORDER BY rule_number").splitlines()


def check_apart(kube, passwords, apps=APPS):
    """Really try each login on each database. `passwords` holds the logins to try."""
    wanted = ["local all postgres peer", *(f"host {db} {login} scram-sha-256" for db, (login, _) in apps.items()), "host all all reject"]
    require(doors(kube) == wanted, "The door list lets in something else, or misses an app.")
    here = sql(kube, "SELECT datname FROM pg_database WHERE datallowconn ORDER BY 1").splitlines()
    require(set(here) <= {*apps, "postgres", "template1"}, "There is a database this server should not have.")
    extra = sql(kube, "SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' AND rolname <> 'postgres' ORDER BY 1").splitlines()
    require(set(extra) <= {login for login, _ in apps.values()}, "There is a login this server should not have.")
    for db, (login, most) in apps.items():
        if login not in extra:
            continue
        require(sql(kube, f"SELECT rolconnlimit = {most} AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication) "
                          f"FROM pg_roles WHERE rolname = '{login}'") == "t", f"{login} can do more than it should.")
        for other in here:
            may = sql(kube, f"SELECT has_database_privilege('{login}', '{other}', 'CONNECT')") == "t"
            require(other == db or not may, f"{login} has a right on {other}.")
            if login in passwords:
                try:
                    sql(kube, "SELECT 1", other, login, passwords[login])
                    entered = True
                except Refused as no:
                    require(no.why in ("door list", "no right to enter"), f"{login} was stopped, but for another reason ({no.why}).")
                    entered = False
                require(entered == (other == db and may), f"{login} on {other} is not as it should be.")


def check_ways_in(kube, dbs, apps=APPS):
    """An app that is in use must be able to enter: its login is there, may log in and may connect."""
    for db in sorted(dbs):
        login, _ = apps[db]
        require(sql(kube, f"SELECT rolcanlogin AND has_database_privilege(oid, '{name_ok(db)}', 'CONNECT') FROM pg_roles WHERE rolname = '{login}'") == "t",
                f"{db} is in use, but its app can no longer enter it.")


def backup_one(kube, db, folder, now, expected=None):
    """A copy counts only after it was restored into an empty trial database and compared."""
    trial = f"{name_ok(db)}_trial_{secrets.token_hex(4)}"  # a name nobody else has, so the clean-up can only remove this one
    with talk(kube, db) as t:  # the sums and the copy see the same moment, even while people are saving
        t.run("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        moment = t.run("SELECT pg_export_snapshot()")
        before = pg.fingerprint(t)
        require(expected in (None, before), "The records are not the ones that were tested.")
        dump = kube.run("exec", "deploy/postgres", "--", "pg_dump", "-U", "postgres", "-Fc", f"--snapshot={moment}", "-d", db, timeout=600)
    require(sql(kube, f"SELECT count(*) FROM pg_database WHERE starts_with(datname, '{db}_trial_')") == "0", "A trial database was left behind. Look at it first.")
    sql(kube, f"CREATE DATABASE {trial} ALLOW_CONNECTIONS false")
    try:
        sql(kube, nobody_but_named(trial))
        sql(kube, f"ALTER DATABASE {trial} ALLOW_CONNECTIONS true")
        kube.run("exec", "-i", "deploy/postgres", "--", "pg_restore", "-U", "postgres", "--exit-on-error", "--single-transaction",
                 "-d", trial, data=dump, timeout=600)
        with talk(kube, trial) as t:
            require(pg.fingerprint(t) == before, f"The restored copy of {db} is different. It was not kept.")
    finally:
        sql(kube, f"DROP DATABASE {trial} WITH (FORCE)")
    return pg.write_private(pg.private_folder(Path(folder) / db) / (now.strftime("%Y-%m-%dT%H%M%SZ") + ".dump"), dump)


def taken(path):
    found = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d{6})Z\.dump", path.name)
    return datetime.strptime(found[1], "%Y-%m-%dT%H%M%S").replace(tzinfo=timezone.utc) if found else None


def old_ones(folder):
    """Keep the newest of each of the last 7 days, 4 weeks and 6 months that have one. Files it did not name are left alone."""
    newest_first = sorted(((when, path) for path in Path(folder).iterdir() if (when := taken(path))), reverse=True)
    keep = set()
    for most, period in ((7, "%Y-%m-%d"), (4, "%G-%V"), (6, "%Y-%m")):
        seen = {}
        for when, path in newest_first:
            seen.setdefault(when.strftime(period), path)
        keep.update(list(seen.values())[:most])
    return [path for _, path in newest_first if path not in keep]


def in_use(folder, db=None, yes=True):
    """The databases an app depends on, noted outside the server, so one that disappears is missed."""
    note = Path(folder) / "in-use.json"
    names = set(json.loads(note.read_bytes())) if note.exists() else set()
    if db:
        names = names | {db} if yes else names - {db}
        pg.private_folder(folder)
        pg.replace_private(note, json.dumps(sorted(names)).encode())
    return names


def needed(folder):
    return in_use(folder) | ({"drill_alpha"} if SELECTION.exists() else set())


def databases(kube):
    return [db for db in sql(kube, "SELECT datname FROM pg_database WHERE datallowconn ORDER BY 1").splitlines() if db in APPS]


def backup(kube, folder, now=None):
    """Each database by itself, so one failure does not stop the rest. Old copies go only after a new one is good."""
    now = now or datetime.now(timezone.utc)
    made, failed = [], []
    free = int(kube.run("exec", "deploy/postgres", "--", "df", "-Pk", "/data").decode().splitlines()[-1].split()[3]) * 1024
    if min(free, shutil.disk_usage(pg.private_folder(folder)).free) < FREE:
        return made, ["space"]  # a copy and its trial would take more, from the disk the running apps share
    here = databases(kube)
    failed += sorted(needed(folder) - set(here))
    for db in here:
        try:
            made.append(backup_one(kube, db, folder, now))
            for path in old_ones(Path(folder) / db):
                path.unlink()
        except (pg.Stop, Refused, OSError, subprocess.SubprocessError):
            failed.append(db)
    return made, failed


def newest(folder, db):
    place = Path(folder) / db
    return max((when for path in place.iterdir() if (when := taken(path)) and path.stat().st_size), default=None) if place.is_dir() else None


def late(folder, dbs, now=None):
    now = now or datetime.now(timezone.utc)
    return [db for db in dbs if not (when := newest(folder, db)) or now - when > timedelta(hours=26)]


def tell(words):
    """A notice on this Mac. Fixed words only."""
    subprocess.run(["osascript", "-e", f'display notification "{words}" with title "Shared database"'], capture_output=True, timeout=20)


def nightly(run):
    """Nobody watches at night, so every way this can fail has to say so, also a cluster that is stopped."""
    try:
        run()
    except BaseException:
        tell("A backup did not work, or the disk is nearly full. Ask Claude to look.")
        raise


def published():
    """Only a clean copy of main that is already on GitHub may be installed."""
    def git(*args):
        return subprocess.run(["git", "-C", str(HERE), *args], capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    found = re.fullmatch(r"(?:git@github\.com:|https://github\.com/)([A-Za-z0-9-]+/cloud-foundations)(?:\.git)?", git("remote", "get-url", "origin"))
    require(found, "Expected the cloud-foundations repository.")
    repo, revision = f"https://github.com/{found[1]}.git", git("rev-parse", "HEAD")
    require(git("ls-remote", repo, "refs/heads/main").split()[:1] == [revision] and not git("status", "--porcelain"),
            "Use a clean checkout of the newest main.")
    return repo, revision


def through_argo(kube, repo, revision):
    def apply():
        text = (HERE / "application.yaml").read_text().replace("REPO_URL", repo).replace("REVISION", revision)
        require(not kube.get("applications.argoproj.io", "shared-database", ns="argocd"), "Argo CD already has this app.")
        kube.run("create", "-f", "-", data=text.encode(), ns="argocd")
    return apply


def timer(on):
    """A copy every night at 03:30. It runs from its own folder, so a removed checkout does not stop it."""
    where = f"gui/{os.getuid()}"
    if not on:
        subprocess.run(["launchctl", "bootout", f"{where}/{LABEL}"], capture_output=True)
        require(subprocess.run(["launchctl", "print", f"{where}/{LABEL}"], capture_output=True).returncode, "The Mac did not stop the nightly backup. It is still on.")
        PLIST.unlink(missing_ok=True)
        return
    code = pg.private_folder(HOME / "code")
    for name in ("pg.py", "control.py"):
        (code / name).unlink(missing_ok=True)
        pg.write_private(code / name, (HERE / name).read_bytes())
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProcessType": "Background", "Umask": 0o077, "WorkingDirectory": str(HOME),
        "StartCalendarInterval": {"Hour": 3, "Minute": 30},  # a Mac asleep then does it on waking
        "ProgramArguments": ["/opt/homebrew/bin/python3", "-IB", str(code / "control.py"), "nightly"],
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}}))
    subprocess.run(["launchctl", "bootout", f"{where}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", where, str(PLIST)], check=True, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "check", "backup", "nightly", "timer-on", "timer-off"])
    parser.add_argument("--owner-approved", action="store_true")
    args = parser.parse_args()
    require(args.owner_approved or args.action in ("check", "nightly"),
            "This changes the Mac. Ask the owner first, then add APPROVED=yes.")
    if args.action.startswith("timer"):
        require(sys.platform == "darwin" and not os.getenv("GITHUB_ACTIONS"), "Use the Mac.")
        timer(args.action == "timer-on")
        print("The nightly backup is " + args.action.split("-")[1] + ".")
        return
    if args.action == "nightly":
        nightly(lambda: work("backup"))
    else:
        work(args.action)


def work(action):
    source = published() if action == "install" else None
    with pg.this_mac() as kube, (pg.private_folder(HOME) / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "install":
            install(kube, through_argo(kube, *source), (HERE.parent / "course/storage-class.yaml").read_bytes())
            check_apart(kube, {})
            print("The empty database is running. No app uses it, and there is no nightly backup yet.")
        elif action == "check":
            wait_ready(kube, 30)
            keep_disk(kube)
            check_apart(kube, {})
            here = set(databases(kube))
            gone = needed(HOME / "backups") - here
            require(not gone, "An app needs this database, and it is not there: " + ", ".join(sorted(gone)))
            check_ways_in(kube, needed(HOME / "backups"))
            waiting = late(HOME / "backups", sorted(here))
            print("The database is healthy and only its own apps may enter.")
            require(not waiting, "No good backup in the last 26 hours for: " + ", ".join(waiting))
        else:
            made, failed = backup(kube, HOME / "backups")
            print(f"{len(made)} good backup(s) in {HOME / 'backups'}")
            require(not failed, "Not good: " + ", ".join(failed))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (Refused, OSError, subprocess.SubprocessError, ValueError, KeyError) as problem:
        sys.exit(f"Stopped ({type(problem).__name__}). Nothing after that step was done.")
