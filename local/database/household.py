"""Move Family Hub from Azure tables into the shared database, and back. A merge never runs this.

move     Close the list, copy everything, compare, start it on the new database and test it. The list stays closed.
open     Let people in again. Also starts again what an interrupted command left closed.
undo     Go back to Azure tables. After `open`, it first carries everything back as it is now, and compares it.
         When a person has to decide something it stops, says what, and prints a code for `--agreed`.
restore  The shared database was lost: bring back its newest tested copy. Everyone signs in again. The list stays closed.
clear    Delete the shut copy that an undo left behind. Nothing else deletes it.

Nothing here prints an item, a person, an address or a key.
"""
import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import control
import pg
from pg import require

DB = "family_hub"
SHOP, SIGN_IN = control.APPS[DB]
HOME = control.HOME / "family-hub"
# What each login may do, table by table. It is what the two logins could do before, and nothing more.
RIGHTS = {"items": (SHOP, "INSERT, SELECT, UPDATE"), "selected_deals": (SHOP, "INSERT, SELECT"),
          "offers": (SHOP, "DELETE, INSERT, SELECT"), "shopping_checks": (SHOP, "DELETE, INSERT, SELECT"),
          **dict.fromkeys(("clients", "grants", "browser_sessions"), (SIGN_IN, "DELETE, INSERT, SELECT"))}
NUMBERED = {"items": "id", "offers": "rowid"}
DAYS = 90  # Azure's older copy is kept at least this long


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def agree(doubts, state, agreed):
    """With a doubt, only a person can go on, and only from exactly the state that was described to them."""
    if doubts:
        code = digest(state)[:12]
        require(agreed == code, "The list is closed and stays closed. Nothing was changed in Azure by this try.\n- " + "\n- ".join(doubts)
                + f"\nA person must look first. To go on from exactly this state: AGREED={code}")
        print("Going on from the agreed state.")


# The records. `data` is the file Family Hub's own backup writes: {"shopping": {table: rows, "sequence": n}, "identity": {table: rows}}

def tables(data):
    return {name: rows for half in data.values() for name, rows in half.items() if name != "sequence"}


def counts(data):
    return {name: len(rows) for name, rows in tables(data).items()}


def setup(shape):
    """The app's own tables, and who may do what."""
    there = {name for names in shape["tables"].values() for name in names}
    require(there == set(RIGHTS), "Family Hub has a table that this does not know. Stop here.")
    grants = "; ".join(f"GRANT {what} ON {name} TO {login}" for name, (login, what) in RIGHTS.items())
    return f"{shape['schema']}; GRANT USAGE ON SCHEMA public TO {SHOP}, {SIGN_IN}; GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {SHOP}; {grants}"


def check_rights(t):
    """Exactly the rights above: nothing missing, nothing extra, not even on one column."""
    found = json.loads(t.run("""SELECT coalesce(json_agg(json_build_array(name, who, what) ORDER BY name, who), '[]') FROM (
        SELECT c.relname AS name, a.grantee::regrole::text AS who, string_agg(a.privilege_type, ', ' ORDER BY a.privilege_type) AS what
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(c.relacl) a
        WHERE c.relkind IN ('r', 'v', 'm', 'S') AND n.nspname = 'public' AND a.grantee <> c.relowner GROUP BY 1, 2) AS s"""))
    wanted = sorted([[name, login, what] for name, (login, what) in RIGHTS.items()] + [[f"{t_}_{c}_seq", SHOP, "USAGE"] for t_, c in NUMBERED.items()])
    require(sorted(found) == wanted, "A login can do more or less than it should.")
    loose = t.run("SELECT count(*) FROM pg_attribute WHERE attacl IS NOT NULL AND attrelid::regclass::text !~ '^pg_'")
    others = t.run("SELECT count(*) FROM pg_namespace n, aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a WHERE n.nspname = 'public' AND "
                   f"a.grantee <> n.nspowner AND NOT (a.grantee::regrole::text IN ('{SHOP}', '{SIGN_IN}') AND a.privilege_type = 'USAGE')")
    require(loose == others == "0", "A login can do more than it should.")


def next_number(t, name):
    return int(t.run(f"SELECT last_value + is_called::int FROM {name}_{NUMBERED[name]}_seq"))


