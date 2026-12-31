# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0", "PyYAML==6.0.3"]
# ///
"""Switch only an approved, already promoted web Beta. No DNS or public storage writes."""
import argparse
from copy import deepcopy
import fcntl
import gzip
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import beta_copy as source
import cutover as ops
from cutover import PG, ROUTE, records, restore, web
from setup import BETA, REPO, private, require, write_once

NS = web.BETA
LOGIN = NS + "-login"
ROOT = BETA.root
SNAP = ROOT / "snapshot"
JOURNAL = ROOT / "migration.json"


def profiles(course, login, revision, repo):
    require(re.fullmatch(web.SHA, revision), "Expected a reviewed infrastructure commit.")
    old = course["source"]["targetRevision"]
    for spec, name, path in [(course, NS, "workload"), (login, LOGIN, "proxy")]:
        auto = spec["syncPolicy"]["automated"]
        src = spec["source"]
        require(spec["project"] == name and spec["destination"] == {
            "server": "https://kubernetes.default.svc", "namespace": NS}
            and not spec.get("sources") and src["repoURL"] == repo and src["targetRevision"] == old
            and src["path"] == "local/course/beta/" + path and re.fullmatch(web.SHA, old)
            and auto.get("enabled", True) and auto.get("selfHeal") and auto["prune"] is (name == NS)
            and set(src) == ({"repoURL", "path", "targetRevision"} | ({"kustomize"} if name == NS else set())),
            "Check standard Beta paths, destination and pins.")
    require(set(course["source"]["kustomize"]) == {"images"}, "Unexpected Beta patches.")
    image, = course["source"]["kustomize"]["images"]
    require(re.fullmatch(re.escape(web.OVERRIDE + web.IMAGE) + web.SHA, image), "Unexpected course image.")
    after, proxy = deepcopy(course), deepcopy(login)
    after["source"].update(path=web.BETA_TABLES_PATH, targetRevision=revision)
    after["syncPolicy"]["automated"]["prune"] = False
    proxy["source"].update(path="local/course/home/proxy", targetRevision=revision)
    return after, proxy


def stopped(spec):
    result = deepcopy(spec)
    result["source"]["kustomize"]["replicas"] = [{"name": "course", "count": 0}]
    return result


def select(journal, name, before, after):
    current = ops.get("application", name)
    require(current["metadata"]["uid"] == journal[name]["uid"] and current["spec"] == before,
            "Selection changed during maintenance.")
    ops.change("application", current, [{"op": "replace", "path": "/spec", "value": after}])
    if name == NS:
        ops.wait(after, stopped="replicas" in after["source"]["kustomize"], ns=NS)
        return
    for _ in range(90):
        current = ops.get("application", LOGIN)
        require(current["spec"] == after, "Sign-in changed.")
        sync = current["status"]["sync"]
        if (sync["status"] == "Synced" and sync["revision"] == after["source"]["targetRevision"]
                and sync.get("comparedTo", {}).get("source") == after["source"]
                and current["status"]["health"]["status"] == "Healthy"):
            return
        time.sleep(3)
    raise SystemExit("Sign-in is not ready. Keep the course closed.")


def confirmed(config, commit, digest):
    alpha = web.live(web.ALPHA, config, require_home=True)
    actual = web.live(NS, config, require_home=True)
    for name, info in ((web.ALPHA, alpha), (NS, actual)):
        receipt = web.read(name + ".json")
        require(receipt.get("after") == info and (info["commit"], info["digest"]) == (commit, digest)
                and (receipt["candidate"]["commit"], receipt["candidate"]["digest"]) == (commit, digest)
                and receipt["candidate"] == web.read(web.ALPHA + ".json")["candidate"],
                "Confirm the exact tested Alpha and standard Beta promotion first.")
    web.check_source(config, receipt["candidate"])
    return actual


def settings(journal):
    return {"shared-home.json": {"revision": journal["revision"]},
            "beta-tables.json": {"revision": journal["revision"],
                                 "support": journal[NS]["spec"]["source"]["targetRevision"]}}


