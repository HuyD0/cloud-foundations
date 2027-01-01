# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0", "PyYAML==6.0.3"]
# ///
"""Move Daily Drill's web Alpha from Azure tables into the shared database, and back. A merge never runs this.

people   Copy who was let in or removed, and prove the copy by restoring it. Reads only. Do this first.
move     Close Alpha, copy everything, compare, start it on the new database and test it. Alpha stays closed.
open     Let people in again. From here, going back loses the progress made since.
undo     Go back to Azure tables. After `open`, it first carries every decision about people back.
"""
import argparse
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import fcntl
import gzip
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "course/tables")]
import control
import move as copying
import pg
from pg import require

DB = "drill_alpha"
LOGIN = control.APPS[DB][0]
SECRET = "course-shared-database"
HOME = control.HOME / "daily-drill-alpha"
TO_SHARED = {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "data"}},
                     "podSelector": {"matchLabels": {"app": "postgres"}}}],
             "ports": [{"port": 5432, "protocol": "TCP"}]}

# These three run inside Daily Drill's own image, so the app's own code decides what its tables are and who may come in.
TABLES = """
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable
from drill.server import store
if not callable(getattr(store, "pool_limit", None)):
    raise SystemExit("This version cannot limit its connections.")
made = [CreateTable(t) for t in store.metadata.sorted_tables]
made += [CreateIndex(i) for t in store.metadata.sorted_tables for i in sorted(t.indexes, key=lambda i: i.name)]
print(";".join(str(m.compile(dialect=postgresql.dialect())) for m in made))
"""
WHO_IS_IN = """
import json
from drill.server.access import PEOPLE, Access
from drill.server.store import open_store
gate = Access.from_env(open_store())
found = {}
for short, record in gate.store.list(PEOPLE):
    standing = gate._standing(str(record.get("key") or ""), record)
    found[PEOPLE + "/" + short] = [standing.state, standing.ai]
print(json.dumps(found))
"""
TRIAL = """
import sys
from drill.server.store import open_store
action, owner = sys.argv[1:]
one, path = open_store().for_owner(owner), "study/trial"
if action == "save":
    good = one.create_once(path, {"step": "learn"}) and one.update_if(path, {"step": "learn"}, {"step": "check"}) and one.update_if(path, {"step": "learn"}, {"step": "no"}) is None
else:
    good = one.get(path) == {"step": "check"}
    one.delete(path)
    good = good and one.get(path) is None
if not good:
    raise SystemExit(1)
"""


def now():
    return datetime.now(timezone.utc)


# Who was let in or removed

def people_rows(store, decode):
    """Only the records about people. Read twice, because the site may be in use."""
    def once():
        rows = [decode("docs", entry) for entry in store.for_owner("local")._under(copying.PEOPLE)]
        return sorted(rows, key=lambda row: row["path"])
    first = once()
    require(first == once(), "Someone signed in during the copy. Run it again.")
    return first


def keep_people(rows, folder, restored):
    """A private file on this Mac. It can hold names and emails. `restored` loads it somewhere empty and reads it back."""
    wanted = copying.decisions({"docs": rows})
    data = json.dumps({"made": now().isoformat(), "rows": rows}, ensure_ascii=False, allow_nan=False).encode()
    path = pg.write_private(pg.private_folder(folder) / f"people-{now():%Y-%m-%dT%H%M%S}-{uuid.uuid4().hex[:6]}.json", data)
    try:
        back = restored(json.loads(path.read_bytes())["rows"])
        require(sorted(back, key=lambda row: row["path"]) == rows and copying.decisions({"docs": back}) == wanted,
                "The restored copy is different.")
    except BaseException:
        path.unlink()  # a copy that was not proved must not look like one that was
        raise
    return path, wanted


def saved_people(folder, within=timedelta(hours=24)):
    files = sorted(Path(folder).glob("people-*.json")) if Path(folder).is_dir() else []
    require(files, "First copy who was let in or removed: make database-drill-people APPROVED=yes")
    info = files[-1].lstat()
    require(not files[-1].is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o077, "The copy of people is not private.")
    saved = json.loads(files[-1].read_bytes())
    require(now() - datetime.fromisoformat(saved["made"]) < within, "The copy of people is more than a day old. Make a new one.")
    return copying.decisions({"docs": saved["rows"]})


