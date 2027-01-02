# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0", "PyYAML==6.0.3"]
# ///
"""Move Daily Drill's web Alpha from Azure tables into the shared database, and back. A merge never runs this.

people   Copy who was let in or removed, and prove the copy by restoring it. Reads only. Do this first.
move     Close Alpha, copy everything, compare, start it on the new database and test it. Alpha stays closed.
open     Let people in again.
undo     Go back to Azure tables. After `open`, it first carries everything back as it is now, and compares it.
         It goes straight through once. If that was cut off, or anything is not as expected, Alpha stays closed. Undo
         then says what it found and prints a code. It goes on only with `--agreed CODE`, and only from that exact state.
clear    Delete the shut copy that an undo left behind. Nothing else deletes it.
"""
import argparse
import base64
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
LOGIN, = control.APPS[DB]
SECRET = "course-shared-database"
MOVE = "shared-database/move"  # the label that says which move made it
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
        if columns:
            there = json.loads(t.run("SELECT coalesce(json_object_agg(n.nspname || '.' || c.relname, (SELECT json_agg(attname ORDER BY attname) FROM pg_attribute "
                                     "WHERE attrelid = c.oid AND attnum > 0 AND NOT attisdropped)), '{}') FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                                     "WHERE c.relkind IN ('r', 'p', 'm', 'f') AND n.nspname !~ '^pg_|^information_schema$'"))
            known = {"drill." + name: sorted(kinds) for name, kinds in columns.items()}
            if any(not set(kinds) <= set(there.get(name, [])) for name, kinds in known.items()):
                raise pg.Refused("A table or column of the shared database is gone.")
            require(there == known,
                    "The shared database has a table or column that this does not know, so it would be left behind. Stop here.")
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
    site.tested(site.look())
    saves_there(site, azure)
    admins = site.admins()
    ddl = site.in_app(TABLES)
    require(copying.decisions(azure.read()) == decided, "Someone was let in or removed since that copy. Make a new copy of people.")
    move_id = uuid.uuid4().hex
    pg.write_private(now_ / "journal.json", json.dumps({
        "id": move_id, "choice": site.choice(), "where": copying.digest(azure.where), "admins": copying.digest(sorted(admins)), "people": copying.digest(decided),
        "open": site.is_open()}).encode())
    site.shut()
    site.stop()
    old = exact(azure.read())
    pg.write_private(now_ / "azure", old.encode())
    password = control.add(kube, DB)[LOGIN]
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
    image = site.look()
    site.tested(image)
    tested = {"at": now().isoformat(), "image": image, "records": mark, "people": copying.digest(told), "admins": copying.digest(sorted(admins))}
    copy = control.backup_one(kube, DB, backups, now(), mark)
    os.link(copy, now_ / "verified.dump")  # its own hold on the file, so clearing out old copies cannot remove it
    require(tested["image"] == site.look() and mark == whole(kube), "Something changed during the backup.")
    control.in_use(backups, DB)
    pg.write_private(now_ / "verified.json", json.dumps({"backup": hashlib.sha256(copy.read_bytes()).hexdigest(), **tested}).encode())
    return counts


def exact(records):
    """Every field of every record, the notes about the last saves too."""
    return copying.digest({name: sorted(rows, key=lambda row: json.dumps(row, sort_keys=True)) for name, rows in records.items()})


def as_it_was(home, records):
    recorded = notes(home) / "azure"
    return recorded.exists() and exact(records) == recorded.read_text()


def azure_is_the_same(home, records):
    require(as_it_was(home, records),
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
    require(kept.is_file() and hashlib.sha256(kept.read_bytes()).hexdigest() == proof["backup"] and DB in control.in_use(backups)
            and timedelta(0) <= now() - datetime.fromisoformat(proof["at"]) < timedelta(hours=26),
            "The tested backup is gone or more than 26 hours old. Use undo, then move again.")
    require(own(kube, home), "This is not the database that was moved. Alpha stays closed.")
    with frozen(kube, azure.module.TABLES) as still:
        site.tested(site.look())
        require(site.look() == proof["image"]
                and copying.digest(sorted(site.admins())) == proof["admins"]
                and copying.digest(json.loads(site.in_app(WHO_IS_IN))) == proof["people"]
                and whole(kube) == proof["records"],
                "The site, its records or who may enter changed since it was tested. Use undo, then move again.")
        azure_is_the_same(home, azure.read())
        still()
        pg.write_private(now_ / "opened", b"")  # before the first visitor, so an interrupted step still counts as opened
        site.open(TO_SHARED)
        pg.write_private(now_ / "was-open", b"")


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


def with_receipts(new, old):
    """Azure's notes about the last saves, which stop one from counting twice, stay with their document."""
    notes_ = {(row["owner"], row["path"]): row["saves"] for row in old["docs"] if "saves" in row}
    return {**new, "docs": [{**row, **({"saves": notes_[at]} if (at := (row["owner"], row["path"])) in notes_ else {})} for row in new["docs"]]}


ACCESS = ("/people/", "/shopping-requests/")
OUT = ("removed", "revoked", "declined")


def access(records):
    """The records that say who may enter."""
    return {row["path"]: row for row in records["docs"] if row["owner"] == "local" and row["path"].startswith(ACCESS)}


def nobody_in(records, other):
    """Everyone who had access in either store is out, until an administrator lets them in again. Other records stay."""
    def out(row):
        said, at = json.loads(row["body"]), now().timestamp()
        if said.get("state") in OUT:
            return row
        people = row["path"].startswith(ACCESS[0])
        return {**row, "body": json.dumps({**said, **({"state": "removed", "out": at} if people else {"state": "revoked", "decided": at})})}
    people = {**access(other), **access(records)}
    return {**records, "docs": [row for row in records["docs"] if row["owner"] != "local" or row["path"] not in people] + [out(row) for row in people.values()]}


def that_fit(azure, new):
    """Azure holds less in one record than PostgreSQL. A bigger one cannot go back, and must not keep the site closed for good."""
    def fits(row):
        try:
            return bool(azure.encode(azure.module, "docs", row))
        except ValueError:
            require(not access({"docs": [row]}), "A record of who may enter cannot go back. Look at it first.")
            return False
    docs = [row for row in new["docs"] if fits(row)]
    return {**new, "docs": docs}, len(new["docs"]) - len(docs)


def steps_to(azure, found, new):
    """What must change in Azure, in words only Azure's own code makes, so 1 and 1.0 and true are never the same."""
    def text(item):
        return None if item is None else json.dumps(item, sort_keys=True, default=lambda data: data.hex())
    wanted = azure.places(new)  # a record that Azure cannot hold stops this before anything is written
    return [(at, wanted.get(at), found[at][1] if at in found else None) for at in sorted(found.keys() | wanted.keys())
            if text(wanted.get(at)) != text(found[at][0] if at in found else None)]


def how_many(records):
    states = [d["state"] for d in copying.decisions(records).values()]
    return f"{sum(map(len, records.values()))} records, {states.count('approved')} people let in, {states.count('removed')} removed"


def agree(doubts, state, agreed):
    """With a doubt, only a person can go on, and only from exactly the state that was described to them.

    `state` holds everything a doubt can come from, so a new doubt always means a new code."""
    if doubts:
        code = copying.digest(state)[:12]
        require(agreed == code, "Alpha is closed and stays closed. Nothing was changed in Azure by this try.\n- " + "\n- ".join(doubts)
                + f"\nA person must look first. To go on from exactly this state: AGREED={code}")
        print("Going on from the agreed state.")


def undo(site, kube, azure, home, backups, agreed=None):
    """Back to Azure, straight through, once.

    Once people were let in, the shared database is the only truth, and nothing here changes it. Azure is then an older
    copy that is made the same again. Before that, Azure is the only truth, and nothing here changes it.
    A try that was cut off is never picked up by itself: the next one looks at both again and asks a person.
    If someone changed either by hand, or a try was cut off after it began to write, nobody is let in but the administrators.
    """
    now_, columns = notes(home), azure.module.TABLES
    journal = json.loads((now_ / "journal.json").read_bytes())
    require(copying.digest(azure.where) == journal["where"], "This is not the Azure store that Alpha came from. Nothing was read or changed.")
    opened = (now_ / "opened").exists()

    outcome = opened

    def finish():
        # Azure is in use again. If the database server is what broke, this can wait for a second try.
        try:
            if own(kube, home):
                control.shut_out(kube, DB)
                if not (now_ / "left").exists():
                    pg.write_private(now_ / "left", whole(kube).encode())
        except (pg.Refused, OSError, subprocess.SubprocessError):
            if not (now_ / "lost").exists():
                raise
        control.in_use(backups, DB, False)
        now_.rename(Path(home) / f"undone-{now():%Y-%m-%dT%H%M%S}-{uuid.uuid4().hex[:6]}")
        pg.settle(home)
        return outcome

    for word in ("reset", "lost"):
        if (now_ / word).exists():
            outcome = word
    maybe_used = (now_ / "opening").exists()  # people may have saved in Azure since, so it is never written again
    if maybe_used and site.open_on_tables():
        return finish()
    site.known(journal["choice"])
    site.tested()
    doubts = ["An earlier undo was cut off."] if (now_ / "trying").exists() else []
    try:
        admins = site.admins()
    except Exception:  # down, or stopped by an earlier try
        admins = site.listed()
        if opened:  # before that, the list from before the move is there to compare with
            doubts.append(f"The website is not running, so its settings had to say who its {len(admins)} administrator(s) are.")
    admins = copying.digest(sorted(admins))
    if not (now_ / "trying").exists():
        pg.write_private(now_ / "trying", json.dumps({"open": site.is_open(), "admins": admins}).encode())  # before anything closes
    elif admins != json.loads((now_ / "trying").read_bytes())["admins"]:
        doubts.append("The list of administrators changed since the earlier try. Check that everyone on it should be one.")
    reopen = journal["open"] or (now_ / "was-open").exists() or json.loads((now_ / "trying").read_bytes())["open"]
    if not opened and admins != journal["admins"]:
        doubts.append("The list of administrators is not the one from before the move.")
    site.shut()
    site.stop()

    def start(target):
        """The website on Azure, still closed: the tested version, the same administrators, the same store and records."""
        site.use_tables(journal["choice"], journal["id"])
        site.tested(site.look())
        saves_there(site, azure)
        require(copying.digest(sorted(site.admins())) == admins, "The list of administrators changed just now. Alpha stays closed.")
        require(exact(azure.read()) == target, "Azure changed while the website started. Alpha stays closed.")

    def let_people_in():
        if not maybe_used:
            pg.write_private(now_ / "opening", b"")  # from here on, someone may be saving in Azure again
        if reopen:
            site.open(site.ops.ROUTE)

    if maybe_used or not opened:
        rows, shared = azure.read(), None
        if maybe_used:
            doubts.append("Alpha may have been open on Azure for a moment, so Azure is the newest. It opens as it is: " + how_many(rows) + ".")
        else:
            if not as_it_was(home, rows) and ((now_ / "azure").exists() or copying.digest(copying.decisions(rows)) != journal["people"]):
                doubts.append("Azure is not as it was when Alpha closed. It opens as it is: " + how_many(rows) + ".")
            try:
                shared = whole(kube) if own(kube, home) else None
                if (now_ / "verified.json").exists() and shared != json.loads((now_ / "verified.json").read_bytes())["records"]:
                    doubts.append("Someone changed the shared database, although nobody was let in. That is not carried back. The copy is kept.")
            except (pg.Refused, OSError, subprocess.SubprocessError):
                shared = "silent"
                doubts.append("The shared database does not answer. Nobody was let in there, so Azure has everything.")
        agree(doubts, [journal["id"], maybe_used, exact(rows), shared, admins], agreed)
        start(exact(rows))
        let_people_in()
        return finish()

    def keep(old):
        """Azure's records as they are before this try changes any. They stay in this folder."""
        first = now_ / "azure-before.json"
        later = now_ / f"azure-before-{now():%Y-%m-%dT%H%M%S}-{uuid.uuid4().hex[:6]}.json"
        pg.write_private(later if first.exists() else first, json.dumps(old, allow_nan=False).encode())

    try:
        ours = own(kube, home) and bool(seen(kube, columns))
    except (pg.Refused, OSError, subprocess.SubprocessError):
        ours = False
    if not ours:
        found = azure.look()
        old = azure.rows(found)
        doubts.append("The shared database cannot be read, or it is not the one that was moved. If it is only stopped or busy, put that right and run undo again.")
        doubts.append(f"Going on uses Azure's older copy: {how_many(old)}. Nothing saved since the move is in it. Nobody knows who was removed since, "
                      "so everyone but the administrators loses access and must be let in again. Someone who came first after the move is not known at all.")
        agree(doubts, [journal["id"], "lost", exact(old), admins], agreed)
        keep(old)
        (now_ / "lost").touch(mode=0o600)
        outcome = "lost"
        new = nobody_in(old, old)
        for step in steps_to(azure, found, new):
            azure.write(*step)
        start(exact(new))
        let_people_in()
        return finish()

    (now_ / "lost").unlink(missing_ok=True)  # it was only stopped
    with frozen(kube, columns) as still:
        new, mark = seen(kube, columns)
        # PostgreSQL writes 2.0 as 2. Azure's own code makes it 2.0 again, and so must this, or the two never compare the same.
        new = {name: [{**row, **{key: float(row[key]) for key, kind in columns[name].items() if kind == "number"}} for row in rows]
               for name, rows in new.items()}
        found = azure.look()
        old = azure.rows(found)
        reset = (now_ / "reset").exists()
        if not (now_ / "closed").exists():
            pg.write_private(now_ / "closed", mark.encode())
        elif mark != (now_ / "closed").read_text():
            reset = True
            doubts.append("The shared database changed since an earlier try, while Alpha was closed.")
        before = now_ / "azure-before.json"
        if before.exists():
            new = with_receipts(new, json.loads(before.read_bytes()))
            reset = True  # an earlier try may have changed Azure, so its records no longer tell what was done by hand
        else:
            new = with_receipts(new, old)
            if not as_it_was(home, old):
                reset = True
                doubts.append("Azure changed since the move, perhaps by hand. Those changes would be lost.")
        if reset:
            doubts.append("It is not certain who was removed. So everyone but the administrators loses access and must be let in again.")
        new, too_big = that_fit(azure, new)
        if too_big:
            doubts.append(f"{too_big} documents are too big for Azure. They are left out there, and stay in the shared database's copy.")
        steps = steps_to(azure, found, new)
        if doubts:
            doubts.append(f"Going on makes Azure the same as the shared database: {how_many(new)}. Azure now: {how_many(old)}. "
                          f"{sum(version is None for *_, version in steps)} to add, {sum(item is None for _, item, _ in steps)} to delete, "
                          f"{sum(item is not None and version is not None for _, item, version in steps)} to replace.")
        agree(doubts, [journal["id"], exact(old), exact(new), mark, reset, admins], agreed)
        if reset:
            (now_ / "reset").touch(mode=0o600)  # first, so a later try cannot forget it
            outcome = "reset"
            new = nobody_in(new, old)
            steps = steps_to(azure, found, new)
        keep(old)
        for step in steps:
            azure.write(*step)
        require(exact(azure.read()) == exact(new), "Azure does not hold the same records. Alpha stays closed.")
        start(exact(new))
        still()
        require(whole(kube) == mark, "The shared database changed just now. Alpha stays closed.")
        pg.replace_private(now_ / "left", mark.encode())
        let_people_in()
    return finish()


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
        pg.sql(kube, f"ALTER DATABASE {DB} ALLOW_CONNECTIONS true")  # an earlier clear may have stopped after the next lines
        with pg.talk(kube, DB) as last:
            last.run("SELECT 1")
            pg.sql(kube, f"ALTER DATABASE {DB} ALLOW_CONNECTIONS false")  # from here on nobody can enter, not even the administrator
            require(pg.sql(kube, f"SELECT count(*) FROM pg_stat_activity WHERE datname = '{DB}'") == "1", "Someone else is in that database. Nothing was deleted.")
            same = pg.fingerprint(last) == (undone[-1] / "left").read_text()
        require(same, "Someone changed that database after the undo. Nothing was deleted. Look at it first.")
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
        """As the running website has it, not as the settings say it will be after the next start. A stopped one is no reason to wait a minute."""
        return {who.strip() for who in self.ops.k("exec", "--pod-running-timeout=5s", "deploy/course", "-c", "course", "--", "printenv", "DRILL_ADMINS").decode().lower().split(",")}

    def app(self):
        return self.ops.get("application", self.ops.NS)

    def choose(self, spec, stopped=False):
        current = self.app()
        if current["spec"] != spec:
            self.ops.change("application", current, [{"op": "replace", "path": "/spec", "value": spec}])
        self.ops.wait(spec, stopped=stopped)

    def rule(self, egress=None, people=None, only=None):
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
        require(only is None or spec["egress"] == [only], "The network rule leads to the other store. The site stays closed.")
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

    def open(self, route):
        """Only with the one way out that belongs to the store that was just compared."""
        self.rule(None, True, only=route)

    PAUSED = [{"name": "course", "count": 0}]

    def paused(self, spec):
        spec = deepcopy(spec)
        spec["source"]["kustomize"]["replicas"] = self.PAUSED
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
        app = self.app()
        spec = app["spec"]
        require(spec["source"]["path"] == self.ops.web.TABLES_PATH and "replicas" not in spec["source"]["kustomize"]
                and not self.pins[True].exists(), "Alpha is not running on Azure tables.")
        require(not self.kube.get("secret", SECRET, ns=self.ops.NS), "A password for the shared database is already here. Look at it first.")
        return {"uid": app["metadata"]["uid"], "spec": spec, "shared": self.shared(spec), "pin": json.loads(self.pins[False].read_bytes())}

    def shared(self, spec):
        new = deepcopy(spec)
        new["source"].update(path=self.ops.web.SHARED_PATH, targetRevision=self.revision)
        new["source"]["kustomize"].pop("replicas", None)
        new["syncPolicy"]["automated"]["prune"] = True  # the route to Azure is only for the other choice
        return new

    def pin(self, shared, value):
        """The release job reads the one private choice, and does nothing while there are two. So the new one is written first."""
        pg.replace_private(self.pins[shared], json.dumps(value).encode())
        self.pins[not shared].unlink(missing_ok=True)

    def open_on_tables(self):
        spec = self.app()["spec"]
        return bool(self.rule()) and spec["source"]["path"] == self.ops.web.TABLES_PATH and "replicas" not in spec["source"]["kustomize"]

    def listed(self):
        """Who the administrators will be, as the settings say, for when no website runs that could tell."""
        secret = json.loads(self.ops.k("get", "secret", "course-runtime", "-o", "json"))["data"]["admins"]
        return {who.strip() for who in base64.b64decode(secret).decode().lower().split(",")}

    def known(self, choice):
        """Argo CD must run this very app in one of the ways this move itself chose. Only the image may be newer."""
        def plain(spec):
            spec = deepcopy(spec)
            for name in ("images", "replicas"):
                spec["source"]["kustomize"].pop(name, None)
            return spec
        app = self.app()
        require(app["metadata"]["uid"] == choice["uid"] and plain(app["spec"]) in (plain(choice["spec"]), plain(choice["shared"]))
                and app["spec"]["source"]["kustomize"].get("replicas", self.PAUSED) == self.PAUSED,
                "Someone changed how Argo CD runs the website. Look at that first. Nothing was changed.")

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
        new = self.shared(old)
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
    parser.add_argument("--agreed", help="The code that undo printed, after a person looked at what it described")
    args = parser.parse_args()
    require(args.owner_approved, "Ask the owner first, then add APPROVED=yes. Reading Azure costs a little, and a move closes the site.")
    require(not args.agreed or args.action == "undo", "AGREED is only for undo.")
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
                done = undo(Site(ops, config, kube), kube, azure, HOME, control.HOME / "backups", args.agreed)
                print("Alpha is back on Azure tables.", {
                    "lost": "It is the older copy, so what was saved since the move is missing or not complete. Everyone but the administrators must be let in again.",
                    "reset": "What was saved since is there, except what undo said it would leave out. Everyone but the administrators must be let in again.",
                    True: "What was saved since is there, except what undo said it would leave out. The shared database keeps its copy, shut.",
                    False: "Nobody had been let in on the shared database."}[done])


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        main()
    except (pg.Refused, Exception) as problem:
        sys.exit(f"Stopped ({type(problem).__name__}). Alpha may still be closed. Use undo before trying again.")
