# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0", "PyYAML==6.0.3"]
# ///
"""One private Alpha switch. No Beta commands, DNS changes or database removal."""
import argparse
import base64
from copy import deepcopy
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent))
import install_release as installer
import records
import release as web
import restore
from setup import KEY, REPO, ROOT, TABLES, private, require, write_once

NS = web.ALPHA
CHOICE = web.BASE / "alpha-tables.json"
JOURNAL = ROOT / "migration.json"
STOP = ROOT / "active"
PG = {"to": [{"podSelector": {"matchLabels": {"app": "postgres"}}}],
      "ports": [{"port": 5432, "protocol": "TCP"}]}
ROUTE = {"to": [{"podSelector": {"matchLabels": {"app": "course-route"}}}],
         "ports": [{"port": 8128, "protocol": "TCP"}]}
LOGIN = [{"from": [{"podSelector": {"matchLabels": {"app": "login"}}}],
          "ports": [{"port": 8787, "protocol": "TCP"}]}]


def run(*args, data=None, timeout=100):
    return subprocess.run(args, input=data, capture_output=True, check=True, timeout=timeout).stdout


def k(*args, data=None, ns=NS):
    return run("kubectl", "--request-timeout=60s", "-n", ns, *args, data=data)


def get(kind, name, *, ns=NS):
    return json.loads(k("get", kind, name, "-o", "json", ns="argocd" if kind == "application" else ns))


def change(kind, obj, changes, *, ns=NS):
    metadata = obj["metadata"]
    tests = [{"op": "test", "path": "/metadata/" + key, "value": metadata[key]}
             for key in ("uid", "resourceVersion")]
    k("patch", kind, metadata["name"], "--type=json", "--patch-file=/dev/stdin",
      data=json.dumps(tests + changes).encode(), ns="argocd" if kind == "application" else ns)


def policy(old, new, was_open, open_now, *, ns=NS):
    obj = get("networkpolicy", "course", ns=ns)
    spec = obj["spec"]
    require(spec["podSelector"] == {"matchLabels": {"app": "course"}}
            and set(spec["policyTypes"]) == {"Ingress", "Egress"}
            and spec.get("ingress", []) == (LOGIN if was_open else []) and spec["egress"] == [old],
            "Unexpected source policy. Inspect the course.")
    change("networkpolicy", obj, [
        {"op": "add", "path": "/spec/ingress", "value": LOGIN if open_now else []},
        {"op": "replace", "path": "/spec/egress", "value": [new]}], ns=ns)


def profiles(before, revision):
    """Keep the same app image. Freeze via Argo, never by fighting self-heal."""
    src = before["source"]
    expected = yaml.safe_load((HERE.parent / "alpha-readiness.yaml").read_text())["spec"]["source"]["kustomize"]
    require(src["path"] == "local/course/workload" and set(src["kustomize"]) == {"images", "patches"}
            and src["kustomize"]["patches"] == expected["patches"]
            and before["syncPolicy"]["automated"]["prune"] is True, "Review the initial Alpha profile.")
    frozen = deepcopy(before)
    frozen["source"]["kustomize"]["replicas"] = [{"name": "course", "count": 0}]
    after = deepcopy(before)
    after["source"].update(path=web.TABLES_PATH, targetRevision=revision,
                           kustomize={"images": src["kustomize"]["images"]})
    after["syncPolicy"]["automated"]["prune"] = False
    return frozen, after


def select(journal, old, new):
    app = get("application", NS)
    require(app["metadata"]["uid"] == journal["uid"] and app["spec"] == old, "Alpha selection changed.")
    change("application", app, [{"op": "replace", "path": "/spec", "value": new}])


def wait(spec, *, stopped=False, ns=NS):
    for _ in range(90):
        app = get("application", ns)
        require(app["spec"] == spec, "Course changed during rollout.")
        sync = app.get("status", {}).get("sync", {})
        if sync.get("status") == "Synced" and sync.get("comparedTo", {}).get("source") == spec["source"]:
            if stopped:
                if (get("deploy", "course", ns=ns)["spec"]["replicas"] == 0
                        and not k("get", "pods", "-l", "app=course", "-o", "name", ns=ns).strip()):
                    return
            elif (app["status"]["health"]["status"] == "Healthy"
                  and get("deploy", "course", ns=ns)["status"].get("readyReplicas") == 1):
                return
        time.sleep(3)
    raise SystemExit("Timed out. Keep access closed and inspect the migration journal.")


def bootstrap(url, *, ns=NS):
    from setup import ALPHA, BETA
    target = {web.ALPHA: ALPHA, web.BETA: BETA}[ns]
    client = json.loads(private(target.client).read_bytes())
    values = {"identity": private(target.key).read_bytes(), "client": client["client"].encode(),
              "tenant": client["tenant"].encode(), "endpoint": url.encode()}
    secret = dict(apiVersion="v1", kind="Secret", type="Opaque", immutable=True,
                  metadata=dict(name="course-tables-runtime", namespace=ns),
                  data={name: base64.b64encode(data).decode() for name, data in values.items()})
    rule = yaml.safe_load((HERE / "route-policy.yaml").read_bytes())
    rule["metadata"]["namespace"] = ns
    for obj in (secret, rule):
        k("create", "-f", "-", data=json.dumps(obj).encode(), ns=ns)


