# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0"]
# ///
"""Test or copy records with the private app's own encoding. Never contact the public course."""
import argparse
from contextlib import contextmanager
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import ALPHA, BETA, REPO, TABLES, expected, private, require, write_once

KEYS = {"docs": ("owner", "path"), "events": ("id",), "lessons": ("id",),
        "board": ("owner",), "summaries": ("owner", "week")}


@contextmanager
def adapter(repo, revision):
    """Use the same trusted revision as the selected image. No working tree imports."""
    require(re.fullmatch("[0-9a-f]{40}", revision), "Supply the complete reviewed image commit.")
    with tempfile.TemporaryDirectory() as tmp:
        server = Path(tmp) / "drill/server"
        server.mkdir(parents=True)
        for init in (server.parent, server):
            (init / "__init__.py").touch()
        for file in ("storage.py", "table_store.py"):
            content = subprocess.check_output(
                ["git", "-C", repo, "show", revision + ":src/drill/server/" + file],
                stderr=subprocess.DEVNULL)
            (server / file).write_bytes(content)
        sys.path.insert(0, tmp)
        try:
            from drill.server import table_store
            require(Path(table_store.__file__).parent == server and set(table_store.TABLES) == set(TABLES),
                    "Storage contract mismatch.")
            yield table_store
        finally:
            sys.path.remove(tmp)


def entity(module, name, row):
    require(set(row) == set(module.TABLES[name]), "Unexpected columns.")
    for key, kind in module.TABLES[name].items():
        value = row[key]
        if kind == "text":
            require(type(value) is str, "Unexpected text.")
        elif kind == "number":
            require(type(value) in (int, float) and math.isfinite(value), "Invalid time.")
        else:
            require(kind == "whole" and type(value) is int, "Unexpected column type.")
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


def ordered(records):
    require(set(records) == set(KEYS), "All five collections required.")
    result = {}
    for name, rows in records.items():
        def identity(row):
            return tuple(row[key] for key in KEYS[name])
        require(len({identity(r) for r in rows}) == len(rows), "Repeated record ID.")
        result[name] = sorted(rows, key=identity)
    return result


def read(store):
    return ordered({name: list(store.every_row(name)) for name in TABLES})


def copy_empty(module, store, records):
    """Only for an approved, frozen source. Refuse collisions and never replay an uncertain batch."""
    rows = ordered(records)
    batches = {}
    for name, group in rows.items():
        for row in group:
            data = entity(module, name, row)
            batches.setdefault((name, data["PartitionKey"]), []).append(data)
    for table in store._tables.values():
        require(next(iter(table.list_entities(select=["RowKey"], results_per_page=1)), None) is None,
                "Nonempty destination. Leave both stores intact.")
    for (name, _), items in batches.items():
        batch = []
        size = 0
        for item in items:
            weight = sum(len(v) * (2 if isinstance(v, bytes) else 6) for v in item.values()
                         if isinstance(v, (str, bytes))) + 4096
            require(weight <= 3_000_000, "Unrepresentable record.")
            if len(batch) >= 100 or size + weight > 3_000_000:
                store._tables[name].submit_transaction(batch)
                batch, size = [], 0
            batch.append(("create", item))
            size += weight
        if batch:
            store._tables[name].submit_transaction(batch)
    require(read(store) == rows, "Copy mismatch. Leave the original active.")


def sample(tag):
    return {
        "docs": [{"owner": tag, "path": "study/lesson!1", "body": '{"step":"learn"}', "updated_at": 12.5},
                 {"owner": tag + "b", "path": "study/lesson!1", "body": '{"step":"build"}', "updated_at": 15.25}],
        "events": [{"owner": tag, "id": tag, "at": 10.5, "kind": "step", "lesson_id": tag, "detail": "{}"}],
        "lessons": [{"id": tag, "no": "1.1", "position": 1, "title": "Practice", "phase": "A",
                     "module": "Example", "check_answer": 0}],
        "board": [{"owner": tag, "name": "Sample", "body": '{"score":1}', "updated_at": 18.25}],
        "summaries": [{"owner": tag, "week": "2025-W01", "summary": "A" * 40000,
                       "facts": '{"steps":1}', "made_at": 20.5}],
    }


