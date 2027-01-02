# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0", "PyYAML==6.0.3"]
# ///
"""Practise the shared database's setup and Daily Drill's move, with made-up people, in a cluster that is removed afterwards.

It uses the real files, the real setup and move code, and Daily Drill's own image. It never reads the Mac's own cluster,
opens no port except one for the made-up Azure store, and downloads nothing. A small stand-in plays Argo CD.

    make database-rehearse COURSE_REPO=/path/to/daily-drill COURSE_REVISION=full-commit
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "local/database"), str(ROOT / "local/course/tables"), str(ROOT / "local/course")]
import control
import cutover as ops
import alpha
import move as copying
import pg
import records
import runtime

K3S = "rancher/k3s:v1.35.12-k3s1@sha256:e3b28e9af06f7e25ca4a056d340ef52ca43d47f85b68455b723d72ef4e96a49a"
POSTGRES = "postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"
AZURITE = "mcr.microsoft.com/azure-storage/azurite@sha256:c26024d62bf4a5b88a40968afd217234c00e1fc9a4790dc6105d1ca7979f6eec"
MARK = "shared-database-rehearsal"
PG_HERE, SLEEPER = "local.invalid/rehearsal-postgres:test", "local.invalid/rehearsal-sleeper:test"
ADMIN, ZOE, SAM, NEW = "admin@made-up.invalid", "zoe@made-up.invalid", "sam@made-up.invalid", "new@made-up.invalid"
REPO, OLD_PIN, NEW_PIN, SUPPORT = "https://example.invalid/source.git", "a" * 40, "b" * 40, "c" * 40


def say(*words):
    print(f"{time.monotonic() - BEGAN:5.0f}s ", *words, flush=True)


def expect(good, problem):
    if not good:
        raise AssertionError(problem)


def refused(action, *kinds):
    try:
        action()
    except kinds as no:
        return str(no)
    raise AssertionError("This should have been refused.")


def docker(*args, data=None, timeout=240):
    done = subprocess.run(["docker", "--context", "desktop-linux", *args], input=data, capture_output=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError(f"docker {args[0]}: " + done.stderr.decode(errors="replace")[-400:])
    return done.stdout


@contextmanager
def container(*args):
    made = docker("run", "-d", "--pull=never", "--label", MARK, *args).decode().strip()
    try:
        yield made
    finally:
        docker("rm", "-fv", made)


@contextmanager
def images(repo, revision):
    """Daily Drill's newest local image with exactly the source of `revision`, a renamed PostgreSQL, and one that only sleeps."""
    base = docker("image", "ls", "local.invalid/daily-drill", "--format", "{{.Repository}}:{{.Tag}}").decode().split()[0]
    app = "local.invalid/rehearsal-daily-drill:test"  # never the name a release uses
    made = []
    try:
        for name, source, changes in ((SLEEPER, POSTGRES, ["ENTRYPOINT [\"sleep\", \"infinity\"]", "CMD []"]), (app, base, [])):
            box = docker("create", "--label", MARK, "--pull=never", source).decode().strip()
            try:
                if name == app:
                    code = subprocess.run(["git", "-C", repo, "archive", revision, "src"], check=True, capture_output=True).stdout
                    docker("cp", "-", box + ":/app", data=code)
                docker("commit", *(word for change in changes for word in ("--change", change)), box, name)
                made.append(name)
            finally:
                docker("rm", "-fv", box)
        docker("tag", POSTGRES, PG_HERE)
        made.append(PG_HERE)
        yield app
    finally:
        for name in made:
            docker("rmi", name)


class Loud(pg.Kube):
    """The real one never repeats what the cluster said, because it may quote a secret. Here everything is made up."""
    last = b""

    def run(self, *args, **kwargs):
        real = subprocess.run

        def listen(*a, **k):
            done = real(*a, **k)
            if done.returncode and threading.current_thread() is threading.main_thread():
                Loud.last = done.stderr or b""
            return done
        with patch.object(pg.subprocess, "run", listen):
            return super().run(*args, **kwargs)