def pg_archive(*, ns=NS, root=ROOT):
    def sql(query):
        return k("exec", "-i", "deploy/postgres", "--", *restore.PSQL, data=query, ns=ns)

    require(not sql(b"SELECT 1 FROM pg_stat_activity WHERE datname=current_database() "
                    b"AND pid<>pg_backend_pid() AND backend_type='client backend';").strip(),
            "Other database sessions are present.")
    actual = sql(b"SELECT tablename FROM pg_tables WHERE schemaname='drill' ORDER BY tablename;")
    require(actual.decode().splitlines() == sorted(TABLES), "Unexpected source tables.")
    archive = k("exec", "deploy/postgres", "--", *restore.DUMP, ns=ns)
    write_once(root / "before.dump", archive)
    rows = restore.restored(archive)
    require(rows == records.ordered(json.loads(sql(restore.EXPORT))), "Source and restored dump differ.")
    return rows, archive


def controller():
    # Replace only the reviewed storage-aware files, keeping the existing app rules and timer.
    for source in ("release.py", "control.sh", "tables/runtime.py"):
        target = web.BASE / (source if source == "release.py" else "local/course/" + source)
        installer.put(target, (HERE.parent / source).read_bytes(), False, 0o700 if source.endswith(".sh") else 0o600)


def check_origin():
    revision = run("git", "rev-parse", "HEAD").decode().strip()
    remote = run("git", "ls-remote", web.read("config.json")["foundation"], "refs/heads/main").decode().split()[0]
    require(revision == remote and not run("git", "status", "--porcelain").strip(),
            "Use a clean checkout of published main.")
    return revision


def inspect_alpha(config, commit):
    require(not web.read("pending.json") and not CHOICE.exists()
            and not any((ROOT / name).exists() for name in ("active", "migration.json", "before.dump")),
            "Check existing deployment, recovery or storage selection.")
    current = web.live(NS, config)
    require(current["commit"] == commit and current == web.read(NS + ".json").get("after"),
            "Check the running image against the last successful release.")
    require(not k("get", "secret", "course-tables-runtime", "--ignore-not-found", "-o", "name").strip(),
            "Existing storage credential. Inspect before proceeding.")
    require(set(k("get", "networkpolicy", "-o", "jsonpath={.items[*].metadata.name}").decode().split())
            == {"course", "names", "isolated", "postgres", "login"}, "Review Alpha network policies.")
    require(set(k("get", "deploy", "-o", "jsonpath={.items[*].metadata.name}").decode().split())
            == {"course", "login", "postgres"}, "Unexpected Alpha workload.")
    folder = web.BASE / "backups" / NS
    require(not folder.is_symlink() and len(list(folder.iterdir())) < 12
            and sum(x.stat().st_size for x in folder.iterdir()) < 2 * 1024**3,
            "Check available backup slots before switching.")
    web.health(NS)
    app = get("application", NS)
    require(app["metadata"]["uid"] == current["uid"] and app["spec"] == web.selected(NS, config)[0]["spec"],
            "Application changed.")
    profiles(app["spec"], current["config"])
    require(app["spec"]["source"]["targetRevision"] == current["config"]
            and app["spec"]["source"]["kustomize"]["images"] == [web.OVERRIDE + web.IMAGE + commit],
            "Alpha changed during preflight.")
    return {"uid": current["uid"], "before": app["spec"], "old": current}


def move(config, repo, commit, revision):
    journal = inspect_alpha(config, commit)
    before = journal["before"]
    # Check recovery images and backups before interrupting service.
    restore.docker("image", "inspect", "--format", "{{.Id}}", restore.POSTGRES)
    frozen, after = profiles(before, revision)
    run("openssl", "x509", "-in", private(KEY), "-noout", "-checkend", "2592000")
    url = records.live_url()
    with records.adapter(repo, commit) as module:
        store = module.TableStore(url)
        try:
            require(all(next(iter(t.list_entities(select=["RowKey"], results_per_page=1)), None) is None
                        for t in store._tables.values()), "Expected an empty Alpha destination.")
            write_once(JOURNAL, json.dumps(dict(journal, revision=revision)).encode())
            policy(PG, PG, True, False)
            select(journal, before, frozen)
            wait(frozen, stopped=True)
            rows, dump = pg_archive()
            print("Source stopped. Private dump restored and compared.", flush=True)
            records.copy_empty(module, store, rows)
            print("All five collections match.", flush=True)
            bootstrap(url)
            policy(PG, ROUTE, False, False)
            choice = dict(revision=revision, support=before["source"]["targetRevision"])
            controller()
            write_once(CHOICE, json.dumps(choice).encode())
            select(journal, frozen, after)
            wait(after)
            expected = dict(journal["old"], tables=True, config=revision)
            require(web.live(NS, config) == expected, "Unexpected live image.")
            web.health(NS)
            require(records.read(store) == rows, "Unexpected changes on start.")
            tag = "trial-" + uuid.uuid4().hex
            write_once(ROOT / "trial", tag.encode())
            def trial(action):
                k("exec", "-i", "deploy/course", "-c", "course", "--", "python", "-B", "-", action, tag,
                  data=(HERE / "runtime.py").read_bytes())
            trial("save")
            # Restart the course pod using an Argo scale down and up. Traffic remains blocked.
            paused = deepcopy(after)
            paused["source"]["kustomize"]["replicas"] = [{"name": "course", "count": 0}]
            select(journal, after, paused)
            wait(paused, stopped=True)
            select(journal, paused, after)
            wait(after)
            require(web.live(NS, config) == expected, "Unexpected restarted image.")
            web.health(NS)
            trial("recover")
            name = web.backup(NS)
            copy = private(web.BASE / "backups" / NS / name).read_bytes()
            require(restore.recover_snapshot(copy, dump) == rows == records.read(store),
                    "Restored backup differs. Keep the site closed.")
            write_once(ROOT / "verified.json", json.dumps({"backup": name, "image": expected}).encode())
            print("Restart and backup restore verified. Alpha is still closed.")
        finally:
            store.service.close()


