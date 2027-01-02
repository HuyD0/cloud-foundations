# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0", "PyYAML==6.0.3"]
# ///
"""Move Daily Drill's web Alpha from Azure tables into the shared database, and back. A merge never runs this.

people   Copy who was let in or removed, and prove the copy by restoring it. Reads only. Do this first.
move     Close Alpha, copy everything, compare, start it on the new database and test it. Alpha stays closed.
open     Let people in again.
undo     Go back to Azure tables. After `open`, it first carries everything back as it is now, and compares it.
         It stays closed and stops for a person when anything is not exactly as expected. It deletes no database.
         `--looked` answers the few questions that only a person can: they looked, and nobody changed anything by hand.
clear    Delete the shut copy that an undo left behind. Nothing else deletes it.
"""
import argparse
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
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
MOVE = "shared-database/move"  # the label that says which move made it
# No such copy is built yet. Change this only together with the command that makes and restores it.
OFF_THE_MAC = False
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
    back = restored(json.loads(data)["rows"])
    require(sorted(back, key=lambda row: row["path"]) == rows and copying.decisions({"docs": back}) == wanted,
            "The restored copy is different.")
    # Saved only now, and read back, so a copy that was not proved never looks like one that was.
    return pg.write_private(pg.private_folder(folder) / f"people-{now():%Y-%m-%dT%H%M%S}-{uuid.uuid4().hex[:6]}.json", data), wanted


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
    """`admins` is who ran the site before. Someone made one meanwhile would pass any check against today's list."""
    require(site.admins() == admins, "The list of administrators changed. The site stays closed.")
    told = json.loads(site.in_app(WHO_IS_IN))
    wanted = expected_standing(decided)
    for path, d in decided.items():
        if d["key"] in admins:
            wanted[path] = "admin"
    require({path: state for path, (state, _) in told.items()} == wanted, "The app would let in the wrong people. It stays closed.")
    return told


def notes(home):
    """What this move has done so far. `undo` retires the whole folder in one step, so no note can outlive another."""
    return pg.private_folder(Path(home) / "now")


def mine(kube):
    """The database's and login's own numbers. Another one with the same name has other numbers."""
    return pg.sql(kube, f"SELECT (SELECT oid FROM pg_database WHERE datname = '{DB}') || ' ' || (SELECT oid FROM pg_roles WHERE rolname = '{LOGIN}')")


def whole(kube):
    return seen(kube, {})[1]