@contextmanager
def cluster(app):
    with container("--privileged", "--memory", "2g", "--tmpfs", "/run", "--tmpfs", "/var/run", K3S, "server",
                   "--disable=traefik,servicelb,metrics-server,local-storage,coredns", "--pause-image", SLEEPER) as box:
        kube = Loud("docker", "--context", "desktop-linux", "exec", "-i", box, "kubectl")
        for _ in range(90):
            try:
                if b"Ready" in kube.run("get", "nodes", "--no-headers"):
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(1)
        saved = subprocess.Popen(["docker", "--context", "desktop-linux", "save", app, PG_HERE, SLEEPER], stdout=subprocess.PIPE)
        subprocess.run(["docker", "--context", "desktop-linux", "exec", "-i", box, "ctr", "-n", "k8s.io", "images", "import", "-"],
                       stdin=saved.stdout, stdout=subprocess.DEVNULL, check=True, timeout=240)
        expect(saved.wait() == 0, "The images were not handed over.")
        docker("exec", box, "sh", "-c", "mkdir -p /disk && chown 70:70 /disk && chmod 700 /disk")
        yield kube


@contextmanager
def azure():
    """Microsoft's own stand-in for Azure tables, in memory."""
    with container("-p", "127.0.0.1::10002", AZURITE, "azurite-table", "--silent", "--inMemoryPersistence", "--tableHost", "0.0.0.0") as box:
        where = docker("port", box, "10002/tcp").decode().strip()
        key = docker("exec", box, "node", "-p", "require('./dist/src/common/utils/constants').EMULATOR_ACCOUNT_KEY.toString('base64')")
        with patch.dict(os.environ, AZURITE_KEY=key.decode().strip()):
            yield f"http://{where}/devstoreaccount1"


def rendered(path, image=None, **changes):
    """What Argo CD would apply, with the images this throwaway cluster holds."""
    text = subprocess.run(["kubectl", "kustomize", str(ROOT / path)], check=True, capture_output=True, text=True).stdout
    items = [item for item in yaml.safe_load_all(text.replace(POSTGRES, PG_HERE)) if item]
    for item in items:
        for box in item.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []) if item["kind"] == "Deployment" else []:
            if box["image"].startswith("local.invalid/course:") and image:
                box["image"] = image
            box["imagePullPolicy"] = "Never"
    return items