def restored_in_scratch(rows):
    """Into a PostgreSQL with no network that is removed straight after."""
    import restore
    with restore.isolated() as run:
        run(*restore.PSQL, data=b"CREATE TABLE people (owner text, path text, body text, updated_at double precision, saves text);")
        run(*restore.PSQL, data=f"INSERT INTO people SELECT * FROM json_populate_recordset(NULL::people, {pg.packed(json.dumps(rows))}::json);".encode())
        back = json.loads(run(*restore.PSQL, data=b"SELECT coalesce(json_agg(p), '[]') FROM people p;"))
    for row in back:
        if row["saves"] is None:
            del row["saves"]
    return back


# The move

def expected_standing(decided):
    """What the app must say about each person. Someone with no decision waits."""
    return {path: d["state"] if d["state"] in ("approved", "removed") else "waiting" for path, d in decided.items()}


def same_people(site, decided, admins):
    told = json.loads(site.in_app(WHO_IS_IN))
    wanted = expected_standing(decided)
    for path, d in decided.items():
        if d["key"] in admins:
            wanted[path] = "admin"
    require({path: state for path, (state, _) in told.items()} == wanted, "The app would let in the wrong people. It stays closed.")


def move(site, kube, read_old, columns, home, backups, step=lambda name: None):
    home = pg.private_folder(home)
    decided = saved_people(home / "people")
    require(not (home / "journal.json").exists(), "A move was started before. Use undo, or ask for help.")
    before = site.look()
    ddl = site.in_app(TABLES)
    require(copying.decisions(read_old()) == decided, "Someone was let in or removed since that copy. Make a new copy of people.")
    pg.write_private(home / "journal.json", json.dumps({"before": before}).encode())
    site.shut()
    site.stop()
    password = control.add(kube, DB)
    counts = copying.copy(kube, DB, LOGIN, ddl, columns, read_old, step)
    records = copying.contents(kube, DB, columns)
    require(copying.decisions(records) == decided, "Someone was let in or removed just before the site closed. Use undo, then start again.")
    control.check_apart(kube, {LOGIN: password})  # still shut, so every door must be closed to it
    control.let_in(kube, DB)
    control.check_apart(kube, {LOGIN: password})
    # The app makes its schema if it is missing, and PostgreSQL asks for this right even when it is there.
    pg.sql(kube, f"GRANT CREATE ON DATABASE {DB} TO {LOGIN}")
    site.use_shared(f"postgresql+psycopg://{LOGIN}:{password}@{site.server}:5432/{DB}")
    wanted = copying.form(columns, records)
    require(copying.form(columns, copying.contents(kube, DB, columns)) == wanted, "Starting the app changed its records.")
    same_people(site, decided, site.admins())
    owner = "trial-" + uuid.uuid4().hex
    site.in_app(TRIAL, "save", owner)
    site.restart()
    site.in_app(TRIAL, "recover", owner)
    require(copying.form(columns, copying.contents(kube, DB, columns)) == wanted, "The records changed after a restart.")
    copy = control.backup_one(kube, DB, backups, now())
    pg.write_private(home / "verified.json", json.dumps({"backup": copy.name, "image": site.look()}).encode())
    return counts


def open_site(site, home):
    proof = json.loads((Path(home) / "verified.json").read_bytes())
    require(not (Path(home) / "opened").exists(), "Alpha was opened before.")
    require(site.look() == proof["image"], "The site changed since it was tested.")
    pg.write_private(Path(home) / "opened", b"")  # before the first visitor, so an interrupted step still counts as opened
    site.open()


def carry_people_back(kube, store, module, encode, columns):
    """Every decision made since the move, written over the old one and read back. Progress is not carried."""
    rows = [row for row in copying.contents(kube, DB, columns)["docs"] if row["path"].startswith(copying.PEOPLE)]
    table = store._tables["docs"]
    there = {entry["path"] for entry in store.for_owner("local")._under(copying.PEOPLE)}
    require(there <= {row["path"] for row in rows}, "The old store knows someone the new one does not. Stay closed and look.")
    from azure.data.tables import UpdateMode
    for row in rows:
        table.upsert_entity(encode(module, "docs", row), mode=UpdateMode.REPLACE)
    return copying.decisions({"docs": rows})