def switch(config, repo, commit, digest):
    revision = ops.check_origin()
    require(not any((web.BASE / name).exists() or (web.BASE / name).is_symlink()
                    for name in ("beta-tables.json", "shared-home.json")) and
            not any((ROOT / name).exists() for name in ("migration.json", "before.dump", "active")),
            "Existing operation or alternate website profile. Review before changing anything.")
    private(SNAP)
    require(private(SNAP / "revision").read_text() == commit, "Recheck the snapshot revision.")
    before = confirmed(config, commit, digest)
    web.health(NS)
    journal = dict(revision=revision, old=before)
    for name in (NS, LOGIN):
        app = ops.get("application", name)
        journal[name] = dict(spec=app["spec"], uid=app["metadata"]["uid"])
    course, login = journal[NS]["spec"], journal[LOGIN]["spec"]
    after, proxy = profiles(course, login, revision, config["foundation"])
    require(before["uid"] == journal[NS]["uid"] and course == web.selected(NS, config)[0]["spec"]
            and course["source"]["kustomize"]["images"] == [web.OVERRIDE + web.IMAGE + commit],
            "Different course image or app.")
    def names(kind):
        return set(ops.k("get", kind, "-o", "jsonpath={.items[*].metadata.name}", ns=NS).decode().split())
    require(names("networkpolicy") == {"isolated", "names", "postgres", "course", "login", "login-from-connector"}
            and names("deploy") == {"course", "postgres", "login"}
            and not (names("secret") & {"course-tables-runtime", "course-home-access"})
            and "course-home" not in names("configmap"), "Check Beta isolation or existing bootstrap.")
    ops.run("openssl", "x509", "-in", private(BETA.key), "-noout", "-checkend", "2592000")
    url = records.live_url(BETA)
    policy = source.access.load(source.POLICY)
    admins = source.access.administrators(
        source.access.load((web.BASE / "local/course/beta/private.json").resolve(strict=True)), policy)
    origin = source.home.configuration(policy["hostname"], policy["hostname"].split(".", 1)[1])
    rows = json.loads(gzip.decompress(private(SNAP / "source.json.gz").read_bytes()))
    with records.adapter(repo, commit) as module:
        store = module.TableStore(url, prefix="drill")
        try:
            permissions = source.compare(rows, records.read(store), admins)
            require(source.access.load(SNAP / "access.json") == permissions
                    and source.access.load(SNAP / "origin.json") == origin, "Access settings changed.")
            write_once(JOURNAL, source.encoded(journal))
            ops.policy(PG, PG, True, False, ns=NS)
            select(journal, NS, course, stopped(course))
            prior, dump = ops.pg_archive(ns=NS, root=ROOT)
            require(not any(prior.values()), "Existing Beta rows need reconciliation. Keep the backup.")
            ops.bootstrap(url, ns=NS)
            for resource in (origin, permissions):
                ops.k("create", "-f", "-", ns=NS, data=source.encoded(resource))
            ops.controller()
            for file, data in settings(journal).items():
                write_once(web.BASE / file, source.encoded(data))
            ops.policy(PG, ROUTE, False, False, ns=NS)
            select(journal, LOGIN, login, proxy)
            select(journal, NS, stopped(course), after)
            expected = dict(before, shared_home=True, tables=True, config=revision)
            require(web.live(NS, config) == expected, "Course selection changed.")
            web.health(NS)
            source.compare(rows, records.read(store), admins)
            tag = "trial-" + uuid.uuid4().hex
            write_once(ROOT / "trial", tag.encode())
            def trial(action):
                ops.k("exec", "-i", "deploy/course", "-c", "course", "--", "python", "-B", "-",
                      action, tag, "--beta", ns=NS, data=(HERE / "runtime.py").read_bytes())
            trial("save")
            select(journal, NS, after, stopped(after))
            select(journal, NS, stopped(after), after)
            require(web.live(NS, config) == expected, "Restart changed the approved image.")
            web.health(NS)
            trial("recover")
            name = web.backup(NS)
            archive = private(web.BASE / "backups" / NS / name).read_bytes()
            source.compare(rows, restore.recover_snapshot(archive, dump), admins)
            source.compare(rows, records.read(store), admins)
            write_once(ROOT / "verified.json", source.encoded({"backup": name, "image": expected}))
            print("Beta matched both administrators and all records after restart and restore. Access is closed.")
        finally:
            store.service.close()


