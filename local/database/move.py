"""Copies Daily Drill's five collections into its own database: all of it, compared, or nothing at all."""
import hashlib
import json
import math

from pg import Refused, packed, require, sql, talk

PEOPLE = "/people/"


def plain(kind, value):
    """One value in a form that is equal only for the same value of the same kind."""
    if kind == "number":
        require(type(value) in (int, float) and math.isfinite(value) and float(value) == value, "A number cannot be kept exactly.")
        return float(value).hex()
    require(type(value) is (int if kind == "whole" else str), "A value is not the kind its column expects.")
    return value


def form(columns, records):
    """`columns` is Daily Drill's own list of collections and columns. Anything more or less stops the move."""
    require(set(records) == set(columns), "A collection is missing, or there is one too many.")
    result = {}
    for name, kinds in columns.items():
        rows = []
        for row in records[name]:
            # Azure notes the last saves beside a document, to recognise one sent twice while it is under way. The app is
            # stopped by now, and PostgreSQL needs no such note, so this one field is left behind on purpose.
            require(set(row) - ({"saves"} if name == "docs" else set()) == set(kinds), "A column is missing, or there is one too many.")
            rows.append([plain(kind, row[column]) for column, kind in kinds.items()])
        result[name] = sorted(rows, key=json.dumps)
    return result


def read(t, columns):
    """Everything in the new database, in the same form."""
    records = {}
    for name, kinds in columns.items():
        fields = ", ".join(f"'{c}', \"{c}\"" for c in kinds)
        records[name] = json.loads(t.run(f"SELECT coalesce(json_agg(json_build_object({fields})), '[]') FROM drill.{name}"))
    return records


def decisions(records):
    """Who was let in or removed: one entry a person, without the visits that change every day."""
    found = {}
    for row in records["docs"]:
        if row["path"].startswith(PEOPLE):
            require(row["owner"] == "local", "A person's record is in an unexpected place.")
            person = json.loads(row["body"])
            # A person nobody decided about yet is waiting, and keeps any request they made.
            found[row["path"]] = {key: person.get(key) for key in ("key", "state", "out", "ai", "requested_at")}
    return found


def must_match(wanted, found):
    require(wanted == found, "The copy is not the same. It was undone.")


def still_the_same(wanted, found):
    require(wanted == found, "The old store changed during the move. Something is still saving there. The copy was undone.")


def must_be_new(t):
    require(t.run("SELECT to_regnamespace('drill') IS NULL") == "t", "The new database already holds something. Nothing was changed.")


def copy(kube, db, login, ddl, columns, source, step=lambda name: None):
    """`source()` reads the old store. The tables are made, filled and compared in one go, so a stop at any point leaves nothing."""
    records = source()
    wanted = form(columns, records)
    with talk(kube, db) as t:
        t.run("BEGIN ISOLATION LEVEL REPEATABLE READ")
        must_be_new(t)
        t.run(f"CREATE SCHEMA drill AUTHORIZATION {login}; SET LOCAL ROLE {login}; SET LOCAL search_path = drill; {ddl}; "
              "RESET ROLE; RESET search_path")
        made = json.loads(t.run("SELECT coalesce(json_object_agg(relname, pg_get_userbyid(relowner)), '{}') FROM pg_class "
                                "WHERE relkind = 'r' AND relnamespace = 'drill'::regnamespace"))
        require(made == dict.fromkeys(columns, login), "The app's own tables are not the ones expected.")
        for name, kinds in columns.items():
            fields = ", ".join(f'"{c}"' for c in kinds)
            rows = [{c: row[c] for c in kinds} for row in records[name]]
            for start in range(0, len(rows), 200):
                text = json.dumps(rows[start:start + 200], allow_nan=False)
                t.run(f"INSERT INTO drill.{name} ({fields}) SELECT {fields} FROM json_populate_recordset(NULL::drill.{name}, {packed(text)}::json)")
            step(name)
        must_match(wanted, form(columns, read(t, columns)))
        still_the_same(wanted, form(columns, source()))
        t.run("COMMIT")
    return {name: len(rows) for name, rows in wanted.items()}


def contents(kube, db, columns):
    with talk(kube, db) as t:
        t.run("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return read(t, columns)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


__all__ = ["Refused", "contents", "copy", "decisions", "digest", "form", "read", "sql"]