def seen(kube, columns):
    """The records and their sums from one and the same moment, so nothing can slip in between them."""
    with pg.talk(kube, DB) as t:
        t.run("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return copying.read(t, columns), pg.fingerprint(t)


@contextmanager
def frozen(kube, columns):
    """Nobody can write in the shared database until this ends, not even its administrator by hand."""
    with pg.talk(kube, DB, patient=True) as t:
        t.run("BEGIN; SET LOCAL lock_timeout = '10s'; LOCK TABLE " + ", ".join("drill." + name for name in columns) + " IN SHARE MODE")
        yield lambda: t.run("SELECT 1")  # stops everything when the hold was lost


def left_over(kube):
    return pg.sql(kube, f"SELECT (SELECT count(*) FROM pg_database WHERE datname = '{DB}') + (SELECT count(*) FROM pg_roles WHERE rolname = '{LOGIN}')") != "0"


def move(site, kube, azure, home, backups, step=lambda name: None):
    home, columns = pg.private_folder(home), azure.module.TABLES
    now_ = notes(home)
    decided = saved_people(home / "people")
    require(not (now_ / "journal.json").exists(), "A move was started before. Use undo, or ask for help.")
    # After an earlier undo it can hold the only copy of something. This move must not start, or a later undo would remove it.
    require(not left_over(kube), "The database from an earlier move is still here. Look at it first. Nothing was changed.")
    site.look()
    site.tested()
    saves_there(site, azure)
    admins = site.admins()
    ddl = site.in_app(TABLES)
    require(copying.decisions(azure.read()) == decided, "Someone was let in or removed since that copy. Make a new copy of people.")
    move_id = uuid.uuid4().hex
    pg.write_private(now_ / "journal.json", json.dumps({
        "id": move_id, "choice": site.choice(), "admins": copying.digest(sorted(admins)), "people": copying.digest(decided),
        "open": site.is_open()}).encode())
    site.shut()
    site.stop()
    old = exact(azure.read())
    pg.write_private(now_ / "azure", old.encode())
    password = control.add(kube, DB)
    pg.write_private(now_ / "created", mine(kube).encode())  # cut off before this line, undo leaves the empty database for someone to look at
    counts = copying.copy(kube, DB, LOGIN, ddl, columns, azure.read, step)
    records = copying.contents(kube, DB, columns)
    after = azure.read()
    require(exact(after) == old and copying.form(columns, after) == copying.form(columns, records),
            "Azure changed during the move. Use undo, then start again.")
    require(copying.decisions(records) == decided, "Someone was let in or removed just before the site closed. Use undo, then start again.")
    control.check_apart(kube, {LOGIN: password})  # still shut, so every door must be closed to it
    control.let_in(kube, DB)
    control.check_apart(kube, {LOGIN: password})
    # The app makes its schema if it is missing, and PostgreSQL asks for this right even when it is there.
    pg.sql(kube, f"GRANT CREATE ON DATABASE {DB} TO {LOGIN}")
    site.use_shared(f"postgresql+psycopg://{LOGIN}:{password}@{site.server}:5432/{DB}", move_id)
    site.tested(site.look())
    wanted = copying.form(columns, records)
    require(copying.form(columns, copying.contents(kube, DB, columns)) == wanted, "Starting the app changed its records.")
    same_people(site, decided, admins)
    owner = "trial-" + uuid.uuid4().hex
    site.in_app(TRIAL, "save", owner)
    site.restart()
    site.in_app(TRIAL, "recover", owner)
    records, mark = seen(kube, columns)
    require(copying.form(columns, records) == wanted, "The records changed after a restart.")
    told = same_people(site, decided, admins)
    tested = {"image": site.look(), "records": mark, "people": copying.digest(told), "admins": copying.digest(sorted(admins))}
    copy = control.backup_one(kube, DB, backups, now(), mark)
    os.link(copy, now_ / "verified.dump")  # its own hold on the file, so clearing out old copies cannot remove it
    require(tested["image"] == site.look() and mark == whole(kube), "Something changed during the backup.")
    control.in_use(backups, DB)
    pg.write_private(now_ / "verified.json", json.dumps({"backup": hashlib.sha256(copy.read_bytes()).hexdigest(), **tested}).encode())
    return counts


def exact(records):
    """Every field of every record, the notes about the last saves too."""
    return copying.digest({name: sorted(rows, key=lambda row: json.dumps(row, sort_keys=True)) for name, rows in records.items()})


def azure_is_the_same(home, records):
    require(exact(records) == (notes(home) / "azure").read_text(),
            "Azure changed since the move, perhaps because someone was removed there. Stay closed and compare the two first.")


def saves_there(site, azure):
    require(site.saves_in() == azure.where, "The website saves in another Azure store than the one compared here. Stop and look.")


def own(kube, home):
    """The very database this move made, not another one with the same name."""
    made = notes(home) / "created"
    return made.exists() and left_over(kube) and mine(kube) == made.read_text()


def open_site(site, kube, azure, home, backups):
    now_ = notes(home)
    proof = json.loads((now_ / "verified.json").read_bytes())
    require(not (now_ / "opened").exists(), "Alpha was opened before.")
    site.stays_shut()
    kept = now_ / "verified.dump"
    require(kept.is_file() and hashlib.sha256(kept.read_bytes()).hexdigest() == proof["backup"] and not control.late(backups, [DB]) and DB in control.in_use(backups),
            "There is no good backup from the last 26 hours. Make one first.")
    require(own(kube, home), "This is not the database that was moved. Alpha stays closed.")
    with frozen(kube, azure.module.TABLES) as still:
        require(site.look() == proof["image"]
                and copying.digest(sorted(site.admins())) == proof["admins"]
                and copying.digest(json.loads(site.in_app(WHO_IS_IN))) == proof["people"]
                and whole(kube) == proof["records"],
                "The site, its records or who may enter changed since it was tested. Use undo, then move again.")
        azure_is_the_same(home, azure.read())
        still()
        pg.write_private(now_ / "opened", b"")  # before the first visitor, so an interrupted step still counts as opened
        site.open()


class Azure:
    """The old tables, read whole. Each record comes with its version, so a write can insist on the one that was compared."""

    def __init__(self, store, module, encode, decode, url, prefix="drill"):
        self.store, self.module, self.encode, self.decode, self.where = store, module, encode, decode, (url, prefix)

    def look(self):
        return {(name, item["PartitionKey"], item["RowKey"]): (item, item.metadata["etag"])
                for name in self.module.TABLES for item in self.store._tables[name].list_entities()}

    def rows(self, seen):
        found = {name: [] for name in self.module.TABLES}
        for (name, *_), (item, _) in seen.items():
            found[name].append(self.decode(name, item))
        return found

    def read(self):
        return self.rows(self.look())

    def places(self, records):
        found = {}
        for name, rows in records.items():
            for row in rows:
                item = self.encode(self.module, name, row)
                at = (name, item["PartitionKey"], item["RowKey"])
                require(at not in found, "Two records would share one place in Azure.")
                found[at] = item
        return found

    def write(self, at, item, version):
        """Only if nobody touched it since it was compared. Otherwise Azure refuses, and everything stops."""
        from azure.core import MatchConditions
        table, same = self.store._tables[at[0]], {"etag": version, "match_condition": MatchConditions.IfNotModified}
        if version is None:
            table.create_entity(item)
        elif item is None:
            table.delete_entity(at[1], at[2], **same)
        else:
            table.update_entity(item, mode="replace", **same)


def still_as_closed(kube, home, looked=False):
    """The shared database as it was when Alpha closed. Its sums are noted before anything else is read from it."""
    now_ = notes(home)
    if not (now_ / "closed").exists():
        require(looked or not (now_ / "closing").exists(), "Undo was cut off before it could note what the shared database holds. "
                "A person must look whether anyone changed it since. If not, run undo again with LOOKED=yes.")
        if not (now_ / "closing").exists():
            pg.write_private(now_ / "closing", b"")
        pg.write_private(now_ / "closed", whole(kube).encode())
    require(whole(kube) == (now_ / "closed").read_text(), "The shared database changed while Alpha was closed. Stay closed and look.")


def planned(kube, azure, home, found):
    """Both copies, saved once, from the very reads that were compared. Every later try works from this file."""
    old = azure.rows(found)
    azure_is_the_same(home, old)
    new, mark = seen(kube, azure.module.TABLES)
    require(mark == (notes(home) / "closed").read_text(), "The shared database changed while Alpha was closed. Stay closed and look.")
    receipts = {(row["owner"], row["path"]): row["saves"] for row in old["docs"] if "saves" in row}
    for row in new["docs"]:  # Azure's notes about the last saves, which stop one from counting twice, stay with their document
        if (row["owner"], row["path"]) in receipts:
            row["saves"] = receipts[row["owner"], row["path"]]
    azure.places(new)  # a record that Azure cannot hold stops this before anything is written
    return {"old": old, "new": new, "versions": [[*at, version] for at, (_, version) in sorted(found.items())]}


def carry_back(kube, azure, home, write=True, looked=False):
    """Everything as it is now: new progress, changed lists, deletions, and who or what was let in or removed.

    The changes go in one fixed order, and each is noted before it is sent and after Azure confirmed it. So after an
    interruption every record but one has exactly one right state. Any other picture means that someone else wrote or
    deleted something, and a person must look.
    """
    path, progress = notes(home) / "going-back.json", notes(home) / "progress"
    found = azure.look()
    if not path.exists():
        pg.write_private(path, json.dumps(planned(kube, azure, home, found), allow_nan=False).encode())
    plan = json.loads(path.read_bytes())
    old, new = azure.places(plan["old"]), azure.places(plan["new"])
    versions = {tuple(at): version for *at, version in plan["versions"]}
    order = sorted(at for at in old | new if old.get(at) != new.get(at))
    sent, done = json.loads(progress.read_bytes()) if progress.exists() else (0, 0)
    now_there = {at: item for at, (item, _) in found.items()}
    if sent > done:  # cut off around this one write: did Azure get it?
        at = order[done]
        if now_there.get(at) == new.get(at):
            done += 1
        elif at in old:
            require(at in found and found[at][1] == versions[at],  # else it was written, and then someone put the old one back
                    "Azure was changed by someone else while Alpha was closed. Stay closed and compare the two first.")
        else:
            require(at in found or looked, "Undo was cut off while it added one record to Azure, and that record is not there. Either it "
                    "never arrived, or someone deleted it. A person must look. If nobody deleted anything, run undo again with LOOKED=yes.")
    expected = {**old, **{at: new.get(at) for at in order[:done]}}
    require(now_there == {at: item for at, item in expected.items() if item is not None},
            "Azure was changed by someone else while Alpha was closed. Stay closed and compare the two first.")
    require(write or done == len(order), "Azure does not hold everything yet. Alpha stays closed.")

    def note(*numbers):
        pg.replace_private(progress, json.dumps(numbers).encode())
    for number, at in enumerate(order[done:], done + 1):
        note(number, number - 1)
        azure.write(at, new.get(at), found[at][1] if at in found else None)
        note(number, number)
    if sent != done and done == len(order):
        note(done, done)
    require({at: item for at, (item, _) in azure.look().items()} == new, "Azure does not hold the same records. Alpha stays closed.")


def never_used(azure, home, journal, looked):
    """Nobody was let in, so Azure is the only truth. Returns what it holds, once that is what it held when Alpha closed."""
    rows = azure.read()
    recorded = notes(home) / "azure"
    same = exact(rows) == recorded.read_text() if recorded.exists() else copying.digest(copying.decisions(rows)) == journal["people"]
    require(same or looked, "Azure is not as it was when Alpha closed. Someone may have been let in or removed there. A person must look. "
            "If Azure is right as it is now, run undo again with LOOKED=yes.")
    return exact(rows)


def undo(site, kube, azure, home, backups, looked=False):
    """Back to Azure. What was saved since goes along, which is only needed once people have been let in.

    No part is skipped because a note says it was done. Each try closes the site and compares everything again. The one
    exception is a site that is already open on Azure: people may have saved there since, so nothing is compared or copied.
    `looked` is a person's answer, never a way past a difference that is certain.
    """
    now_ = notes(home)
    journal = json.loads((now_ / "journal.json").read_bytes())
    opened = (now_ / "opened").exists()

    def start():
        """The website on Azure, still closed: the tested version, the same administrators, the same store."""
        site.use_tables(journal["choice"], journal["id"])
        site.tested(site.look())
        saves_there(site, azure)
        listed = copying.digest(sorted(site.admins()))
        if opened and not (now_ / "admins").exists():
            pg.write_private(now_ / "admins", listed.encode())  # a person confirmed the list in the settings
        require(listed == ((now_ / "admins").read_text() if opened else journal["admins"]),
                "The list of administrators changed. Put it back, or agree on it first. Alpha stays closed.")

    def let_people_in():
        if not (now_ / "opening").exists():
            pg.write_private(now_ / "opening", b"")  # from here on, someone may be saving in Azure again
        if opened or journal["open"]:  # a site that was closed before the move stays closed
            site.open()

    if not ((now_ / "opening").exists() and site.open_on_tables()):
        site.tested()
        # Once people are in, the list may have been changed on purpose, so the running site's own list counts.
        if opened and not (now_ / "admins").exists():
            try:
                running = copying.digest(sorted(site.admins()))
            except Exception:
                require(looked, "The website is down, so it cannot say who its administrators are. A person must check the list in its "
                        "settings. If it is right, run undo again with LOOKED=yes.")
            else:
                pg.write_private(now_ / "admins", running.encode())
        site.shut()
        site.stop()
        if opened:
            require(own(kube, home), "This is not the database that was moved. Nothing was copied to Azure. Alpha stays closed.")
            with frozen(kube, azure.module.TABLES) as still:
                still_as_closed(kube, home, looked)
                carry_back(kube, azure, home, looked=looked)
                start()
                carry_back(kube, azure, home, write=False)  # starting the site changed nothing, and neither did anyone else
                still_as_closed(kube, home)
                still()
                let_people_in()
        else:
            if (now_ / "verified.json").exists():
                try:
                    same = own(kube, home) and whole(kube) == json.loads((now_ / "verified.json").read_bytes())["records"]
                except (pg.Refused, OSError, subprocess.SubprocessError):
                    same = True  # a broken server must not keep Azure closed. Its disk is kept, whatever it holds
                require(same, "The shared database is not as it was tested. Stay closed and look.")
            before = never_used(azure, home, journal, looked)
            start()
            require(exact(azure.read()) == before, "Azure changed while the website started. Alpha stays closed.")
            let_people_in()
    # Azure is in use again. If the database server is what broke, this can wait for a second try.
    if own(kube, home):
        control.shut_out(kube, DB)
        pg.replace_private(now_ / "left", whole(kube).encode())
    control.in_use(backups, DB, False)
    now_.rename(Path(home) / f"undone-{now():%Y-%m-%dT%H%M%S}-{uuid.uuid4().hex[:6]}")
    pg.settle(home)
    return opened


def clear(kube, home):
    """The only thing here that deletes a database: the shut one from the last move that was undone, unchanged since."""
    require(not (notes(home) / "journal.json").exists(), "A move is still under way.")
    undone = sorted(Path(home).glob("undone-*"))
    require(undone and (undone[-1] / "created").exists() and (undone[-1] / "left").exists() and left_over(kube),
            "This is not the database that the last undo left behind. Nothing was deleted.")
    database, login = (undone[-1] / "created").read_text().split()
    half = pg.sql(kube, f"SELECT NOT EXISTS (SELECT FROM pg_database WHERE datname = '{DB}') AND oid = {int(login)} FROM pg_roles WHERE rolname = '{LOGIN}'")
    if half != "t":  # else an earlier clear was cut off between its two steps
        require(mine(kube) == f"{database} {login}", "This is not the database that the last undo left behind. Nothing was deleted.")
        require(pg.sql(kube, f"SELECT has_database_privilege('{LOGIN}', '{DB}', 'CONNECT')") == "f"
                and pg.sql(kube, f"SELECT count(*) FROM pg_stat_activity WHERE datname = '{DB}'") == "0", "That database is still in use.")
        require(whole(kube) == (undone[-1] / "left").read_text(), "Someone changed that database after the undo. Nothing was deleted. Look at it first.")
        pg.sql(kube, f"DROP DATABASE {DB}")
    pg.sql(kube, f"DROP ROLE {LOGIN}")


def names():
    """The one shared way out: asking the cluster for a name."""
    import yaml
    rules = yaml.safe_load_all((HERE.parent / "course/foundation.yaml").read_text())
    return next(r["spec"]["egress"] for r in rules if (r["kind"], r["metadata"]["name"]) == ("NetworkPolicy", "names"))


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
        """As the running website has it, not as the settings say it will be after the next start."""
        return {who.strip() for who in self.ops.k("exec", "deploy/course", "-c", "course", "--", "printenv", "DRILL_ADMINS").decode().lower().split(",")}

    def app(self):
        return self.ops.get("application", self.ops.NS)

    def choose(self, spec, stopped=False):
        current = self.app()
        if current["spec"] != spec:
            self.ops.change("application", current, [{"op": "replace", "path": "/spec", "value": spec}])
        self.ops.wait(spec, stopped=stopped)

    def rule(self, egress=None, people=None):
        """Who may come in, and the one place the app may save. Any other rule stops this. With nothing to set, it only looks."""
        rules = json.loads(self.ops.k("get", "networkpolicy", "-o", "json"))["items"]
        pods = json.loads(self.ops.k("get", "pods", "-l", "app=course", "-o", "json"))["items"]
        labels = [self.ops.get("deploy", "course")["spec"]["template"]["metadata"]["labels"], *(p["metadata"]["labels"] for p in pods)]
        for other in rules:  # rules add up, so another one could let people in, or let the site save elsewhere
            chosen = other["spec"]["podSelector"]
            fits = chosen.get("matchExpressions") or any(all(one.get(k) == v for k, v in chosen.get("matchLabels", {}).items()) for one in labels)
            require(other["metadata"]["name"] == "course" or not fits or not other["spec"].get("ingress")
                    and other["spec"].get("egress") in (None, [], names()), "Another rule opens a way in or out of the site.")
        rule, = [r for r in rules if r["metadata"]["name"] == "course"]
        spec = rule["spec"]
        require(spec["podSelector"] == {"matchLabels": {"app": "course"}} and set(spec["policyTypes"]) == {"Ingress", "Egress"},
                "The network rule does not cover the site.")
        require(spec.get("ingress", []) in ([], self.ops.LOGIN) and spec["egress"] in ([self.ops.ROUTE], [TO_SHARED]),
                "The network rules are not the ones expected.")
        if people is None:
            return bool(spec.get("ingress"))
        self.ops.change("networkpolicy", rule, [
            {"op": "add", "path": "/spec/ingress", "value": self.ops.LOGIN if people else []},
            {"op": "replace", "path": "/spec/egress", "value": [egress or spec["egress"][0]]}])

    def shut(self):
        self.rule(None, False)
        self.stays_shut()

    def stays_shut(self):
        require(not self.rule(), "The site is not closed.")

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

    def choice(self):
        """Exactly how Alpha is set up before the move, kept in the journal so undo can put it back."""
        spec = self.app()["spec"]
        require(spec["source"]["path"] == self.ops.web.TABLES_PATH and "replicas" not in spec["source"]["kustomize"]
                and not self.pins[True].exists(), "Alpha is not running on Azure tables.")
        require(not self.kube.get("secret", SECRET, ns=self.ops.NS), "A password for the shared database is already here. Look at it first.")
        return {"spec": spec, "pin": json.loads(self.pins[False].read_bytes())}

    def pin(self, shared, value):
        """The release job reads the one private choice, and does nothing while there are two. So the new one is written first."""
        pg.replace_private(self.pins[shared], json.dumps(value).encode())
        self.pins[not shared].unlink(missing_ok=True)

    def open_on_tables(self):
        spec = self.app()["spec"]
        return bool(self.rule()) and spec["source"]["path"] == self.ops.web.TABLES_PATH and "replicas" not in spec["source"]["kustomize"]

    def is_open(self):
        return self.rule()

    def saves_in(self):
        """The running website's own settings, as its store reads them."""
        return tuple(self.ops.k("exec", "deploy/course", "-c", "course", "--", "printenv", name).decode().strip()
                     for name in ("DRILL_DATABASE_URL", "DRILL_TABLES_PREFIX"))

    def tested(self, running=None):
        """The website must be the one in the release job's receipt. The receipt itself is never changed here: after a change
        of storage, Beta waits for a new build (local/course/RELEASES.md)."""
        after = self.ops.web.read(self.ops.NS + ".json").get("after") or {}
        image, = self.app()["spec"]["source"]["kustomize"]["images"]
        require(after.get("commit") and image == self.ops.web.OVERRIDE + self.ops.web.IMAGE + after["commit"]
                and (running is None or all(running[key] == after[key] for key in ("commit", "digest"))),
                "The website is not the version that was tested and released. Look at the releases first.")

    def use_shared(self, url, move_id):
        old = self.app()["spec"]
        require(old["source"]["path"] == self.ops.web.TABLES_PATH, "Alpha is not on Azure tables.")
        new = deepcopy(old)
        new["source"].update(path=self.ops.web.SHARED_PATH, targetRevision=self.revision)
        new["source"]["kustomize"].pop("replicas", None)
        new["syncPolicy"]["automated"]["prune"] = True  # the route to Azure is only for the other choice
        self.kube.create({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": SECRET, "namespace": self.ops.NS, "labels": {MOVE: move_id}},
                          "immutable": True, "stringData": {"database": url}}, ns=self.ops.NS)
        self.rule(TO_SHARED, False)
        self.ops.controller()
        self.pin(True, {"revision": self.revision, "support": json.loads(self.pins[False].read_bytes())["support"]})
        self.choose(new)
        self.ops.web.health(self.ops.NS)

    def use_tables(self, before, move_id):
        spec = deepcopy(before["spec"])
        self.rule(self.ops.ROUTE, False)
        # The job may have put a newer, tested website on since. Keep that one.
        spec["source"]["kustomize"]["images"] = self.app()["spec"]["source"]["kustomize"]["images"]
        self.pin(False, before["pin"])
        self.choose(spec)
        self.kube.run("delete", "secret", "-l", f"{MOVE}={move_id}", ns=self.ops.NS)  # only the one this move made
        self.ops.web.health(self.ops.NS)


@contextmanager
def old_store(repo, commit):
    import records
    import runtime
    with records.adapter(repo, commit) as module:
        url = records.live_url(fresh=False)
        store = module.TableStore(url, prefix="drill")
        try:
            yield Azure(store, module, runtime.entity, lambda name, entry: runtime.decode_entity(module, name, entry), url)
        finally:
            store.service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["people", "move", "open", "undo", "clear"])
    parser.add_argument("--repo", type=Path, help="A checkout of Daily Drill that has the running version")
    parser.add_argument("--owner-approved", action="store_true")
    parser.add_argument("--looked", action="store_true", help="Only after undo asked: a person looked, and nobody changed anything by hand")
    args = parser.parse_args()
    require(args.owner_approved, "Ask the owner first, then add APPROVED=yes. Reading Azure costs a little, and a move closes the site.")
    require(not args.looked or args.action == "undo", "LOOKED=yes is only for undo.")
    require(args.action != "move" or OFF_THE_MAC, "Alpha holds names, emails and shopping lists. It may not move until an encrypted copy "
            "off this Mac's own disk exists and was restored.")
    import cutover as ops
    with pg.this_mac() as kube, (pg.private_folder(control.HOME) / "lock").open("a") as lock, \
            (ops.web.BASE / "controller.lock").open("a") as releases:
        for one in (lock, releases):
            fcntl.flock(one, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.environ["KUBECONFIG"] = kube.command[2]
        if args.action == "clear":
            clear(kube, HOME)
            print("The copy left by the last undo is deleted.")
            return
        config = ops.web.read("config.json")
        commit = ops.web.selected(ops.NS, config)[1] if args.action != "undo" else ops.get("application", ops.NS)["spec"]["source"]["kustomize"]["images"][0][-40:]
        require(re.fullmatch("[0-9a-f]{40}", commit), "The running version is not clear.")
        if args.action == "people":
            require(args.repo, "Set COURSE_REPO to the Daily Drill checkout.")
            with old_store(args.repo, commit) as azure:
                _, decided = keep_people(people_rows(azure.store, azure.decode), HOME / "people", restored_in_scratch)
            print(f"{len(decided)} people copied, restored and compared. The private copy is in {HOME / 'people'}")
            return
        require(not ops.installer.active() and not ops.web.read("pending.json"), "Pause the automatic web updates first.")
        require(args.repo, "Set COURSE_REPO to the Daily Drill checkout.")
        with old_store(args.repo, commit) as azure:
            if args.action == "move":
                control.wait_ready(kube, 30)
                site = Site(ops, config, kube, control.published()[1])
                counts = move(site, kube, azure, HOME, control.HOME / "backups")
                print("Copied and compared:", counts, "\nAlpha is still closed. Look at it, then run open or undo.")
            elif args.action == "open":
                open_site(Site(ops, config, kube), kube, azure, HOME, control.HOME / "backups")
                print("Alpha is open and saves in the shared database. Azure's copy was not changed.")
            else:
                undo(Site(ops, config, kube), kube, azure, HOME, control.HOME / "backups", args.looked)
                print("Alpha is back on Azure tables, with everything saved since. The shared database keeps its copy, shut.")


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        main()
    except (pg.Refused, Exception) as problem:
        sys.exit(f"Stopped ({type(problem).__name__}). Alpha may still be closed. Use undo before trying again.")