def finish(config, reopen):
    journal = json.loads(private(JOURNAL).read_bytes())
    before = journal["before"]
    frozen, after = profiles(before, journal["revision"])
    require(not STOP.exists() and not STOP.is_symlink() and not web.read("pending.json"), "Reconcile any new writes before recovery.")
    current = get("application", NS)
    require(current["metadata"]["uid"] == journal["uid"], "Different Argo application.")
    if reopen:
        proof = json.loads(private(ROOT / "verified.json").read_bytes())
        require(current["spec"] == after and web.live(NS, config) == proof["image"], "Recheck Alpha.")
        web.health(NS)
        require(proof["image"]["commit"] == journal["old"]["commit"]
                and proof["image"]["digest"] == journal["old"]["digest"], "Original app image changed.")
        # Disable the initial probe and the automatic old-data rollback before admitting writes.
        write_once(STOP, b"tables\n")
        policy(ROUTE, ROUTE, False, True)
        print("Alpha reopened on Tables. The PostgreSQL source is retained.")
        return
    current_policy = get("networkpolicy", "course")["spec"]
    require(not current_policy.get("ingress") and current_policy["egress"] in ([PG], [ROUTE]),
            "Check maintenance isolation first.")
    selected = current["spec"]
    paused = deepcopy(after)
    paused["source"]["kustomize"]["replicas"] = [{"name": "course", "count": 0}]
    require(selected in (before, frozen, after, paused), "Unrecognized application state.")
    if selected != before:
        select(journal, selected, before)
    if current_policy["egress"] == [ROUTE]:
        policy(ROUTE, PG, False, False)
    if CHOICE.exists():
        require(json.loads(private(CHOICE).read_bytes()) == {
            "revision": journal["revision"], "support": before["source"]["targetRevision"]}, "Selection changed.")
        CHOICE.rename(ROOT / "rolled-back.json")
    wait(before)
    require(web.live(NS, config) == journal["old"], "Previous image not restored.")
    web.health(NS)
    policy(PG, PG, False, True)
    print("Original PostgreSQL site restored. Keep the private journal and both copies for review.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["inspect", "move", "open", "undo"])
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--owner-approved", action="store_true")
    args = parser.parse_args()
    require(sys.platform == "darwin" and Path.cwd() == REPO and not os.getenv("GITHUB_ACTIONS")
            and not os.getenv("CI") and not os.getenv("DOCKER_HOST") and not os.getenv("DOCKER_CONTEXT"),
            "Use the trusted Mac only.")
    private(ROOT)
    web.check_node()
    with tempfile.NamedTemporaryFile() as cfg, (web.BASE / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cfg.write(run("k3d", "kubeconfig", "get", "foundations"))
        cfg.flush()
        os.environ["KUBECONFIG"] = cfg.name
        require(run("kubectl", "config", "current-context").strip() == b"k3d-foundations" and
                run("kubectl", "config", "view", "--minify", "-o",
                    "jsonpath={.clusters[0].cluster.server}").strip() == b"https://127.0.0.1:6551",
                "Unexpected local context.")
        config = web.read("config.json")
        if args.action == "inspect":
            inspect_alpha(config, args.commit)
            print("Current Alpha image, database, access check and recovery protections verified.")
            return
        require(args.owner_approved and not installer.active(), "Require owner consent and paused release controller.")
        if args.action == "move":
            require(args.repo and re.fullmatch(web.SHA, args.commit or ""), "Provide the reviewed app commit.")
            move(config, args.repo, args.commit, check_origin())
        else:
            finish(config, args.action == "open")


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        main()
    except Exception as error:
        sys.exit(f"Stopped ({type(error).__name__}). Inspect the private journal. Do not replay writes.")