class Argo(threading.Thread):
    """Plays Argo CD for one app: applies what the chosen folder holds, removes what is gone, and reports back."""

    def __init__(self, kube, app):
        super().__init__(daemon=True)
        self.kube, self.app, self.end, self.kinds = kube, app, threading.Event(), {}

    def run(self):
        done = None
        while not self.end.wait(0.5):
            try:
                found = self.kube.get("applications.argoproj.io", "local-course", ns="argocd")
                spec = found["spec"]
                if spec != done:
                    self.apply(spec)
                    done = spec
                deploy = self.kube.get("deployment", "course", ns="local-course")
                ready = deploy["status"].get("readyReplicas", 0) == deploy["spec"]["replicas"] and \
                    deploy["status"].get("observedGeneration") == deploy["metadata"]["generation"]
                status = {"sync": {"status": "Synced", "revision": spec["source"]["targetRevision"], "comparedTo": {"source": spec["source"]}},
                          "health": {"status": "Healthy" if ready else "Progressing"}}
                if found.get("status") != status:
                    self.kube.run("patch", "applications.argoproj.io", "local-course", "--type=json", "-p",
                                  json.dumps([{"op": "add", "path": "/status", "value": status}]), ns="argocd")
            except subprocess.CalledProcessError:
                continue

    def apply(self, spec):
        source = spec["source"]
        items = rendered(source["path"], self.app)
        for item in items:
            if item["kind"] == "Deployment" and item["metadata"]["name"] == "course":
                item["spec"]["replicas"] = next((r["count"] for r in source["kustomize"].get("replicas", [])), 1)
            if item["kind"] == "Deployment" and source["path"] == ops.web.TABLES_PATH:  # real Azure is out of reach here, so this only stands there
                body = item["spec"]["template"]["spec"]
                admins = [e for e in body["containers"][0].get("env", []) if e["name"] in ("DRILL_ADMINS", "DRILL_DATABASE_URL", "DRILL_TABLES_PREFIX")]
                body["containers"] = [{"name": body["containers"][0]["name"], "env": admins, "image": SLEEPER, "imagePullPolicy": "Never",
                                       "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]
                body["volumes"] = []
                body["terminationGracePeriodSeconds"] = 1
        for item in items:
            self.kube.run("apply", "-f", "-", data=json.dumps(item).encode(), ns="local-course")
        now = {(item["kind"], item["metadata"]["name"]) for item in items}
        for kind, name in set(self.kinds) - now if spec["syncPolicy"]["automated"]["prune"] else ():
            self.kube.run("delete", kind, name, ns="local-course")
        self.kinds = dict.fromkeys(now)


def made_up(module, store):
    """People and progress written through Daily Drill's own code for Azure tables."""
    for n in range(12):
        one = store.for_owner(f"learner-{n:02}@made-up.invalid")
        one.set("data/users/local/progress", {"step": n, "note": "Zoë said “déjà vu” 🦊 \\ ' \n%s \u0000"})
        one.update("data/users/local/progress", {"done": [n, n / 3]})
        one.add("usage/today", "hosted", {"calls": n})
        one.log("step", f"lesson-{n}", took=n / 7)
        one.board_set(f"Learner {n}", {"week": n})
    store.for_owner("learner-01@made-up.invalid").set("study/long", {"text": "x" * 90000})
    store.for_owner("learner-01@made-up.invalid").save_note("2026-W52", "Long note. " * 9000, {"steps": 1}, 1766900000.123456)
    store.for_owner(ZOE).board_set("Zoë", {"week": 3})
    store.for_owner("local").set("/shopping-requests/zoe-connector", {"state": "connected", "ref": "r1"})
    store.for_owner("local").set("shopping/zoe", {"items": [{"name": "milk"}], "revision": "1"})
    store.for_owner(ZOE).set("study/deleted-later", {"text": "x"})
    people = store.for_owner("local")
    for who, fields in ((ADMIN, {"ai": 20}), (ZOE, {"state": "approved", "ai": 4}), (SAM, {"state": "removed", "out": 1767000000.25}), (NEW, {"requested_at": 1767100000.5})):
        people.update(person(who), {"key": who, "name": who.split("@")[0], "email": who, "first": 1766000000.5, "last": time.time(), **fields})


def person(who):
    return "/people/" + hashlib.sha1(who.encode(), usedforsecurity=False).hexdigest()[:16]


ASK = """
import json, sys, urllib.error, urllib.request
who, method, path, *body = sys.argv[1:]
url = "http://127.0.0.1:8787"
head = {"content-type": "application/json", "x-forwarded-email": who, "origin": url, "sec-fetch-site": "same-origin", "x-drill": "people"}
try:
    with urllib.request.urlopen(urllib.request.Request(url + path, body[0].encode() if body else None, head, method=method), timeout=30) as a:
        print(a.status, a.read().decode())
except urllib.error.HTTPError as no:
    print(no.code, no.read().decode()[:300])
"""
CROWD = """
import concurrent.futures as f, json, urllib.request
def one(n):
    head = {"content-type": "application/json", "x-forwarded-email": "zoe@made-up.invalid"}
    body = json.dumps({"n": n}).encode()
    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:8787/api/docs/study/crowd{n}", body, head, method="PUT"), timeout=60) as a:
        return a.status
with f.ThreadPoolExecutor(16) as pool:
    print(json.dumps(list(pool.map(one, range(160)))))
"""
CHANGES = """
from drill.server.store import open_store
store = open_store().for_owner("local")
store.update("/shopping-requests/zoe-connector", {"state": "revoked"})
store.set("shopping/zoe", {"items": [{"name": "bread"}], "revision": "2"})
store.for_owner("zoe@made-up.invalid").delete("study/deleted-later")
"""
KNOCK = """
import socket, sys
try:
    socket.create_connection((sys.argv[1], 5432), timeout=4).close()
except OSError:
    print("closed")
else:
    print("open")
"""


def setup_cluster(kube, address):
    """What already exists on the Mac before this work: Argo CD's list of apps, and web Alpha's own space."""
    crd = {"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition", "metadata": {"name": "applications.argoproj.io"},
           "spec": {"group": "argoproj.io", "scope": "Namespaced", "names": {"kind": "Application", "plural": "applications", "singular": "application"},
                    "versions": [{"name": "v1alpha1", "served": True, "storage": True,
                                  "schema": {"openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}}]}}
    kube.create(crd, {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "argocd"}},
                {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": "practice"},
                 "spec": {"capacity": {"storage": "5Gi"}, "accessModes": ["ReadWriteOnce"], "storageClassName": "course-local-retain",
                          "persistentVolumeReclaimPolicy": "Retain", "hostPath": {"path": "/disk"}}})
    kube.run("create", "-f", "-", data=(ROOT / "local/course/foundation.yaml").read_bytes(), ns="local-course")
    kube.create({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "course-runtime", "namespace": "local-course"}, "stringData": {"admins": ADMIN}},
                {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "course-tables-runtime", "namespace": "local-course"}, "stringData": {"endpoint": address}}, ns="local-course")
    rule = json.loads(kube.run("get", "networkpolicy", "course", "-o", "json", ns="local-course"))
    kube.run("patch", "networkpolicy", "course", "--type=merge", "-p", json.dumps({"spec": {"ingress": ops.LOGIN, "egress": [ops.ROUTE]}}), ns="local-course")
    expect(rule["spec"]["egress"] == [ops.PG], "The starting network rule is not the usual one.")
    base = list(yaml.safe_load_all((ROOT / "local/course/application.yaml").read_text().replace("REPO_URL", REPO).replace("REVISION", OLD_PIN)))[1]
    base["spec"]["source"].update(path=ops.web.TABLES_PATH, kustomize={"images": [ops.web.OVERRIDE + ops.web.IMAGE + "d" * 40]})
    base["spec"]["syncPolicy"]["automated"]["prune"] = False
    kube.run("wait", "--for=condition=Established", "crd/applications.argoproj.io", "--timeout=30s")
    for _ in range(20):
        try:
            kube.create(base, ns="argocd")
            return
        except subprocess.CalledProcessError:
            time.sleep(1)
    raise AssertionError("The list of apps did not open.")


def pod(kube, name, ns, labels):
    kube.create({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": ns, "labels": labels},
                 "spec": {"automountServiceAccountToken": False, "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
                          "containers": [{"name": "main", "image": kube.app, "imagePullPolicy": "Never", "command": ["sleep", "3600"],
                                          "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]}}, ns=ns)
    kube.run("wait", "--for=condition=Ready", "pod/" + name, "--timeout=60s", ns=ns)


def rehearse(repo, revision):
    expect(not os.getenv("GITHUB_ACTIONS") and __debug__ and not os.getenv("DOCKER_HOST"), "Run this on the Mac only.")
    expect(re.fullmatch("[0-9a-f]{40}", revision), "Give the full commit.")
    with tempfile.TemporaryDirectory() as tmp, images(repo, revision) as app, azure() as address, \
            records.adapter(repo, revision) as module, cluster(app) as kube:
        kube.app = app
        base, home, backups = Path(tmp) / "web", Path(tmp) / "alpha", Path(tmp) / "backups"
        base.mkdir(mode=0o700)
        say("A throwaway cluster is running")
        setup_cluster(kube, address)
        try:
            practise(kube, module, address, home, backups, base)
        except BaseException:
            for kind, ns in (("applications.argoproj.io", "argocd"), ("deploy,pod", "local-course"), ("deploy,pod", "data")):
                print(kube.run("get", kind, "-o", "wide" if ns != "argocd" else "yaml", ns=ns).decode()[-2500:])
            raise


def practise(kube, module, address, home, backups, base):
    store = module.TableStore(address, prefix="drill")
    made_up(module, store)

    # 1. The empty server, with one made-up neighbour so that two apps can be kept apart.
    apps = {**control.APPS, "neighbour": {"neighbour_app": 2}}

    def apply_server():
        items = rendered("local/database/server")
        for item in items:
            if item["kind"] == "ConfigMap":
                text = item["data"]["pg_hba.conf"]
                item["data"]["pg_hba.conf"] = text.replace("host  all ", "host neighbour neighbour_app all scram-sha-256\nhost  all ", 1)
            kube.run("apply", "-f", "-", data=json.dumps(item).encode())

    with patch.object(control, "APPS", apps), patch.object(control.check_apart, "__defaults__", (apps,)), patch.object(control.named, "__defaults__", (apps,)), \
            patch.object(control.add, "__defaults__", (apps,)):
        control.install(kube, apply_server, (ROOT / "local/course/storage-class.yaml").read_bytes())
        control.check_apart(kube, {})
        expect(control.databases(kube) == [], "The new server is not empty.")
        refused(lambda: control.install(kube, apply_server, b""), pg.Stop)
        other = control.add(kube, "neighbour", apps)["neighbour_app"]
        control.let_in(kube, "neighbour", apps)
        say("An empty server is installed, and a second install is refused")
        steps(kube, store, module, address, home, backups, base, other)
    store.service.close()


def steps(kube, store, module, address, home, backups, base, other):
    def decode(name, entry):
        return runtime.decode_entity(module, name, entry)

    def old():
        return records.read(store)

    azure = alpha.Azure(store, module, runtime.entity, decode, address)

    inside = {"k": lambda *args, data=None, ns="local-course": kube.run(*args, data=data, ns=ns)}
    argo = Argo(kube, kube.app)
    argo.start()
    web = ops.web
    quick = SimpleNamespace(sleep=lambda seconds: time.sleep(min(seconds, 0.5)))  # the same checks, asked more often

    def live(ns, config):
        source = ops.get("application", ns)["spec"]["source"]
        return {"commit": "d" * 40, "digest": "sha256:1", "uid": "1", "config": source["targetRevision"],
                "tables" if source["path"] == web.TABLES_PATH else "shared_database": True}

    with patch.object(ops, "time", quick), patch.object(ops, "k", inside["k"]), patch.object(web, "BASE", base), patch.object(control, "SELECTION", base / "alpha-shared.json"), patch.object(alpha, "HOME", home), \
            patch.object(ops, "controller", lambda: None), \
            patch.object(web, "health", lambda ns: kube.run("rollout", "status", "deployment/course", "--timeout=120s", ns=ns, timeout=130)), \
            patch.object(web, "live", live):
        web.save("alpha-tables.json", {"revision": OLD_PIN, "support": SUPPORT})
        os.chmod(base / "alpha-tables.json", 0o600)
        web.save("local-course.json", {"after": live("local-course", {}), "candidate": {"commit": "d" * 40}})
        receipt = web.read("local-course.json")
        site = alpha.Site(ops, {}, kube, NEW_PIN)
        site.server = kube.get("service", "postgres")["spec"]["clusterIP"]  # the real one uses the name; this cluster has no name service
        real_in_app = site.in_app

        def in_app(script, *args):
            """Before the move the site here is a sleeping stand-in, so its questions go to the same image beside it."""
            if script == alpha.TABLES:
                return docker("run", "--rm", "-i", "--network", "none", "--label", MARK, kube.app, "python", "-B", "-", data=script.encode()).decode()
            return real_in_app(script, *args)

        site.in_app = in_app
        ops.wait(ops.get("application", "local-course")["spec"])

        # 2. Who was let in or removed, before anything else.
        refused(lambda: alpha.move(site, kube, azure, home, backups), pg.Stop)
        path, decided = alpha.keep_people(alpha.people_rows(store, decode), home / "people", alpha.restored_in_scratch)
        expect(path.stat().st_mode & 0o777 == 0o600 and len(decided) == 4, "The copy of people is wrong.")
        refused(lambda: alpha.keep_people(alpha.people_rows(store, decode), home / "people", lambda rows: rows[:-1]), pg.Stop)
        expect(len(list((home / "people").iterdir())) == 1, "A copy that was not proved was kept.")
        store.for_owner("local").update(person(NEW), {"state": "approved"})
        refused(lambda: alpha.move(site, kube, azure, home, backups), pg.Stop)
        expect(not (home / "now/journal.json").exists(), "It started with an old list of people.")
        store.for_owner("local").update(person(NEW), {"state": None})
        alpha.keep_people(alpha.people_rows(store, decode), home / "people", alpha.restored_in_scratch)
        say("Who was let in or removed is copied and restored. A move without a fresh copy is refused")

        # 3. A power cut half way, and then the way back.
        def cut(name):
            if name == "events":
                kube.run("delete", "pod", "-l", "app=postgres", "--force", "--grace-period=0")
                time.sleep(2)

        refused(lambda: alpha.move(site, kube, azure, home, backups, cut), pg.Refused)
        control.wait_ready(kube)
        expect(pg.sql(kube, "SELECT count(*) FROM pg_namespace WHERE nspname = 'drill'", alpha.DB) == "0", "Something was left behind.")
        before = old()

        def back(agreed=None):
            return alpha.undo(site, kube, azure, home, backups, agreed)

        def asks(words, agreed=None):
            """It stops, says why, leaves Azure alone and keeps Alpha closed. Returns the code."""
            before = alpha.exact(azure.read())
            said = refused(lambda: back(agreed), pg.Stop)
            expect(words in said and "AGREED=" in said, "It did not ask: " + said)
            expect(alpha.exact(azure.read()) == before and not site.is_open(), "It went on without an answer.")
            return said[-12:]

        expect(back() is False and old() == before, "Going back changed the old store.")
        expect((base / "alpha-tables.json").exists() and not (base / "alpha-shared.json").exists(), "The wrong storage choice is recorded.")
        refused(lambda: alpha.move(site, kube, azure, home, backups), pg.Stop)
        alpha.clear(kube, home)
        expect(not alpha.left_over(kube), "The leftover was not cleared.")
        say("The power went half way: nothing was left behind, and Alpha went back to Azure")

        # 4. Something still saving during the move.
        again = iter(range(99))

        read = azure.read

        def busy():
            if next(again) == 3:
                store.for_owner(ZOE).set("study/late", {"step": "late"})
            return read()

        with patch.object(azure, "read", busy):
            expect("changed during" in refused(lambda: alpha.move(site, kube, azure, home, backups), pg.Stop), "The wrong reason.")
        code = asks("not as it was")  # that late save is not in the note of what Azure held
        expect(back(code) is False, "It should not count as opened.")
        alpha.clear(kube, home)
        say("A late save was noticed, and the copy was undone")

        # 5. The move.
        began = time.monotonic()
        counts = alpha.move(site, kube, azure, home, backups)
        say(f"Moved and compared {sum(counts.values())} made-up records in {len(counts)} collections. Alpha was closed for {time.monotonic() - began:.0f}s")
        expect(ops.get("networkpolicy", "course")["spec"].get("ingress", []) == [], "Alpha opened by itself.")
        expect((base / "alpha-shared.json").exists() and not (base / "alpha-tables.json").exists(), "The wrong storage choice is recorded.")
        expect(kube.get("deployment", "course-route", ns="local-course") is None, "The route to Azure is still there.")
        refused(lambda: alpha.move(site, kube, azure, home, backups), pg.Stop)
        expect(web.read("local-course.json") == receipt, "The release job's receipt was changed.")

        # 6. Apart from each other, and from strangers.
        password = json.loads(kube.run("get", "secret", alpha.SECRET, "-o", "json", ns="local-course"))["data"]["database"]
        password = base64.b64decode(password).decode().split(":")[2].split("@")[0]
        control.check_apart(kube, {"drill_alpha_app": password, "neighbour_app": other})
        for words in ("CREATE ROLE x", "CREATE DATABASE x", "SET ROLE postgres", "SELECT pg_read_file('/etc/passwd')", "COPY drill.docs TO PROGRAM 'true'"):
            expect("42501" in refused(lambda: pg.sql(kube, words, alpha.DB, "drill_alpha_app", password), pg.Refused), "The login can do too much.")
        pod(kube, "stranger", "default", {"app": "course"})
        pod(kube, "other", "local-course", {"app": "login"})
        for name, ns in (("stranger", "default"), ("other", "local-course")):
            told = kube.run("exec", "-i", name, "--", "python", "-", site.server, data=KNOCK.encode(), ns=ns)
            expect(told.strip() == b"closed", f"{name} reached the database.")
        expect(ops.k("exec", "-i", "deploy/course", "--", "python", "-", site.server, data=KNOCK.encode()).strip() == b"open", "The app cannot reach it, so that proves nothing.")
        say("Each login reaches only its own database, and other programs cannot reach the server")

        # 7. People, through the website itself.
        def ask(who, method, path, *body):
            return real_in_app(ASK, who, method, path, *body).split(" ", 1)

        before_new = next(e for e in store.for_owner("local")._under("/people/") if e["path"] == person(NEW))
        was = pg.sql(kube, f"SELECT body FROM drill.docs WHERE path = '{person(SAM)}'", alpha.DB)
        for body in (was.replace("removed", "approved"), was):
            pg.sql(kube, f"UPDATE drill.docs SET body = {pg.packed(body)} WHERE path = '{person(SAM)}'", alpha.DB)
            if body != was:
                expect("changed since" in refused(lambda: alpha.open_site(site, kube, azure, home, backups), pg.Stop), "It opened with someone removed let back in.")
        store.for_owner("local").update(person(NEW), {"state": "removed"})
        expect("Azure changed" in refused(lambda: alpha.open_site(site, kube, azure, home, backups), pg.Stop), "Someone removed on Azure since the move would be let in.")
        store._tables["docs"].upsert_entity(before_new, mode="replace")
        knock = KNOCK.replace("5432", "8787")
        inside_ip = json.loads(ops.k("get", "pods", "-l", "app=course", "-o", "json"))["items"][0]["status"]["podIP"]
        expect(kube.run("exec", "-i", "other", "--", "python", "-", inside_ip, data=knock.encode(), ns="local-course").strip() == b"closed", "Sign-in can reach the closed site.")
        alpha.open_site(site, kube, azure, home, backups)
        time.sleep(2)
        expect(kube.run("exec", "-i", "other", "--", "python", "-", inside_ip, data=knock.encode(), ns="local-course").strip() == b"open", "Sign-in cannot reach the open site.")
        for who, wanted in ((ADMIN, "200"), (ZOE, "200"), (SAM, "403"), (NEW, "403"), ("nobody@made-up.invalid", "403")):
            expect(ask(who, "GET", "/api/docs/study/none")[0] in ({"200": ("200", "404"), "403": ("403",)}[wanted]), f"{who} got the wrong answer.")
        crowd = json.loads(real_in_app(CROWD))
        expect(crowd == [200] * 160, "Someone's save failed while it was busy.")
        most = pg.sql(kube, "SELECT count(*) FROM pg_stat_activity WHERE usename = 'drill_alpha_app'")
        expect(int(most) <= 5, "Too many connections.")
        say(f"The right people get in, and 160 saves at once all arrived over {most} connections")

        # 8. A nightly copy while someone is saving, and what is kept.
        with ThreadPoolExecutor(1) as side:
            saving = side.submit(real_in_app, CROWD)
            good, bad = control.backup(kube, backups)
            saving.result()
        expect(len(good) == 2 and not bad, f"The nightly copy failed: {bad}")
        expect(not control.late(backups, control.databases(kube)), "A fresh copy is called late.")
        with patch.object(pg, "fingerprint", side_effect=lambda t, real=pg.fingerprint, n=iter(range(99)): real(t) + str(next(n))):
            _, bad = control.backup(kube, backups)
            expect(bad == ["drill_alpha", "neighbour"], "A copy that came back different was kept.")
        expect(pg.sql(kube, "SELECT count(*) FROM pg_database WHERE datname LIKE '%trial%'") == "0", "A trial database was left behind.")
        say("A copy made while someone was saving came back the same. A different one was thrown away")

        with patch.object(control, "databases", return_value=[]):
            expect(control.backup(kube, backups)[1] == ["drill_alpha"], "A missing database was not noticed.")

        # Nobody else can write while it goes back, not even by hand.
        with alpha.frozen(kube, module.TABLES) as still:
            expect("55P03" in refused(lambda: pg.sql(kube, "SET lock_timeout = '1s'; DELETE FROM drill.docs", alpha.DB), pg.Refused), "A write got past the hold.")
            still()
        control.check_ways_in(kube, control.needed(backups))

        # 9. Decisions made after the move survive going back.
        status, words = ask(ADMIN, "POST", "/api/people/" + person(ZOE).split("/")[-1], json.dumps({"state": "removed"}))
        expect(status == "200", "Removing someone did not work: " + status + words[:200])
        expect(ask(ZOE, "GET", "/api/docs/study/none")[0] == "403", "Someone removed still got in.")
        real_in_app(CHANGES)

        def closed():
            return ops.get("networkpolicy", "course")["spec"].get("ingress", []) == []

        pg.sql(kube, "UPDATE drill.docs SET updated_at = 1700000000 WHERE path = 'study/crowd1'", alpha.DB)  # a whole second is written in another way
        untouched = alpha.exact(old())
        real, left = azure.write, iter(range(3))

        def drops(*args):
            real(*args)
            if next(left, None) is None:
                raise ConnectionError

        with patch.object(azure, "write", drops):  # the connection drops after a few records have gone back
            refused(back, ConnectionError)
        expect(closed(), "Alpha opened with half its records.")
        shared = store.for_owner("local")
        half = next(e for e in shared._under("/people/") if e["path"] == person(NEW))
        for act in (lambda: shared.update(person(NEW), {"state": "removed", "changed": 5}), lambda: shared.delete(person(NEW))):
            code = asks("cut off")
            act()
            expect(asks("cut off", code) != code, "An old answer was taken for a new question.")
            store._tables["docs"].upsert_entity(half, mode="replace")
        code = asks("cut off")
        with patch.object(site, "use_tables", side_effect=ConnectionError):
            refused(lambda: back(code), ConnectionError)
        expect(closed(), "Alpha opened too early.")
        kept = json.loads((home / "now/azure-before.json").read_bytes())
        states = {d["state"] for d in copying.decisions(old()).values()}
        expect(alpha.exact(kept) == untouched and states == {"removed"}, "After a try that was cut off, someone could still get in.")
        for step in alpha.steps_to(azure, azure.look(), kept):  # from here, as if this were the first try
            azure.write(*step)
        for note in ("trying", "closed", "reset", *(p.name for p in (home / "now").glob("azure-before*.json"))):
            (home / "now" / note).unlink()
        newest = copying.form(module.TABLES, copying.contents(kube, alpha.DB, module.TABLES))
        pg.sql(kube, "CREATE TABLE drill.more (x int)", alpha.DB)
        expect("does not know" in refused(back, pg.Stop), "A table that would be left behind was not noticed.")
        pg.sql(kube, "DROP TABLE drill.more", alpha.DB)
        expect(back(asks("not running")) is True, "It should count as opened.")
        expect(copying.form(module.TABLES, old()) == newest, "Not everything went back.")
        refused(lambda: alpha.move(site, kube, azure, home, backups), pg.Stop)
        expect(alpha.left_over(kube) and not (home / "now/journal.json").exists(), "A second move touched the records kept from the first.")
        kept, = home.glob("undone-*/azure-before.json")
        expect(alpha.exact(json.loads(kept.read_bytes())) == untouched, "Azure's own older records were not kept.")
        expect(web.read("local-course.json") == receipt, "The release job's receipt was changed.")
        now = copying.decisions({"docs": alpha.people_rows(store, decode)})
        expect(now[person(ZOE)]["state"] == "removed" and now[person(SAM)]["state"] == "removed", "Someone removed after the move would get back in.")
        shared = store.for_owner("local")
        expect(store.for_owner(ZOE).get("study/crowd1") == {"n": 1}, "New progress was lost.")
        expect(shared.get("/shopping-requests/zoe-connector")["state"] == "revoked", "A withdrawn connection came back.")
        expect([i["name"] for i in shared.get("shopping/zoe")["items"]] == ["bread"], "A shopping list went back in time.")
        expect(store.for_owner(ZOE).get("study/deleted-later") is None, "A deleted record came back.")
        refused(lambda: control.check_ways_in(kube, {alpha.DB}), pg.Stop)
        control.check_apart(kube, {"drill_alpha_app": password, "neighbour_app": other})
        expect("no right" in refused(lambda: pg.sql(kube, "SELECT 1", alpha.DB, "drill_alpha_app", password), pg.Refused), "The old login still works.")
        pg.sql(kube, "CREATE TABLE later (x int)", alpha.DB)
        expect("changed that database" in refused(lambda: alpha.clear(kube, home), pg.Stop) and alpha.left_over(kube), "A changed copy was deleted.")
        refused(lambda: pg.sql(kube, "SELECT 1", alpha.DB), pg.Refused)  # it stays shut to everyone until someone looks
        pg.sql(kube, f"ALTER DATABASE {alpha.DB} ALLOW_CONNECTIONS true")
        pg.sql(kube, "DROP TABLE later", alpha.DB)
        alpha.clear(kube, home)
        expect(not alpha.left_over(kube), "The copy was not cleared.")
        say("Going back survived a dropped connection, kept every newer change, and left removed people and connections out")

        used = kube.run("exec", "deploy/postgres", "--", "cat", "/sys/fs/cgroup/memory.peak").decode().strip()
        say(f"The most memory the server used: {int(used) // 2**20} MB of 384")
        logs = kube.run("logs", "deploy/postgres")
        expect(not any(word.encode() in logs for word in ("made-up", "INSERT", "PASSWORD", "déjà")), "The server's log holds people's words.")
        say("The server's log holds no name, record or password")
    argo.end.set()
    argo.join(10)


BEGAN = time.monotonic()
if __name__ == "__main__":
    os.umask(0o077)
    try:
        rehearse(*sys.argv[1:])
        print("Passed.")
    except BaseException:
        print("The cluster last said:", Loud.last.decode(errors="replace")[-600:])
        raise
    finally:
        left = docker("ps", "-aq", "--filter", "label=" + MARK).split()
        print("Everything temporary is removed." if not left else f"{len(left)} temporary containers are still here.")
