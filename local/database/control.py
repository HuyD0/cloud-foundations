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
# database: {login: the most connections it may hold}. The door list names the same ones. Family Hub's sign-in and its
# groceries have a login each, and neither can read what belongs to the other.
APPS = {"drill_alpha": {"drill_alpha_app": 5}, "family_hub": {"family_shop": 5, "family_identity": 5}}
APP = "applications.argoproj.io"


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


def logins(apps):
    return {login: most for of_one in apps.values() for login, most in of_one.items()}


def named(kube, db, apps=APPS):
    """How many of this app's database and logins are there."""
    people = ", ".join(f"'{name_ok(login)}'" for login in apps[db])
    return int(sql(kube, f"SELECT (SELECT count(*) FROM pg_database WHERE datname = '{name_ok(db)}') + (SELECT count(*) FROM pg_roles WHERE rolname IN ({people}))"))


def add(kube, db, apps=APPS):
    """A database and its logins, still shut: no login can enter until `let_in`. Returns each login's password."""
    name_ok(db)
    require(db in apps, "Not an app this server knows.")
    require(sum(logins(apps).values()) <= MOST_CONNECTIONS - KEPT_FREE, "Together the apps could use every connection.")
    require(named(kube, db, apps) == 0, "That database or login is already there. Nothing was changed.")
    passwords = {login: secrets.token_hex(32) for login in apps[db]}
    for login, most in apps[db].items():
        sql(kube, f"""CREATE ROLE {login} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS
            CONNECTION LIMIT {most} PASSWORD '{passwords[login]}';
            ALTER ROLE {login} SET statement_timeout = '15s'; ALTER ROLE {login} SET lock_timeout = '5s';
            ALTER ROLE {login} SET idle_in_transaction_session_timeout = '30s'""")
    sql(kube, f"CREATE DATABASE {db} ALLOW_CONNECTIONS false")
    sql(kube, nobody_but_named(db))
    sql(kube, f"ALTER DATABASE {db} ALLOW_CONNECTIONS true")
    sql(kube, "REVOKE ALL ON SCHEMA public FROM PUBLIC", db)
    return passwords


def let_in(kube, db, apps=APPS):
    sql(kube, f"GRANT CONNECT ON DATABASE {name_ok(db)} TO {', '.join(apps[db])}")


