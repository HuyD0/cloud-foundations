"""Run in the selected web container via stdin. Binary backups go only to the private caller."""
import gzip
import json
import logging
import os
import re
import sys
import urllib.request


def snapshot(store):
    # Concurrent updates are possible while the site is online. Fail rather than
    # promoting an image after two different views of the current database.
    def read():
        return {name: sorted(store.every_row(name), key=lambda row: json.dumps(row, sort_keys=True))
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