def finish(config, reopen):
    journal = json.loads(private(JOURNAL).read_bytes())
    course, login = journal[NS]["spec"], journal[LOGIN]["spec"]
    after, proxy = profiles(course, login, journal["revision"], config["foundation"])
    for name in (NS, LOGIN):
        require(ops.get("application", name)["metadata"]["uid"] == journal[name]["uid"], "App changed.")
    current = ops.get("application", NS)["spec"]
    front = ops.get("application", LOGIN)["spec"]
    net = ops.get("networkpolicy", "course", ns=NS)["spec"]
    require(not net.get("ingress") and net["egress"] in ([PG], [ROUTE]) and
            not (ROOT / "active").exists(), "Inspect current writers. Do not revert user data.")
    if reopen:
        proof = json.loads(private(ROOT / "verified.json").read_bytes())
        require(current == after and front == proxy and web.live(NS, config) == proof["image"]
                and web.head(config["repo"]) == proof["image"]["commit"], "Recheck the approved image.")
        web.health(NS)
        write_once(ROOT / "active", b"tables\n")
        ops.policy(ROUTE, ROUTE, False, True, ns=NS)
        print("Protected Beta active. Public routing and old storage unchanged.")
        return
    require(current in (course, stopped(course), after, stopped(after)) and front in (login, proxy),
            "Review unrecognized Beta settings.")
    if front != login:
        select(journal, LOGIN, front, login)
    if net["egress"] == [ROUTE]:
        ops.policy(ROUTE, PG, False, False, ns=NS)
    if current != course:
        select(journal, NS, current, course)
    for file, data in settings(journal).items():
        path = web.BASE / file
        if path.exists():
            require(web.read(file) == data and not (ROOT / file).exists(), "Private pin changed.")
            path.rename(ROOT / file)
    require(web.live(NS, config) == journal["old"], "Check previous image.")
    web.health(NS)
    ops.policy(PG, PG, False, True, ns=NS)
    print("Recovered the original Beta. Retain the private files and both stores.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["move", "undo", "open"])
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--digest")
    parser.add_argument("--owner-approved", required=True, action="store_true")
    args = parser.parse_args()
    require(sys.platform == "darwin" and Path.cwd() == REPO and
            not any(os.getenv(k) for k in ("GITHUB_ACTIONS", "CI", "DOCKER_HOST", "DOCKER_CONTEXT")),
            "Use the trusted local operator session.")
    private(ROOT)
    web.check_node()
    with tempfile.NamedTemporaryFile() as cfg, (web.BASE / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not ops.installer.active() and not web.read("pending.json"), "Pause between completed releases.")
        cfg.write(ops.run("k3d", "kubeconfig", "get", "foundations"))
        cfg.flush()
        os.environ["KUBECONFIG"] = cfg.name
        require(ops.run("kubectl", "config", "current-context").strip() == b"k3d-foundations" and
                ops.run("kubectl", "config", "view", "--minify", "-o",
                    "jsonpath={.clusters[0].cluster.server}").strip() == b"https://127.0.0.1:6551",
                "Unexpected local context.")
        config = web.read("config.json")
        if args.action == "move":
            require(args.repo and re.fullmatch(web.SHA, args.commit or "") and re.fullmatch(web.ID, args.digest or ""),
                    "Pass the approved Alpha commit and image.")
            switch(config, args.repo, args.commit, args.digest)
        else:
            finish(config, args.action == "open")


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        main()
    except Exception as exc:
        sys.exit("Stopped (" + type(exc).__name__ + "). Inspect the private journal before recovery.")