def undo(site, kube, home, carry, read_people):
    """`carry` writes the decisions back. `read_people` reads them from the old store again."""
    home = Path(home)
    journal = json.loads((home / "journal.json").read_bytes())
    opened = (home / "opened").exists()
    site.shut()
    site.stop()
    if opened:
        decided = carry()
        require(copying.decisions({"docs": read_people()}) == decided, "The decisions about people did not arrive. Alpha stays closed.")
    site.use_tables(journal["before"])
    here = control.databases(kube)
    if DB in here:
        control.shut_out(kube, DB)
    if not opened:  # an exact copy that nobody used, and the original is back in use
        pg.sql(kube, f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        pg.sql(kube, f"DROP ROLE IF EXISTS {LOGIN}")
    site.open()
    place = home / f"undone-{now():%Y-%m-%dT%H%M%S}"
    place.mkdir(mode=0o700)
    for name in ("journal.json", "verified.json", "opened"):
        if (home / name).exists():
            (home / name).rename(place / name)
    return opened


class Site:
    """Web Alpha on the real cluster: Argo CD chooses what runs, and network rules decide who may reach it."""

    server = "postgres.data.svc.cluster.local"

    def __init__(self, ops, config, kube, revision=None):
        self.ops, self.config, self.kube, self.revision = ops, config, kube, revision
        self.pins = {True: ops.web.BASE / "alpha-shared.json", False: ops.web.BASE / "alpha-tables.json"}

    def look(self):
        return self.ops.web.live(self.ops.NS, self.config)

    def in_app(self, script, *args):
        return self.ops.k("exec", "-i", "deploy/course", "-c", "course", "--", "python", "-B", "-", *args, data=script.encode()).decode()

    def admins(self):
        return set(self.in_app("import os; print(os.environ['DRILL_ADMINS'].lower())").strip().split(","))

    def app(self):
        return self.ops.get("application", self.ops.NS)

    def choose(self, spec, stopped=False):
        current = self.app()
        if current["spec"] != spec:
            self.ops.change("application", current, [{"op": "replace", "path": "/spec", "value": spec}])
        self.ops.wait(spec, stopped=stopped)

    def rule(self, egress, people):
        """Who may come in, and the one place the app may save. Any other rule stops this."""
        rule = self.ops.get("networkpolicy", "course")
        spec = rule["spec"]
        require(spec.get("ingress", []) in ([], self.ops.LOGIN) and spec["egress"] in ([self.ops.ROUTE], [TO_SHARED]),
                "The network rules are not the ones expected.")
        self.ops.change("networkpolicy", rule, [
            {"op": "add", "path": "/spec/ingress", "value": self.ops.LOGIN if people else []},
            {"op": "replace", "path": "/spec/egress", "value": [egress or spec["egress"][0]]}])

    def shut(self):
        self.rule(None, False)

    def open(self):
        self.rule(None, True)

    @staticmethod
    def paused(spec):
        spec = deepcopy(spec)
        spec["source"]["kustomize"]["replicas"] = [{"name": "course", "count": 0}]
        return spec

    def stop(self):
        self.choose(self.paused(self.app()["spec"]), stopped=True)

    def restart(self):
        spec = self.app()["spec"]
        self.choose(self.paused(spec), stopped=True)
        self.choose(spec)
        self.ops.web.health(self.ops.NS)

    def pin(self, shared):
        """Exactly one of the two private choices exists. The release job reads it, and refuses anything else."""
        old, new = self.pins[not shared], self.pins[shared]
        spec = self.app()["spec"]
        if new.exists():
            require(not old.exists(), "Two storage choices.")
            return
        support = json.loads(old.read_bytes())["support"]
        kept = pg.private_folder(HOME) / old.name
        kept.unlink(missing_ok=True)
        old.rename(kept)
        pg.write_private(new, json.dumps({"revision": self.revision if shared else self.tables["source"]["targetRevision"],
                                          "support": support}).encode())
        return spec

    def use_shared(self, url):
        old = self.app()["spec"]
        require(old["source"]["path"] == self.ops.web.TABLES_PATH, "Alpha is not on Azure tables.")
        new = deepcopy(old)
        new["source"].update(path=self.ops.web.SHARED_PATH, targetRevision=self.revision)
        new["source"]["kustomize"].pop("replicas", None)
        new["syncPolicy"]["automated"]["prune"] = True  # the route to Azure is only for the other choice
        self.kube.create({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": SECRET, "namespace": self.ops.NS},
                          "immutable": True, "stringData": {"database": url}}, ns=self.ops.NS)
        self.rule(TO_SHARED, False)
        self.ops.controller()
        self.pin(True)
        self.choose(new)
        self.ops.web.health(self.ops.NS)

    def remember(self):
        """The exact choice before the move, kept in the journal folder so undo can put it back."""
        spec = self.app()["spec"]
        require(spec["source"]["path"] == self.ops.web.TABLES_PATH and "replicas" not in spec["source"]["kustomize"], "Alpha is not running on Azure tables.")
        path = pg.private_folder(HOME) / "tables-choice.json"
        path.unlink(missing_ok=True)
        pg.write_private(path, json.dumps(spec).encode())

    def use_tables(self, before):
        self.tables = json.loads((HOME / "tables-choice.json").read_bytes())
        self.rule(self.ops.ROUTE, False)
        # The job may have put a newer, tested website on since. Keep that one.
        self.tables["source"]["kustomize"]["images"] = self.app()["spec"]["source"]["kustomize"]["images"]
        self.pin(False)
        self.choose(self.tables)
        self.kube.run("delete", "secret", SECRET, "--ignore-not-found", ns=self.ops.NS)
        self.ops.web.health(self.ops.NS)


@contextmanager
def old_store(repo, commit):
    import records
    import runtime
    with records.adapter(repo, commit) as module:
        store = module.TableStore(records.live_url(fresh=False), prefix="drill")
        try:
            yield store, module, lambda name, entry: runtime.decode_entity(module, name, entry)
        finally:
            store.service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["people", "move", "open", "undo"])
    parser.add_argument("--repo", type=Path, help="A checkout of Daily Drill that has the running version")
    parser.add_argument("--owner-approved", action="store_true")
    args = parser.parse_args()
    require(args.owner_approved, "Ask the owner first, then add APPROVED=yes. Reading Azure costs a little, and a move closes the site.")
    import cutover as ops
    import records
    import runtime
    with pg.this_mac() as kube, (pg.private_folder(control.HOME) / "lock").open("a") as lock, \
            (ops.web.BASE / "controller.lock").open("a") as releases:
        for one in (lock, releases):
            fcntl.flock(one, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.environ["KUBECONFIG"] = kube.command[2]
        config = ops.web.read("config.json")
        commit = ops.web.selected(ops.NS, config)[1] if args.action != "undo" else ops.get("application", ops.NS)["spec"]["source"]["kustomize"]["images"][0][-40:]
        require(re.fullmatch("[0-9a-f]{40}", commit), "The running version is not clear.")
        if args.action == "people":
            require(args.repo, "Set COURSE_REPO to the Daily Drill checkout.")
            with old_store(args.repo, commit) as (store, _, decode):
                _, decided = keep_people(people_rows(store, decode), HOME / "people", restored_in_scratch)
            print(f"{len(decided)} people copied, restored and compared. The private copy is in {HOME / 'people'}")
            return
        require(not ops.installer.active() and not ops.web.read("pending.json"), "Pause the automatic web updates first.")
        if args.action == "open":
            open_site(Site(ops, config, kube), HOME)
            print("Alpha is open and saves in the shared database. Azure's copy was not changed.")
            return
        require(args.repo, "Set COURSE_REPO to the Daily Drill checkout.")
        with old_store(args.repo, commit) as (store, module, decode):
            if args.action == "move":
                control.wait_ready(kube, 30)
                site = Site(ops, config, kube, control.published()[1])
                require(not (HOME / "journal.json").exists(), "A move was started before. Use undo, or ask for help.")
                site.remember()
                counts = move(site, kube, lambda: records.read(store), module.TABLES, HOME, control.HOME / "backups")
                print("Copied and compared:", counts, "\nAlpha is still closed. Look at it, then run open or undo.")
            else:
                lost = undo(Site(ops, config, kube), kube, HOME,
                            lambda: carry_people_back(kube, store, module, runtime.entity, module.TABLES),
                            lambda: people_rows(store, decode))
                print("Alpha is back on Azure tables." + (" Progress made since the move stays behind in the shared database." if lost else ""))


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        main()
    except (pg.Refused, Exception) as problem:
        sys.exit(f"Stopped ({type(problem).__name__}). Alpha may still be closed. Use undo before trying again.")