def shut_out(kube, db, apps=APPS):
    people = ", ".join(f"'{login}'" for login in apps[db])
    sql(kube, f"REVOKE CONNECT ON DATABASE {name_ok(db)} FROM {', '.join(apps[db])}; "
              f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename IN ({people})")


def doors(kube):
    """The server's own door list, as PostgreSQL read it. It must name exactly the apps in `APPS`."""
    return sql(kube, "SELECT concat_ws(' ', type, array_to_string(database, ','), array_to_string(user_name, ','), auth_method, error) "
                     "FROM pg_hba_file_rules ORDER BY rule_number").splitlines()


def door_list(apps=APPS):
    return ["local all postgres peer", *(f"host {db} {login} scram-sha-256" for db, people in apps.items() for login in people), "host all all reject"]


def check_apart(kube, passwords, apps=APPS):
    """Really try each login on each database. `passwords` holds the logins to try."""
    require(doors(kube) == door_list(apps), "The door list lets in something else, or misses an app. If this is a newer checkout "
            "than the installed server, run: make database-upgrade APPROVED=yes")
    here = sql(kube, "SELECT datname FROM pg_database WHERE datallowconn ORDER BY 1").splitlines()
    require(set(here) <= {*apps, "postgres", "template1"}, "There is a database this server should not have.")
    extra = sql(kube, "SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' AND rolname <> 'postgres' ORDER BY 1").splitlines()
    require(set(extra) <= set(logins(apps)), "There is a login this server should not have.")
    for db, login, most in ((db, login, most) for db, people in apps.items() for login, most in people.items() if login in extra):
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
    """An app that is in use must be able to enter: its logins are there, may log in and may connect."""
    for db in sorted(dbs):
        for login in apps[db]:
            require(sql(kube, f"SELECT rolcanlogin AND has_database_privilege(oid, '{name_ok(db)}', 'CONNECT') FROM pg_roles WHERE rolname = '{login}'") == "t",
                    f"{db} is in use, but its app can no longer enter it.")


def drop_trials(kube, db):
    """Every command that makes a trial holds the one lock, so a trial that is still here was cut off, and is only a copy."""
    for left in sql(kube, f"SELECT datname FROM pg_database WHERE datname ~ '^{name_ok(db)}_trial_[0-9a-f]{{8}}$'").splitlines():
        sql(kube, f"DROP DATABASE {name_ok(left)} WITH (FORCE)")


def backup_one(kube, db, folder, now, expected=None):
    """A copy counts only after it was restored into an empty trial database and compared."""
    trial = f"{name_ok(db)}_trial_{secrets.token_hex(4)}"  # a name nobody else has, so the clean-up can only remove this one
    with talk(kube, db) as t:  # the sums and the copy see the same moment, even while people are saving
        t.run("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        moment = t.run("SELECT pg_export_snapshot()")
        before = pg.fingerprint(t)
        require(expected in (None, before), "The records are not the ones that were tested.")
        dump = kube.run("exec", "deploy/postgres", "--", "pg_dump", "-U", "postgres", "-Fc", f"--snapshot={moment}", "-d", db, timeout=600)
    drop_trials(kube, db)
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


def unfinished(folder, db):
    """Here while a restore of this database is under way. Until it ends, what is in there is not worth a copy."""
    return Path(folder) / db / "unfinished"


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
        if unfinished(folder, db).exists():
            failed.append(db)  # the good copies stay, and the next restore still finds them
            continue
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


def aim(kube, repo, revision):
    """Point Argo CD at another commit, and only if nobody changed its settings meanwhile. Returns the commit it had."""
    app = kube.get(APP, "shared-database", ns="argocd")
    source = app["spec"]["source"]
    require(source["repoURL"] == repo and source["path"] == "local/database/server", "Argo CD runs this server from somewhere else. Stop and look.")
    kube.run("patch", APP, "shared-database", "--type=json", "-p", json.dumps([
        {"op": "test", "path": "/metadata/resourceVersion", "value": app["metadata"]["resourceVersion"]},
        {"op": "replace", "path": "/spec/source/targetRevision", "value": revision}]), ns="argocd")
    return source["targetRevision"]


def in_step(status, revision):
    """Argo CD runs that commit. An older door list that it keeps on purpose is the only thing it may call extra."""
    sync = status.get("sync", {})
    extra = [r for r in status.get("resources", []) if r.get("status") != "Synced"]
    return sync.get("revision") == revision and status.get("health", {}).get("status") == "Healthy" and (
        sync.get("status") == "Synced" or sync.get("status") == "OutOfSync" and bool(extra) and all(r.get("requiresPruning") and r["kind"] == "ConfigMap" and r["name"].startswith("door-list-") for r in extra))


def settled(kube, revision, wanted, seconds):
    """Wait until Argo CD runs that commit and the server uses that door list. Returns how long nobody could reach it."""
    away, gone = 0.0, None
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        asked = time.monotonic()
        try:
            there = doors(kube)
            server = kube.get("deployment", "postgres")
            if server.get("status", {}).get("readyReplicas") != 1:  # apps only reach it once it counts as ready
                raise Refused("not ready")
            if gone is not None:
                away, gone = away + asked - gone, None
            status = kube.get(APP, "shared-database", ns="argocd").get("status", {})
            if there == wanted and in_step(status, revision):
                wait_ready(kube, 30)
                return away
        except (Refused, subprocess.SubprocessError):
            gone = asked if gone is None else gone
        time.sleep(0.5)
    raise pg.Stop("The server did not start with the new door list.")


def keep_lists(kube):
    """The list in use stays beside the new one, for the way back. This tells Argo CD that it is meant to."""
    for name in json.loads(kube.run("get", "configmap", "-o", "json"))["items"]:
        name = name["metadata"]["name"]
        if name.startswith("door-list-"):
            kube.run("annotate", "--overwrite", "configmap", name, "argocd.argoproj.io/compare-options=IgnoreExtraneous")


def upgrade(kube, repo, revision, folder, seconds=300):
    """The server of this checkout, with every record kept. PostgreSQL restarts when the door list changed, so its apps wait.

    Copies come first. If the new one does not start, the old commit is put back and waited for."""
    wait_ready(kube, 30)
    keep_disk(kube)
    before = doors(kube)
    made, failed = backup(kube, folder)
    require(not failed, "First the backups must work. Nothing was changed: " + ", ".join(failed))
    marks = {db: pg.oid(kube, db) for db in databases(kube)}
    keep_lists(kube)
    old = aim(kube, repo, revision)
    print(f"Before this, the server ran commit {old}. If the Mac stops now, that is the way back.", flush=True)
    try:
        away = settled(kube, revision, door_list(), seconds)
    except BaseException:
        aim(kube, repo, old)
        settled(kube, old, before, seconds)
        print("The new server did not start. The old one is back.")
        raise
    require({db: pg.oid(kube, db) for db in databases(kube)} == marks, "The server came back with other databases. Stop every app and look.")
    keep_disk(kube)
    check_apart(kube, {})
    return away


def timer_ready():
    """The nightly backup is on, and its own copy of the code is this one, so it knows every app here."""
    on = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True).returncode == 0
    return on and all((HOME / "code" / name).is_file() and (HOME / "code" / name).read_bytes() == (HERE / name).read_bytes() for name in ("pg.py", "control.py"))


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
    parser.add_argument("action", choices=["install", "upgrade", "check", "backup", "nightly", "timer-on", "timer-off"])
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
    source = published() if action in ("install", "upgrade") else None
    with pg.this_mac() as kube, (pg.private_folder(HOME) / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "install":
            install(kube, through_argo(kube, *source), (HERE.parent / "course/storage-class.yaml").read_bytes())
            check_apart(kube, {})
            print("The empty database is running. No app uses it, and there is no nightly backup yet.")
        elif action == "upgrade":
            away = upgrade(kube, *source, HOME / "backups")
            if PLIST.exists():
                timer(True)  # its copy of this code must know the same apps
            print(f"The server runs this checkout's version, with every database still there. Its apps could not save for about {away:.0f} seconds.")
            print("The nightly backup knows every app now." if PLIST.exists() else "The nightly backup is off. Turn it on before moving an app.")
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
            print(f"{len(made)} good backup(s) in {str(HOME / 'backups').replace(str(Path.home()), '~', 1)}")
            require(not failed, "Not good: " + ", ".join(failed))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (Refused, OSError, subprocess.SubprocessError, ValueError, KeyError) as problem:
        sys.exit(f"Stopped ({type(problem).__name__}). Nothing after that step was done.")
