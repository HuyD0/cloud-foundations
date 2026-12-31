"""Run in the selected web container via stdin. Binary backups go only to the private caller."""
import gzip
import json
import logging
import math
import os
import re
import sys
import urllib.request


# This file also runs by itself inside the web image. Keep the copy and backup
# on the same encoding, including fields omitted by the app's every_row view.
def validate_receipts(name, row):
    if "saves" not in row:
        return
    text = row["saves"]
    if name != "docs" or type(text) is not str or len(text) > 50 * 33 - 1:
        raise ValueError("Unexpected save receipts.")
    # The writer appends uuid4().hex and retains the last 50 in order.
    items = text.split(" ")
    if (not 1 <= len(items) <= 50 or len(set(items)) != len(items)
            or not all(re.fullmatch("[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}", item) for item in items)):
        raise ValueError("Malformed save receipts.")


def entity(module, name, row):
    validate_receipts(name, row)
    expected = set(module.TABLES[name])
    if "saves" in row:
        expected.add("saves")
    if set(row) != expected:
        raise ValueError("Unexpected columns.")
    for key, kind in module.TABLES[name].items():
        value = row[key]
        if kind == "text" and type(value) is str:
            continue
        if kind == "number" and type(value) in (int, float) and math.isfinite(value):
            continue
        if kind == "whole" and type(value) is int:
            continue
        raise ValueError("Unexpected column type.")
    data = dict(row)
    if name == "lessons":
        partition, key = "lessons", module.key(row["id"])
    elif name == "board":
        partition, key = "board", module.key(row["owner"])
    else:
        partition = module.key(row["owner"])
        if name == "events":
            key = module._moment(row["at"]) + "-" + module.key(row["id"])
        else:
            key = module.key(row["week" if name == "summaries" else "path"])
    for field in ("body", "detail", "summary", "facts"):
        if field in data:
            data.update(module._pack(field, data.pop(field)))
    for field, kind in module.TABLES[name].items():
        if kind == "number":
            data[field] = float(row[field])
    return {"PartitionKey": partition, "RowKey": key, **data}


def decode_entity(module, name, item):
    row = {k: item[k] if k in item else module._unpack(k, item) for k in module.TABLES[name]}
    if "saves" in item:
        row["saves"] = item["saves"]
    # Rebuild keys and packed fields. Never silently drop an unfamiliar property.
    if entity(module, name, row) != dict(item):
        raise ValueError("Noncanonical table row.")
    return row


def table_rows(store, name):
    from drill.server import table_store

    for item in store._tables[name].list_entities(results_per_page=1000):
        yield decode_entity(table_store, name, item)


def snapshot(store):
    # Concurrent updates are possible while the site is online. Fail rather than
    # promoting an image after two different views of the current database.
    def read():
        return {name: sorted(table_rows(store, name), key=lambda row: json.dumps(row, sort_keys=True))
                for name in ("docs", "events", "lessons", "board", "summaries")}

    first = read()
    if first != read():
        raise ValueError("Busy store")
    return gzip.compress(json.dumps(first, ensure_ascii=False, allow_nan=False).encode(), mtime=0)


def trial(store, action, tag):
    from azure.core import MatchConditions
    from drill.server.table_store import key

    if not re.fullmatch("trial-[0-9a-f]{32}", tag):
        raise ValueError("Expected a temporary owner")
    one = store.for_owner(tag)
    path = "study/lesson!1"
    start, saved = {"step": "learn"}, {"step": "check"}
    if action == "save":
        if (not one.create_once(path, start) or one.update_if(path, start, saved) != saved
                or one.update_if(path, start, {"step": "other"}) is not None):
            raise ValueError("Save failed")
    elif action == "recover":
        table = store._tables["docs"]
        row = table.get_entity(key(tag), key(path))
        if row["owner"] != tag or row["path"] != path or one.get(path) != saved:
            raise ValueError("Step missing after restart")
        table.delete_entity(key(tag), key(path), etag=row.metadata["etag"],
                            match_condition=MatchConditions.IfNotModified)
        if one.get(path) is not None:
            raise ValueError("Cleanup incomplete")
    else:
        raise ValueError("Unknown trial action")


def main(action, tier="alpha"):
    from drill.server.table_store import TableStore

    url = os.environ["DRILL_DATABASE_URL"]
    prefix = {"alpha": "stca", "beta": "stcb"}[tier]
    if tier == "beta":
        import uuid
        ids = os.environ["DRILL_ADMINS"].split(",")
        if (len(ids) != 2 or len({uuid.UUID(value) for value in ids}) != 2
                or os.environ.get("DRILL_IDENTITY") != "drill.server.identity:entra_proxy"
                or os.environ.get("DRILL_COURSE_DEFAULT") != "lessons"
                or os.environ.get("DRILL_USER_HEADER") != "x-forwarded-email"
                or not os.environ.get("DRILL_HOME_ORIGIN", "").startswith("https://")):
            raise ValueError("Unexpected Beta sign-in policy")
    if (not re.fullmatch(r"https://" + prefix + r"[0-9a-f]{20}\.table\.core\.windows\.net", url)
            or os.environ.get("AZURE_TOKEN_CREDENTIALS") != "EnvironmentCredential"
            or os.environ.get("DRILL_TABLES_PREFIX") != "drill"
            or os.environ.get("HTTPS_PROXY") != "http://course-route:8128"
            or os.environ.get("DRILL_ACCESS") != "approval"
            or any(os.getenv(k) for k in ("DRILL_HOSTED_MODEL", "DRILL_HOSTED_API_KEY", "OLLAMA_MODEL"))):
        raise ValueError("Unexpected course settings")
    with urllib.request.urlopen("http://127.0.0.1:8787/api/health", timeout=3) as r:
        info = json.load(r)
    if not info.get("ok") or info.get("access") != "signed_out" or info.get("owner"):
        raise ValueError("Unexpected anonymous response")
    store = TableStore(url)
    try:
        if action == "backup" and not sys.stdout.isatty():
            sys.stdout.buffer.write(snapshot(store))
        elif action in ("save", "recover"):
            trial(store, action, sys.argv[2])
        elif action == "check":
            for client in store._tables.values():
                next(iter(client.list_entities(select=["RowKey"], results_per_page=1)), None)
            print("Course ready with Azure Tables and sign-in required. AI disabled.")
        else:
            raise ValueError("Use the private controller")
    finally:
        store.service.close()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        main(sys.argv[1], "beta" if sys.argv[-1] == "--beta" else "alpha")
    except Exception:
        sys.exit("Course storage check failed. Keep the previous version and backups.")