def read(t, shape):
    """Everything in the new database, as the app's own backup file would hold it."""
    there = json.loads(t.run("SELECT coalesce(json_object_agg(c.relname, (SELECT json_agg(attname ORDER BY attnum) FROM pg_attribute "
                             "WHERE attrelid = c.oid AND attnum > 0 AND NOT attisdropped)), '{}') FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                             "WHERE c.relkind IN ('r', 'p', 'm', 'f') AND n.nspname !~ '^pg_|^information_schema$'"))
    known = {name: list(columns) for half in shape["tables"].values() for name, columns in half.items()}
    if any(there.get(name) != columns for name, columns in known.items()):
        raise pg.Refused("A table or column is gone.")
    require(there == known, "The shared database has a table that this does not know, so it would be left behind. Stop here.")
    data = {}
    for half, names in shape["tables"].items():
        data[half] = {name: sorted(json.loads(t.run(f"SELECT coalesce(json_agg(json_build_array({', '.join(columns)})), '[]') FROM {name}")), key=lambda row: row[0])
                      for name, columns in names.items()}
    data["shopping"]["sequence"] = next_number(t, "items") - 1
    return data


def contents(kube, shape):
    """The records and their sums from one and the same moment."""
    with pg.talk(kube, DB) as t:
        t.run("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return read(t, shape), pg.fingerprint(t)


def copy(kube, shape, data, still, step=lambda name: None):
    """Tables, rights, rows and numbers in one go, compared before it counts. A stop at any point leaves nothing."""
    require({half: set(names) for half, names in shape["tables"].items()} == {half: set(names) - {"sequence"} for half, names in data.items()},
            "A table is missing, or there is one too many.")
    with pg.talk(kube, DB) as t:
        t.run("BEGIN ISOLATION LEVEL REPEATABLE READ")
        require(t.run("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace") == "0", "The new database already holds something.")
        t.run(setup(shape))
        for half, names in shape["tables"].items():
            for name, columns in names.items():
                rows = data[half][name]
                kinds = {"INTEGER": int, "TEXT": str}
                require(all(len(row) == len(columns) and all(value is None or type(value) is kinds[kind] for value, kind in zip(row, columns.values()))
                            for row in rows), "A value is not the kind its column expects.")
                for start in range(0, len(rows), 200):
                    part = json.dumps([dict(zip(columns, row)) for row in rows[start:start + 200]], allow_nan=False)
                    t.run(f"INSERT INTO {name} SELECT * FROM json_populate_recordset(NULL::{name}, {pg.packed(part)}::json)")
                step(name)
        # The next new item must not take a number that was used before: a phone may still hold an Undo for it.
        last = {"items": data["shopping"]["sequence"], "offers": max((row[0] for row in data["shopping"]["offers"]), default=0)}
        for name, column in NUMBERED.items():
            t.run(f"ALTER SEQUENCE {name}_{column}_seq RESTART WITH {last[name] + 1}")
        require(read(t, shape) == data and next_number(t, "offers") == last["offers"] + 1, "The copy is not the same. It was undone.")
        check_rights(t)
        require(still(), "Azure changed during the move. Something is still saving there. The copy was undone.")
        t.run("COMMIT")


def everyone_out(data, clock):
    """Everyone signs in again. New items start far above any number a phone could still hold an Undo for: millionths of a second since 1970."""
    last = max(data["shopping"]["sequence"], clock)
    return {"shopping": {**data["shopping"], "sequence": last}, "identity": {**data["identity"], "grants": [], "browser_sessions": []}}


def without_offers(data):
    """Flyer prices can be fetched again. A deal someone chose keeps its own details."""
    return {**data, "shopping": {**data["shopping"], "offers": []}}


def without_old_purchases(data):
    """Things bought long ago, which no screen shows any more. Everything open, a favourite, recent or with a deal stays."""
    half = data["shopping"]
    keep = {row[0] for name in ("selected_deals", "shopping_checks") for row in half[name]}
    return {**data, "shopping": {**half, "items": [row for row in half["items"] if not row[5] or row[0] in keep]}}


def without_sign_ins(data):
    return {**data, "identity": {name: [] for name in data["identity"]}}


LIGHTER = (("shopping", without_offers, "The list is too big for Azure. The flyer prices are left out there, and come back with the next flyer."),
           ("shopping", without_old_purchases, "It is still too big. Things bought before are left out there. What is open, a favourite or has a deal goes back."),
           ("identity", without_sign_ins, "The sign-ins are too big for Azure. They are left out, so everyone signs in again."))


class Service:
    """Family Hub's own agents on this Mac, and its two kinds of store. `ops` is ../family-hub/control.py."""

    def __init__(self, ops):
        self.ops, self.root = ops, ops.ROOT
        self.names = (ops.PRICES, ops.TUNNEL, ops.WEB)  # in the order they stop
        self.azure = self.root / "tables.json"
        self.settings, self.aside, self.pointer = self.root / "postgres.json", self.root / "postgres-course.json", self.root / "active-store.json"
        self.host = ops.settings()[0]
        self.release = None

    def ask(self, what, *args, config=None):
        """Family Hub's own release answers. What goes wrong is told by its kind only."""
        done = subprocess.run([self.release / ".venv/bin/python", "-EsB", "-", what, str(config or self.azure), *map(str, args)],
                              cwd=self.release, input=(HERE / "household_store.py").read_bytes(), capture_output=True, timeout=300)
        require(done.returncode == 0, f"Family Hub's own code could not finish '{what}'. {done.stderr.decode(errors='replace')[-60:].strip() if done.stderr.startswith(b'Stopped (') else ''}")
        return json.loads(done.stdout)

    def look(self, place):
        """Azure as it is now."""
        path = place / f"look-{uuid.uuid4().hex[:8]}.json"
        try:
            require(self.ask("save", path), "Azure could not be read.")
            return json.loads(path.read_bytes())
        finally:
            path.unlink(missing_ok=True)

    def agents(self):
        """What starts each agent, exactly as it is now. The price check may be off."""
        found = {}
        for name in self.names:
            path = self.ops.AGENTS / (name + ".plist")
            on = self.ops.registered(name)
            require(on == path.exists() and (on or name == self.ops.PRICES), "An agent is not as expected. Run make family-hub-check first.")
            if on:
                found[name] = plistlib.loads(self.ops.private(path).read_bytes())
                require(found[name]["Label"] == name, "An agent is not as expected.")
        return found

    def stop(self, name):
        for turn in range(12):  # the website may still be finishing an answer
            try:
                self.ops.stop(name)
                break
            except SystemExit:
                require(turn < 11, "The service did not stop.")
        (self.ops.AGENTS / (name + ".plist")).unlink(missing_ok=True)  # or a restart of the Mac would start it again

    def close(self):
        for name in self.names:
            self.stop(name)

    def start(self, plist):
        self.ops.start(plist)
        require(self.ops.registered(plist["Label"]), "An agent did not start.")

    def website(self, plist, store):
        """The same release as before. Only where it saves differs. Nobody can reach it until the tunnel starts."""
        self.start({**plist, "EnvironmentVariables": {**plist["EnvironmentVariables"], "FAMILY_HUB_DATABASE": str(store)}})
        self.ops.preflight(self.host)

    def choose(self, name):
        self.ops.save(self.pointer, json.dumps({"store": name}).encode())

    def put_away(self, keep):
        """This move's own settings. They only open a database that is shut or gone by now."""
        if self.settings.exists() and json.loads(self.settings.read_bytes())["port"] == self.ops.SHARED_PORT:
            os.rename(self.settings, keep / f"settings-{uuid.uuid4().hex[:6]}.json")

    def use_shared(self, passwords, keep):
        self.put_away(keep)
        if self.settings.exists():
            require(not self.aside.exists(), "There are two sets of old settings. Look at them first.")
            os.rename(self.settings, self.aside)  # the old copy's settings are kept, and nothing uses that name now
        pg.write_private(self.settings, json.dumps({"port": self.ops.SHARED_PORT, "database": DB,
                                                    "shopping": {"user": SHOP, "password": passwords[SHOP]},
                                                    "identity": {"user": SIGN_IN, "password": passwords[SIGN_IN]}}).encode())
        self.choose("postgres.json")
        self.ops.install_shared_bridge()
        for turn in range(10):
            try:
                return self.ops.check_database(self.release, self.settings)
            except subprocess.SubprocessError:
                require(turn < 9, "Family Hub cannot reach the shared database.")
                time.sleep(1)

    def use_azure(self, keep):
        """Back to the choice from before."""
        self.stop(self.ops.SHARED_BRIDGE)
        self.choose("tables.json")
        self.put_away(keep)
        if self.aside.exists() and not self.settings.exists():
            os.rename(self.aside, self.settings)


def notes(home):
    """What this move has done so far. `undo` retires the whole folder in one step, so no note can outlive another."""
    return pg.private_folder(Path(home) / "now")


def note(place, name, value=b""):
    if not (place / name).exists():
        pg.write_private(place / name, value)


def unique(place, kind, data):
    """Every version that was ever about to be written, so a later try recognises it."""
    path = place / f"{kind}-{digest(data)[:16]}.json"
    note(place, path.name, json.dumps(data, ensure_ascii=False).encode())
    return path


def mine(kube):
    people = ", ".join(f"'{login}'" for login in (SHOP, SIGN_IN))
    return pg.sql(kube, f"SELECT (SELECT oid FROM pg_database WHERE datname = '{DB}') || ' ' || (SELECT string_agg(oid::text, ' ' ORDER BY rolname) FROM pg_roles WHERE rolname IN ({people}))")


def own(kube, now_):
    """The very database this move made, not another one with the same name."""
    return (now_ / "created").exists() and control.named(kube, DB) == 3 and mine(kube) == (now_ / "created").read_text()


def journal(now_):
    require((now_ / "journal.json").exists(), "No move was started.")
    return json.loads((now_ / "journal.json").read_bytes())


def plists(now_):
    return {name: plistlib.loads(text.encode()) for name, text in journal(now_)["agents"].items()}


def shut(service, home):
    note(pg.private_folder(home), "closed")  # Family Hub's own commands refuse while this is here
    service.close()


def doors_open(service, home, agents):
    """The tunnel, then the price check if it was on. From here on people can save."""
    (Path(home) / "closed").unlink(missing_ok=True)
    for name in (service.ops.TUNNEL, service.ops.PRICES):
        if name in agents and not service.ops.registered(name):
            service.start(agents[name])


@contextmanager
def alone(service):
    """No other Family Hub command and no price check can run until this ends."""
    with (service.root / "operator.lock").open("a") as one, (service.root / "mac-flyer.lock").open("a") as two:
        try:
            for lock in (one, two):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise pg.Stop("Another Family Hub command or the price check is running. Try again in a minute.") from None
        yield


def prove(service, kube, shape, home, backups, began):
    """The website runs on the new database and nobody is let in yet. Compare once more, then make a tested backup."""
    now_ = notes(home)
    data, mark = contents(kube, shape)
    path = unique(now_, "moved", data)
    require(service.ask("seen", path, config=service.settings), "Family Hub does not read back what was moved.")
    found, mark = contents(kube, shape)
    require(found == data, "The records changed after the website started.")
    saved = control.backup_one(kube, DB, backups, now(), mark)
    for old in ("verified.dump", "verified.json"):
        (now_ / old).unlink(missing_ok=True)
    os.link(saved, now_ / "verified.dump")
    control.in_use(backups, DB)
    pg.write_private(now_ / "verified.json", json.dumps({"at": now().isoformat(), "records": mark, "backup": hashlib.sha256(saved.read_bytes()).hexdigest()}).encode())
    return {**counts(data), "seconds": round(time.monotonic() - began)}


def move(service, kube, home, backups, step=lambda name: None):
    home = pg.private_folder(home)
    now_ = notes(home)
    require(not (now_ / "journal.json").exists(), "A move was started before. Use open or undo.")
    require(control.named(kube, DB) == 0, "The database from an earlier move is still here. Look at it first. Nothing was changed.")
    require(service.ops.active_store() == service.azure and not service.ops.registered(service.ops.SHARED_BRIDGE), "Start from the installation that saves in Azure.")
    control.check_apart(kube, {})
    service.release = service.ops.installed()
    agents = service.agents()
    shape = service.ask("shape")
    setup(shape)  # an unknown table stops it here, while the list is still open
    service.ops.check_database(service.release, service.azure)
    began = time.monotonic()
    with alone(service):
        pg.write_private(now_ / "journal.json", json.dumps({
            "id": uuid.uuid4().hex, "release": service.release.name, "store": digest(json.loads(service.azure.read_bytes())),
            "agents": {name: plistlib.dumps(plist).decode() for name, plist in agents.items()}}).encode())
        shut(service, home)
        old = now_ / "azure.json"
        require(service.ask("save", old) and service.ask("same", old), "Azure changed while it was copied. Use undo, then start again.")
        data = json.loads(old.read_bytes())
        passwords = control.add(kube, DB)
        pg.write_private(now_ / "created", mine(kube).encode())
        copy(kube, shape, data, lambda: service.ask("same", old), step)
        control.check_apart(kube, passwords)  # still shut, so every door must be closed
        control.let_in(kube, DB)
        control.check_apart(kube, passwords)
        service.use_shared(passwords, now_)
        service.website(agents[service.ops.WEB], service.settings)
        require(contents(kube, shape)[0] == data, "Starting the website changed its records.")
        done = prove(service, kube, shape, home, backups, began)
        require(service.ask("same", old), "Azure changed during the move. Use undo, then start again.")
        return done


def ready(service, now_, data):
    """Without another Mac or release slipping in between."""
    require(service.ops.private(service.root / "releases" / data["release"]), "The release is gone.")
    service.release = service.root / "releases" / data["release"]
    require(digest(json.loads(service.azure.read_bytes())) == data["store"], "This is not the Azure store the list came from. Nothing was read or changed.")


def reopen(service, kube, home, backups):
    now_ = notes(home)
    told = journal(now_)
    ready(service, now_, told)
    agents = plists(now_)
    restored = (now_ / "restored").exists()
    with alone(service):
        require(not (now_ / "back").exists() and not list(now_.glob("newest-*.json")), "An undo was started. Finish that with undo.")
        require((now_ / "verified.json").exists() and not (now_ / "restoring").exists(), "The last step did not finish. Use undo, or restore again if that was cut off.")
        require(own(kube, now_), "This is not the database that was moved. The list stays closed.")
        require(service.ops.active_store() == service.settings, "Another store is selected. Stop and look.")
        if restored or not (now_ / "opened").exists():
            kept, proof = now_ / "verified.dump", json.loads((now_ / "verified.json").read_bytes())
            require(kept.is_file() and hashlib.sha256(kept.read_bytes()).hexdigest() == proof["backup"]
                    and timedelta(0) <= now() - datetime.fromisoformat(proof["at"]) < timedelta(hours=26),
                    "The tested backup is gone or more than 26 hours old. Use undo, then move again.")
            with pg.talk(kube, DB) as t:
                require(pg.fingerprint(t) == proof["records"], "The records changed since they were tested. Use undo, then move again.")
            require(restored or service.ask("same", now_ / "azure.json"), "Azure changed since the move. Something still saves there. Use undo.")
        control.let_in(kube, DB)  # an undo that stopped to ask had shut it
        control.in_use(backups, DB)
        if not service.ops.registered(service.ops.SHARED_BRIDGE):
            service.ops.install_shared_bridge()
        if service.ops.registered(service.ops.WEB):
            service.ops.preflight(service.host)
        else:
            service.website(agents[service.ops.WEB], service.settings)
        restore_done(now_, backups)  # if `restore` was cut off at its very end
        note(now_, "opened")  # before the first visitor, so an interrupted step still counts as opened
        (now_ / "restored").unlink(missing_ok=True)
        doors_open(service, home, agents)


def found_there(kube, now_, shape):
    """What the shared database holds, or None when it is gone, does not answer, or was only half restored.

    A half restored one can still hold a phone that was signed out after the backup, so it never counts."""
    if (now_ / "restoring").exists():
        return None
    try:
        return contents(kube, shape)[0] if own(kube, now_) else None
    except (pg.Refused, OSError, subprocess.SubprocessError):
        return None


def decide(service, now_, found, azure):
    """What Azure should hold, and everything a person has to agree to first.

    `found` is the shared database now, or None if it is lost. `azure` is Azure now. An earlier try may have been cut off."""
    newest = [json.loads(one.read_bytes()) for one in sorted(now_.glob("newest-*.json"), key=lambda one: one.stat().st_mtime_ns)]
    doubts, outcome = [], "all"
    note(now_, "clock", str(int(time.time() * 1_000_000)).encode())  # once, so that an answer still fits the next time
    clock = int((now_ / "clock").read_text())
    if found is None and newest:  # an earlier try wrote down what should go back, when nobody could save any more
        found, outcome = newest[-1], "lost" if (now_ / "lost").exists() else "all"
    elif found is None:
        doubts.append("The shared database is lost or does not answer. If it is only stopped, start it first. If it is gone, `restore` brings back "
                      "its newest copy. Going on here uses Azure's older copy: everything saved since the move is missing, and everyone signs in again.")
        found, outcome = json.loads((now_ / "azure.json").read_bytes()), "lost"
    elif (now_ / "shared").exists() and (now_ / "shared").read_text() != digest(found):
        doubts.append("The shared database changed since an earlier try, when it was shut already. Everyone signs in again.")
        outcome = "signed out"
    if any(half not in [one[name] for one in (json.loads((now_ / "azure.json").read_bytes()), *newest)] for name, half in azure.items()):
        doubts.append("Something saved in Azure after the move. That copy is kept on this Mac, and the list goes back over it. "
                      "Someone may have been signed out there, so everyone signs in again.")
        outcome = outcome if outcome == "lost" else "signed out"
    if outcome == "all" and (now_ / "out").exists():
        outcome = "signed out"  # an earlier try had a reason for it, and that does not go away
    if outcome != "all":
        found = everyone_out(found, clock)
    for half, lighter, words in LIGHTER:
        trial = now_ / f"trial-{uuid.uuid4().hex[:8]}.json"
        pg.write_private(trial, json.dumps(found, ensure_ascii=False).encode())
        try:
            fits = service.ask("fits", trial)
        finally:
            trial.unlink()
        if not fits[half]:
            found = lighter(found)
            doubts.append(words)
    return doubts, found, outcome


def undo(service, kube, home, backups, agreed=None):
    """Back to Azure. Before `open` Azure is the truth, and nothing here changes it. After `open` the shared database is.

    After a cut-off it can simply run again. Once the list was let back in on Azure, Azure is never written again.
    """
    home = Path(home)
    now_ = notes(home)
    told = journal(now_)
    ready(service, now_, told)
    agents = plists(now_)
    shape, opened, used = service.ask("shape"), (now_ / "opened").exists(), (now_ / "back").exists()
    outcome, tunnel = (now_ / "back").read_text() if used else "before", service.ops.TUNNEL
    with alone(service):
        if not opened and not used and (service.ops.active_store() == service.settings or list(now_.glob("newest-*.json"))):
            # Nobody was let in, but Family Hub's own sign-out of a lost phone already works on the new database.
            shut(service, home)  # first nobody can change it any more, then it is compared
            try:
                if own(kube, now_):
                    control.shut_out(kube, DB)
                opened = not own(kube, now_) or contents(kube, shape)[0] != json.loads((now_ / "azure.json").read_bytes())
            except (pg.Refused, OSError, subprocess.SubprocessError):
                opened = True
        if opened and not used:
            if service.ops.registered(tunnel) and agreed is None:
                # While people still use it. A question now leaves the list open.
                doubts = decide(service, now_, found_there(kube, now_, shape), service.look(now_))[0]
                require(not doubts, "The list is still open and nothing was changed. Undo needs your decision:\n- " + "\n- ".join(doubts)
                        + "\nTo close the list and get the code: AGREED=look")
            shut(service, home)
            locked = own_or_lost(kube, now_)
            if locked:
                control.shut_out(kube, DB)
            # Only what nobody can change any more is taken back. A server that answers again after that question counts as lost for now.
            found, azure = found_there(kube, now_, shape) if locked else None, service.look(now_)
            doubts, target, outcome = decide(service, now_, found, azure)
            agree(doubts, [told["id"], digest(target), digest(azure), doubts], agreed)
            before = unique(now_, "azure-was", azure)  # its older records stay on this Mac
            if outcome != "all":
                note(now_, "out")
            if outcome == "lost":
                note(now_, "lost")
            if found is not None:
                note(now_, "shared", digest(found).encode())
            path = unique(now_, "newest", target)
            require(service.ask("put", path, before), "Azure is not the same as the shared database. The list stays closed.")
        elif not used:
            shut(service, home)
        if not used or not service.ops.registered(tunnel) or service.ops.active_store() != service.azure:
            # Azure is right from here on, so no later try writes to it. This note comes before Azure can be changed again:
            # a phone that is signed out there, between two tries, stays out.
            note(now_, "back", outcome.encode())
            service.use_azure(now_)
            service.website(agents[service.ops.WEB], service.azure)
            require(used or not opened or service.ask("same", path), "Azure changed while the website started. The list stays closed.")
        doors_open(service, home, agents)
        try:
            # `move` started without this database and holds the lock, so whatever has this name now came from it.
            if not opened and sweep(kube):
                pass
            elif own(kube, now_):
                control.shut_out(kube, DB)
                note(now_, "left", contents(kube, shape)[1].encode())
        except (pg.Refused, OSError, subprocess.SubprocessError):
            print("The shared database did not answer. The list does not need it any more.")
        control.in_use(backups, DB, False)
        control.unfinished(backups, DB).unlink(missing_ok=True)
        now_.rename(home / f"undone-{now():%Y-%m-%dT%H%M%S}-{uuid.uuid4().hex[:6]}")
        pg.settle(home)
    return outcome


def sweep(kube):
    """What a move left that was cut off before its copy counted: no table in it, and nobody was ever let in. Safe to remove."""
    if pg.sql(kube, f"SELECT count(*) FROM pg_database WHERE datname = '{DB}'") == "1":
        pg.sql(kube, f"ALTER DATABASE {DB} ALLOW_CONNECTIONS true")
        if pg.sql(kube, "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname !~ '^pg_|^information_schema$'", DB) != "0":
            return False
        pg.sql(kube, f"DROP DATABASE {DB}")
    for login in (SHOP, SIGN_IN):
        pg.sql(kube, f"DROP ROLE IF EXISTS {login}")
    return True


def own_or_lost(kube, now_):
    try:
        return own(kube, now_)
    except (pg.Refused, OSError, subprocess.SubprocessError):
        return False


def gone(kube):
    return pg.sql(kube, f"SELECT count(*) FROM pg_database WHERE datname = '{DB}'") == "0"


def restore_done(now_, backups):
    """The database is whole again: the nightly backup may copy it, and a later restore chooses anew."""
    control.unfinished(backups, DB).unlink(missing_ok=True)
    (now_ / "restore-from").unlink(missing_ok=True)


def restore(service, kube, home, backups):
    """Only when the database itself is gone. A backup also brings back phones that were signed out after it was made, so everyone signs in again."""
    now_ = notes(home)
    told = journal(now_)
    ready(service, now_, told)
    agents, shape = plists(now_), service.ask("shape")
    require((now_ / "opened").exists() and not (now_ / "back").exists(), "Nobody was let in on the shared database, so nothing there is newer. Use undo.")
    require(not list(now_.glob("newest-*.json")), "An undo was started, and it kept everything as it was last. Finish that with undo.")
    began = time.monotonic()
    with alone(service):
        if (now_ / "restoring").exists() and not gone(kube):  # an earlier restore was cut off. It began without this database, and nobody was let in since
            pg.sql(kube, f"DROP DATABASE {DB} WITH (FORCE)")
        require(gone(kube), "The database is still here. Nothing was changed. If it is damaged, ask for help before anything is deleted.")
        place, chosen = Path(backups) / DB, now_ / "restore-from"
        if not chosen.exists():
            saved = max((path for path in (place.iterdir() if place.is_dir() else []) if control.taken(path) and path.stat().st_size), key=control.taken, default=None)
            require(saved, "There is no backup. Use undo to go back to Azure's older copy.")
            note(now_, saved.name, saved.read_bytes())
            note(now_, chosen.name, saved.name.encode())
        saved = now_ / chosen.read_text()  # every try uses this one copy, whatever happens to the others
        shut(service, home)
        note(now_, "restoring")
        note(place, control.unfinished(backups, DB).name)  # no nightly copy of a half restored database
        control.drop_trials(kube, DB)  # one that was cut off would hold on to the logins
        for login in (SHOP, SIGN_IN):
            pg.sql(kube, f"DROP ROLE IF EXISTS {login}")
        passwords = control.add(kube, DB)
        pg.replace_private(now_ / "created", mine(kube).encode())
        kube.run("exec", "-i", "deploy/postgres", "--", "pg_restore", "-U", "postgres", "--exit-on-error", "--single-transaction", "-d", DB, data=saved.read_bytes(), timeout=600)
        data = everyone_out(contents(kube, shape)[0], int(time.time() * 1_000_000))
        with pg.talk(kube, DB) as t:
            t.run("BEGIN; DELETE FROM grants; DELETE FROM browser_sessions")
            t.run(f"ALTER SEQUENCE items_id_seq RESTART WITH {data['shopping']['sequence'] + 1}")
            require(read(t, shape) == data, "The restored copy is not as it should be. Nobody is let in.")
            check_rights(t)
            t.run("COMMIT")
        control.let_in(kube, DB)
        control.check_apart(kube, passwords)
        (now_ / "clock").unlink(missing_ok=True)
        service.use_shared(passwords, now_)
        service.website(agents[service.ops.WEB], service.settings)
        done = prove(service, kube, shape, home, backups, began)
        note(now_, "restored")
        (now_ / "restoring").unlink()  # until here `restore` has to run again, and it still knows the first backup it chose
        restore_done(now_, backups)
        return {**done, "made": control.taken(saved).isoformat()}


def clear(kube, home):
    """The only thing here that deletes a database on purpose: the shut one from the last undo, unchanged since."""
    require(not (notes(home) / "journal.json").exists(), "A move is still under way.")
    undone = sorted(Path(home).glob("undone-*"))
    require(undone and (undone[-1] / "left").exists() and (undone[-1] / "created").exists(), "The last undo left nothing to delete.")
    database, *people = (undone[-1] / "created").read_text().split()
    here = pg.sql(kube, f"SELECT rolname || ' ' || oid FROM pg_roles WHERE rolname IN ('{SHOP}', '{SIGN_IN}') ORDER BY rolname").splitlines()
    wanted = [f"{name} {number}" for name, number in zip(sorted((SHOP, SIGN_IN)), people)]
    control.drop_trials(kube, DB)  # one that was cut off would hold on to the logins
    if gone(kube):  # an earlier clear was cut off between its steps
        require(here and set(here) <= set(wanted), "The last undo left nothing to delete.")
    else:
        require(pg.oid(kube, DB) == database and here == wanted, "This is not the database that the last undo left behind. Nothing was deleted.")
        for login in (SHOP, SIGN_IN):
            require(pg.sql(kube, f"SELECT has_database_privilege('{login}', '{DB}', 'CONNECT')") == "f", "That database can still be entered. Nothing was deleted.")
        with pg.talk(kube, DB) as t:
            require(pg.fingerprint(t) == (undone[-1] / "left").read_text(), "Someone changed that database after the undo. Nothing was deleted. Look at it first.")
        pg.sql(kube, f"DROP DATABASE {DB}")
    for line in here:
        pg.sql(kube, f"DROP ROLE {line.split()[0]}")


def family():
    """Family Hub's own commands, under a name that does not hide `control` here."""
    spec = importlib.util.spec_from_file_location("family_control", HERE.parent / "family-hub/control.py")
    found = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(found)
    return found


@contextmanager
def reach(action):
    """The cluster on this Mac. Undo also works when the cluster itself is gone: then nothing there answers, and a person decides."""
    with ExitStack() as stack:
        try:
            kube = stack.enter_context(pg.this_mac())
        except (pg.Stop, OSError, subprocess.SubprocessError):
            require(action == "undo" and sys.platform == "darwin" and not any(os.getenv(v) for v in ("GITHUB_ACTIONS", "CI", "DOCKER_HOST", "DOCKER_CONTEXT")),
                    "The local cluster does not answer. Start it first: make local-start. Nothing was changed.")
            print("The local cluster does not answer. If it is only stopped, start it first: make local-start")
            kube = pg.Kube("/usr/bin/false")
        yield kube


def told_open(service, where):
    """Says so only when the public address answers too."""
    require(service.ops.reachable(service.host), f"The list runs on {where} and was let in again, but its public address does not answer yet, so it is not sure that "
            "people can reach it. Nothing has to be undone. Check with make family-hub-check in a few minutes.")


SAYS = {"before": "Nobody had been let in on the shared database, so Azure was still right.",
        "all": "What was saved since the move went back too, except what undo said it would leave out, and whoever signed out stays signed out.",
        "signed out": "What was saved since the move went back too, except what undo said it would leave out. Everyone signs in again.",
        "lost": "It is the copy from the moment of the move. What was saved since is missing. Everyone signs in again."}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["move", "open", "undo", "restore", "clear"])
    parser.add_argument("--owner-approved", action="store_true")
    parser.add_argument("--agreed", help="The code that undo printed, after a person looked at what it described")
    args = parser.parse_args()
    require(args.owner_approved, "Ask the owner first, then add APPROVED=yes. This closes or changes a list that people use.")
    require(not args.agreed or args.action == "undo", "AGREED is only for undo.")
    with reach(args.action) as kube, (pg.private_folder(control.HOME) / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the nightly backup uses the same one
        except BlockingIOError:
            raise pg.Stop("The nightly backup or another database command is running. Nothing was changed.") from None
        backups = control.HOME / "backups"
        if args.action == "clear":
            clear(kube, HOME)
            print("The copy left by the last undo is deleted.")
            return
        service = Service(family())
        if args.action != "undo":  # undo has a way through without the server
            control.wait_ready(kube, 30)
        if args.action == "move":
            control.published()
            require(control.timer_ready(), "First let the nightly backup know Family Hub: make database-upgrade APPROVED=yes, and turn the backup on.")
            print("Copied and compared:", move(service, kube, HOME, backups), "\nThe list is still closed. Run open or undo.")
        elif args.action == "open":
            reopen(service, kube, HOME, backups)
            told_open(service, "the shared database")
            print(f"The list is open and saves in the shared database. Azure's copy was not changed, and no longer changes. Keep it at least {DAYS} days.")
        elif args.action == "restore":
            print("Restored and compared:", restore(service, kube, HOME, backups), "\nThe list is still closed. Run open or undo.")
        else:
            print("The list runs on Azure again.", SAYS[undo(service, kube, HOME, backups, args.agreed)])
            told_open(service, "Azure")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Exception as problem:
        sys.exit(f"Stopped ({type(problem).__name__}). The list may be closed. If this was undo, run undo again. If the move had finished, use open. Otherwise use undo.")
