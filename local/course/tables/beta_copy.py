# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0"]
# ///
"""One bounded snapshot for an offline Beta. The public account has a read path only."""
import argparse
import gzip
import json
import logging
import os
from pathlib import Path
import re
import runpy
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent / "home"))
sys.path.insert(2, str(HERE.parent))
import access
import records
import release as web
import settings as home
from setup import ALPHA, BETA, REPO, TABLES, expected, private, require, run, write_once

MAX_BYTES = 4 * 1024 * 1024
WEB = Path.home() / "Library/Application Support/foundations-web"
POLICY = WEB.parent / "foundations-course-access/policy.json"


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def roster(rows, admins):
    """Compute the lesson-only default for comparison. Never rewrite a stored decision."""
    result = []
    for row in rows["docs"]:
        if not row["path"].startswith("/people/"):
            continue
        require(row["owner"] == "local", "Review the People partition.")
        item = json.loads(row["body"], object_pairs_hook=access.unique)
        state = item.get("state")
        if state is None:
            state = "waiting" if "out" in item else "approved"
        result.append([row["path"], item["key"], state])
    known = set(access.people(result, admins)) | admins
    # A record without a matching identity needs review, never an inferred approval.
    for collection in rows.values():
        for row in collection:
            owner = row.get("owner", "local")
            require(owner == "local" or owner in known, "Reconcile a missing account before continuing.")
    return result


def compare(before, after, admins):
    # Includes tutor allowances, previous refusals, request timestamps and all saved progress.
    require(encoded(records.ordered(before)) == encoded(records.ordered(after)), "Snapshot mismatch.")
    return access.manifest(admins, roster(before, admins), roster(after, admins))


def source_info(apps, policy, settings):
    app, = (a for a in apps if policy["hostname"] in (a["hosts"] or []))
    env = access.unique([(e["name"], e.get("value")) for e in app["env"]])
    require(env.get("DRILL_USER_HEADER") == "x-ms-client-principal-id"
            and env.get("DRILL_ACCESS") == "approval" and env.get("DRILL_COURSE_DEFAULT") == "lessons"
            and not any(env.get(key) for key in ("DRILL_ADMIN_ROLE", "DRILL_IDENTITY"))
            and env.get("DRILL_OWNER", "local") == "local"
            and sorted(re.split(r"[,\s]+", env["DRILL_ADMINS"].strip())) == sorted(policy["admins"]),
            "Recheck the source access policy before copying.")
    origin = home.configuration(policy["hostname"], policy["hostname"].split(".", 1)[1])
    require(env["DRILL_HOME_ORIGIN"] == origin["data"]["origin"], "Check the homepage origin.")
    remote = env["DRILL_DATABASE_URL"].rstrip("/")
    prefix = env.get("DRILL_TABLES_PREFIX", "drill")
    endpoint = re.fullmatch(r"https://([a-z0-9]{3,24})\.table\.core\.windows\.net", remote)
    require(endpoint and re.fullmatch("[a-zA-Z][a-zA-Z0-9]{0,40}", prefix)
            and endpoint[1] not in {expected(settings, tier)[1] for tier in (ALPHA, BETA)},
            "Expected the separate website table account.")
    return remote, prefix, origin


def bounded(service, prefix, module):
    result = {name: [] for name in TABLES}
    pages = total = size = 0
    for name in TABLES:
        reader = service.get_table_client(prefix + name)
        iterator = reader.list_entities(results_per_page=100).by_page()
        while True:
            pages += 1
            require(pages <= 100, "Page limit reached.")
            for entity in next(iterator):
                row = {k: entity[k] if k in entity else module._unpack(k, entity) for k in module.TABLES[name]}
                # Reject extra fields as well as key errors so nothing gets silently dropped.
                require(records.entity(module, name, row) == dict(entity), "Noncanonical source row.")
                total += 1
                size += len(encoded(row))
                require(total <= 10_000 and size <= MAX_BYTES, "Review snapshot size.")
                result[name].append(row)
            if not iterator.continuation_token:
                break
    require(result["docs"] and len(encoded(result)) <= MAX_BYTES, "Empty or oversized snapshot.")
    return records.ordered(result)