def probe(module, connect):
    """Insert unique fixtures only, record successful creates and remove only those exact rows."""
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceNotFoundError
    tag = uuid.uuid4().hex
    rows = sample(tag)
    store = connect()
    created = []
    try:
        for name in TABLES:
            for row in rows[name]:
                item = entity(module, name, row)
                table = store._tables[name]
                result = table.create_entity(item)
                created.append([table, item["PartitionKey"], item["RowKey"], result["etag"]])
        for table, part, key, _ in created:
            found = table.get_entity(part, key)
            require(found.get("owner", found.get("id")) in (tag, tag + "b"), "Unexpected test owner.")
        require(store.for_owner(tag).events()[0]["kind"] == "step", "Activity did not persist.")
        summary = store._tables["summaries"].get_entity(tag, "2025-W01")
        require(module._unpack("summary", summary) == rows["summaries"][0]["summary"], "Summary mismatch.")
        path = rows["docs"][0]["path"]
        one = store.for_owner(tag)
        require(one.get(path) == {"step": "learn"}, "Start progress missing.")
        require(one.update_if(path, {"step": "learn"}, {"step": "check"}) == {"step": "check"},
                "Progress change failed.")
        created[0][3] = created[0][0].get_entity(tag, module.key(path)).metadata["etag"]
        require(one.update_if(path, {"step": "learn"}, {"step": "build"}) is None,
                "Stale update accepted.")
        again = connect()
        require(again.for_owner(tag).get(path) == {"step": "check"} and
                again.for_owner(tag + "b").get(path) == {"step": "build"}, "Progress did not survive reconnect.")
        again.service.close()
    finally:
        errors = 0
        for table, part, key, etag in reversed(created):
            try:
                table.delete_entity(part, key, etag=etag, match_condition=MatchConditions.IfNotModified)
                try:
                    table.get_entity(part, key)
                except ResourceNotFoundError:
                    continue
                errors += 1
            except Exception:
                errors += 1
        store.service.close()
        require(not errors, "Check temporary fixture cleanup. Never clear the entire store.")
    print("All five tables passed. Two owners, conditional progress, reconnect and cleanup verified.")


def live_url(target=ALPHA):
    private(target.root)
    values = json.loads(private(target.client).read_bytes())
    config = json.loads((REPO / "settings.json").read_bytes())
    require(values["account"] == expected(config, target)[1] and values["tenant"] == config["tenant_id"],
            "Refuse any other account.")
    require(not (target.root / "active").exists(), "This command is for an isolated first rehearsal.")
    require(not any(os.environ.get(k) for k in ("AZURE_CLIENT_SECRET", "AZURE_CLIENT_CERTIFICATE_PASSWORD",
            "AZURE_AUTHORITY_HOST", "AZURE_FEDERATED_TOKEN_FILE")), "Use the isolated course credential.")
    os.environ.update(AZURE_TENANT_ID=values["tenant"], AZURE_CLIENT_ID=str(uuid.UUID(values["client"])),
                      AZURE_CLIENT_CERTIFICATE_PATH=str(private(target.key)), AZURE_TOKEN_CREDENTIALS="EnvironmentCredential")
    return "https://" + values["account"] + ".table.core.windows.net"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["probe"])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--beta", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    require(not os.getenv("GITHUB_ACTIONS"), "Use the private Mac operator account.")
    with adapter(args.repo, args.revision) as module:
        url = live_url(BETA if args.beta else ALPHA)
        probe(module, lambda: module.TableStore(url, prefix="drill"))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"Stopped: {type(exc).__name__} {getattr(exc, 'status_code', '')}. Inspect privately.")
