"""Runs inside Family Hub's own installed release, handed over on its keyboard line, so its own code reads and writes its stores.

Prints counts and yes or no. Never a record, a name or what Azure said.
"""
import json
import os
import sqlite3
import sys
import uuid
from contextlib import closing
from pathlib import Path

from family_hub import migrate, table_admin
from family_hub import table_store as ts
from family_hub.database import connect
from family_hub.identity import private_json


def shape(_):
    """Every table with its columns, straight from the app's own definitions."""
    found = {}
    for role, names in ts.GROUPS.items():
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(ts.schema(role))
            for name in names:
                columns = {"rowid": "INTEGER"} if name == "offers" else {}
                found.setdefault(role, {})[name] = {**columns, **{row[1]: row[2] for row in db.execute(f"PRAGMA table_info({name})")}}
    return {"tables": found, "schema": migrate.schema()}


def save(config, path):
    """A private copy of Azure as it is now."""
    table_admin.backup(Path(path), table_admin.load_tables(config))
    return True


def same(config, path):
    return private_json(Path(path)) == table_admin.load_tables(config)


def fits(_, path):
    """Each half by itself, because each has its own limit in Azure."""
    found = {}
    for role, data in private_json(Path(path)).items():
        try:
            ts.encode(data)
            found[role] = True
        except ts.StoreError:
            found[role] = False
    return found


def put(config, path, *known):
    """Make Azure the same as `path`. It may only replace what is already in one of the `known` files.

    Sign-ins go first. Each half is one change in Azure, all or nothing, and only if nobody saved there in between. So a
    try that was cut off can simply be repeated: a half that arrived is left alone.
    """
    new = private_json(Path(path))
    table_admin.validate(new)
    known = [private_json(Path(one)) for one in known]
    now = {role: ts.read(ts.live_client(config, role)) for role in ("identity", "shopping")}
    for role, (_, pages) in now.items():
        ts.require(ts.decode(pages) in [new[role], *(one[role] for one in known)])
    for role, old in now.items():
        if ts.decode(old[1]) != new[role]:
            ts.publish(ts.live_client(config, role), ts.encode(new[role]), old)
    return same(config, path)


def seen(config, path):
    """The app's two logins read back exactly what was moved, and may save. Everything saved here is taken back."""
    wanted, trial = private_json(Path(path)), "trial-" + uuid.uuid4().hex
    with closing(connect(config, "shopping", direct=True)) as db:
        found = ts.dump(db, "shopping")
        db.execute("INSERT INTO items (id, list_name, product, name, quantity) VALUES (?, 'shopping', ?, 'Trial', 1)", (2**62, trial))
        db.execute("UPDATE items SET completed = 1 WHERE id = ?", (2**62,))
        db.execute("INSERT INTO shopping_checks VALUES (?, 1)", (2**62,))
        saved = db.execute("SELECT count(*) AS n FROM shopping_checks WHERE item_id = ?", (2**62,)).fetchone()["n"] == 1
        db.rollback()
    with closing(connect(config, "identity", direct=True)) as db:
        people = ts.dump(db, "identity")
        db.execute("INSERT INTO clients VALUES (?, 1, '{}')", (trial,))
        saved = saved and db.execute("DELETE FROM clients WHERE id = ?", (trial,)).rowcount == 1
        db.rollback()
    return saved and people == wanted["identity"] and all(found[name] == wanted["shopping"][name] for name in ts.GROUPS["shopping"])


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps({"shape": shape, "save": save, "same": same, "fits": fits, "put": put, "seen": seen}[sys.argv[1]](Path(sys.argv[2]), *sys.argv[3:])))
    except Exception as problem:
        sys.exit(f"Stopped ({type(problem).__name__}).")