def confirmed(config, commit, digest, *, migrated=None):
    """Require the original promotion, even after Beta changes its storage profile."""
    require(re.fullmatch(web.SHA, commit) and re.fullmatch(web.ID, digest), "Check the approved image.")
    alpha = web.read(web.ALPHA + ".json")
    beta = web.read(web.BETA + ".json")
    job = alpha["candidate"]
    require(job == beta["candidate"] and (job["commit"], job["digest"]) == (commit, digest),
            "Confirm the exact tested Alpha and standard Beta promotion first.")
    for name, receipt in ((web.ALPHA, alpha), (web.BETA, beta)):
        expected = receipt.get("after", {})
        require((expected.get("commit"), expected.get("digest")) == (commit, digest),
                "Wrong promotion receipt.")
        if name == web.BETA and migrated is not None:
            require(expected == migrated["old"], "Previous Beta selection changed.")
            expected = dict(expected, shared_home=True, tables=True, config=migrated["revision"])
        actual = web.live(name, config, require_home=True)
        require(actual == expected, "Running site differs from the approved selection.")

    repo = config["repo"]
    main = web.head(repo)
    newer = None
    if main != commit:
        web.same_website(repo, commit, main)
        verify = runpy.run_path(str(web.BASE / "premerge.py"))["verify"]
        newer = (main, web.main_checks(repo, main, verify))
    web.check_source(config, job, newer=newer)
    return actual


def copy(repo, revision, digest):
    import fcntl
    web.check_node()
    with (web.BASE / "controller.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not web.read("pending.json"), "Resolve the pending release before copying.")
        confirmed(web.read("config.json"), revision, digest)
        copy_data(repo, revision)


def copy_data(repo, revision):
    from azure.data.tables import TableServiceClient
    from azure.identity import AzureCliCredential
    import subprocess
    require(re.fullmatch("[a-f0-9]{40}", revision) and
            subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip() == revision,
            "Use the exact reviewed app checkout.")
    settings = json.loads((REPO / "settings.json").read_bytes())
    tenant = settings["tenant_id"]
    subscription = settings["subscription_id"]
    login = json.loads(run("az", "account", "show", "--query", "[tenantId,id]", "-o", "json"))
    require(login == [tenant, subscription], "Wrong Azure directory or subscription.")
    policy = access.load(POLICY)
    admins = access.administrators(access.load((WEB / "local/course/beta/private.json").resolve(strict=True)), policy)
    names = ("USER_HEADER", "ACCESS", "COURSE_DEFAULT", "ADMIN_ROLE", "IDENTITY", "OWNER",
             "ADMINS", "HOME_ORIGIN", "DATABASE_URL", "TABLES_PREFIX")
    fields = " || ".join(f"name=='DRILL_{key}'" for key in names)
    query = ("[].{hosts:properties.configuration.ingress.customDomains[].name,"
             "env:properties.template.containers[0].env[?" + fields + "].{name:name,value:value}}")
    apps = json.loads(run("az", "containerapp", "list", "--subscription", subscription,
                          "--query", query, "--only-show-errors", "-o", "json"))
    source, prefix, origin = source_info(apps, policy, settings)
    url = records.live_url(BETA)
    require(source != url, "Source and destination cannot match.")
    folder = private(BETA.root) / "snapshot"
    folder.mkdir(mode=0o700)
    with records.adapter(repo, revision) as module:
        # Avoid TableStore for the source. Its constructor attempts to create tables.
        with AzureCliCredential(tenant_id=tenant) as identity, TableServiceClient(
                source, credential=identity, retry_total=0, connection_timeout=5, read_timeout=20) as reader:
            rows = bounded(reader, prefix, module)
            roster(rows, admins)
            require(encoded(rows) == encoded(bounded(reader, prefix, module)),
                    "Source changed during comparison. Do not open Beta.")
        write_once(folder / "source.json.gz", gzip.compress(encoded(rows), mtime=0))
        destination = module.TableStore(url, prefix="drill")
        try:
            records.copy_empty(module, destination, rows)
            permissions = compare(rows, records.read(destination), admins)
            write_once(folder / "access.json", encoded(permissions))
            write_once(folder / "origin.json", encoded(origin))
            write_once(folder / "revision", revision.encode())
        finally:
            destination.service.close()
    print("Five collections matched, including access and progress. Two administrators. Beta remains offline from this copy.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--approved-snapshot", action="store_true", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    require(not os.getenv("GITHUB_ACTIONS"), "Use the private operator session.")
    try:
        copy(args.repo, args.revision, args.digest)
    except Exception as exc:
        sys.exit("Beta preparation stopped (" + type(exc).__name__ + "). Keep both stores and review privately.")
