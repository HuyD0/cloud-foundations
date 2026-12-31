# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Render the opt-in profile and exercise both sides of the switch with fake state."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import yaml

HERE = Path(__file__).resolve().parents[1] / "local/course/tables"
sys.path.insert(0, str(HERE))
import cutover as op
import beta_move as beta
import runtime

REV, OLD = "b" * 40, "a" * 40
REPO = "https://example.invalid/source"
CONFIG = dict(foundation=REPO, repo="example/course")
IMAGE = op.web.OVERRIDE + op.web.IMAGE + OLD


def standard():
    original = list(yaml.safe_load_all((HERE.parent / "application.yaml").read_text()))[1]["spec"]
    override = yaml.safe_load((HERE.parent / "alpha-readiness.yaml").read_text())
    original["source"].update(repoURL=REPO, targetRevision=OLD,
        kustomize=dict(images=[IMAGE], patches=override["spec"]["source"]["kustomize"]["patches"]))
    return original


class Switch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        for owner, field, value in [(op.web, "BASE", self.base), (op, "ROOT", self.base),
                                    (op, "CHOICE", self.base / "alpha-tables.json"),
                                    (op, "JOURNAL", self.base / "migration.json"), (op, "STOP", self.base / "active")]:
            p = patch.object(owner, field, value)
            p.start()
            self.addCleanup(p.stop)
        self.before = standard()
        self.frozen, self.after = op.profiles(self.before, REV)

    def test_profiles_and_guarded_pin(self):
        self.assertEqual(self.frozen["source"]["kustomize"]["replicas"], [{"name": "course", "count": 0}])
        self.assertEqual(self.after["source"]["kustomize"], {"images": [IMAGE]})
        self.assertEqual(self.after["destination"], self.before["destination"])
        self.assertFalse(self.after["syncPolicy"]["automated"]["prune"])
        self.before["source"]["kustomize"]["patches"].append({})
        with self.assertRaises(SystemExit):
            op.profiles(self.before, REV)
        def lookup(ns, what, kind, name, *args):
            self.assertEqual((ns, what), ("argocd", "get"))
            spec = self.after
            if name != op.NS:
                src = dict(repoURL=REPO, targetRevision=OLD, path="local/course/" +
                           ("proxy" if name.endswith("-login") else "postgres"))
                spec = dict(self.after, project=name, source=src)
            return json.dumps(dict(spec=spec, metadata={}, status=dict(health=dict(status="Healthy"),
                                  sync=dict(status="Synced", revision=OLD))))
        with patch.object(op.web, "kube", side_effect=lookup):
            with self.assertRaises(op.web.Hold):
                op.web.selected(op.NS, CONFIG)
            op.web.save("alpha-tables.json", dict(revision=REV, support=OLD))
            self.assertEqual(op.web.selected(op.NS, CONFIG)[1], OLD)
            with self.assertRaises(op.web.Hold):
                op.web.selected(op.web.BETA, CONFIG)
            for target, changed in [
                (self.after["source"], dict(targetRevision=OLD)),
                (self.after["source"]["kustomize"], dict(patches=[])),
                (self.after["syncPolicy"]["automated"], dict(prune=True)),
            ]:
                with patch.dict(target, changed), self.assertRaises(op.web.Hold):
                    op.web.selected(op.NS, CONFIG)
            op.web.save("alpha-tables.json", dict(revision=REV, support=REV))
            with self.assertRaises(op.web.Hold):
                op.web.selected(op.NS, CONFIG)

    def test_recovery_only_before_accepting_writes(self):
        image = {"commit": OLD, "digest": "digest"}
        op.JOURNAL.write_text(json.dumps(dict(before=self.before, revision=REV, old=image, uid="one")))
        op.CHOICE.write_text(json.dumps(dict(revision=REV, support=OLD)))
        for path in [op.JOURNAL, op.CHOICE]:
            path.chmod(0o600)
        app = dict(metadata=dict(uid="one"), spec=self.after)
        net = dict(spec=dict(egress=[op.ROUTE]))
        with patch.object(op, "get", side_effect=lambda kind, name: app if kind == "application" else net), \
                patch.object(op, "select") as select, patch.object(op, "policy") as policy, \
                patch.object(op, "wait"), patch.object(op.web, "live", return_value=image), \
                patch.object(op.web, "health"):
            op.STOP.touch()
            with self.assertRaises(SystemExit):
                op.finish(CONFIG, False)
            op.STOP.unlink()
            with patch.dict(net["spec"], ingress=op.LOGIN), self.assertRaises(SystemExit):
                op.finish(CONFIG, False)
            with self.assertRaises(FileNotFoundError):
                op.finish(CONFIG, True)
            select.assert_not_called()
            policy.assert_not_called()
            with patch("builtins.print"):
                op.finish(CONFIG, False)
            self.assertEqual(select.call_args.args[1:], (self.after, self.before))
            self.assertEqual(policy.call_args_list[-1].args, (op.PG, op.PG, False, True))
            self.assertFalse(op.CHOICE.exists())

    def test_guard_concurrent_changes_and_unstable_backup(self):
        with patch.object(op, "get", return_value={"metadata": {"uid": "changed"}}), \
                patch.object(op, "change") as change, self.assertRaises(SystemExit):
            op.select({"uid": "old"}, self.frozen, self.after)
        change.assert_not_called()
        for before, after in [([], [{"changed": True}]),
                              ([{"saves": "1" * 12 + "4abc8" + "1" * 15}], [{}])]:
            reads = [before] + [[]] * 4 + [after] + [[]] * 4
            with patch.object(runtime, "table_rows", side_effect=reads), self.assertRaisesRegex(ValueError, "Busy"):
                runtime.snapshot(Mock())

    def test_beta_paths_cannot_change_the_approved_image_or_alpha(self):
        from copy import deepcopy
        course = deepcopy(self.before)
        course.update(project=beta.NS, destination=dict(namespace=beta.NS, server="https://kubernetes.default.svc"))
        course["source"].update(path="local/course/beta/workload", kustomize={"images": [IMAGE]})
        login = deepcopy(course)
        login["project"] = beta.LOGIN
        login["source"].pop("kustomize")
        login["source"]["path"] = "local/course/beta/proxy"
        login["syncPolicy"]["automated"]["prune"] = False
        after, proxy = beta.profiles(course, login, REV, REPO)
        for spec in (after, proxy):
            self.assertFalse(spec["syncPolicy"]["automated"]["prune"])
            self.assertEqual(spec["source"]["targetRevision"], REV)
            self.assertEqual(spec["destination"]["namespace"], beta.NS)
        self.assertEqual(after["source"]["kustomize"], {"images": [IMAGE]})
        self.assertEqual(after["source"]["path"], op.web.BETA_TABLES_PATH)
        self.assertEqual(proxy["source"]["path"], "local/course/home/proxy")
        self.assertEqual(beta.stopped(after)["source"]["kustomize"]["replicas"], [{"name":"course","count":0}])
        self.assertNotIn("replicas", after["source"]["kustomize"])
        for target, change in ((course["destination"], {"namespace": op.NS}),
                               (course["source"], {"repoURL": "other"}),
                               (course["source"]["kustomize"], {"patches": []}),
                               (login["source"], {"targetRevision": REV}),
                               (login["syncPolicy"]["automated"], {"prune": True})):
            with patch.dict(target, change), self.assertRaises(SystemExit):
                beta.profiles(course, login, REV, REPO)

    def test_beta_requires_two_matching_release_receipts(self):
        image = dict(commit=OLD, digest="sha256:" + "a"*64)
        record = {"after": image, "candidate": image}
        with patch.object(op.web, "head", return_value=OLD), \
                patch.object(op.web, "live", return_value=image), patch.object(op.web, "read", return_value=record), \
                patch.object(op.web, "check_source") as source:
            self.assertEqual(beta.confirmed(CONFIG, **image), image)
            source.assert_called_once()
            with self.assertRaises(SystemExit):
                beta.confirmed(CONFIG, REV, image["digest"])
            record["after"] = {}
            with self.assertRaises(SystemExit):
                beta.confirmed(CONFIG, **image)

    def promote_fixture(self):
        image = dict(commit=OLD, digest="sha256:" + "a"*64)
        job = dict(image, run=7, attempt=1, job=8)
        for name in (op.web.ALPHA, op.web.BETA):
            op.web.save(name + ".json", dict(after=image, candidate=job))
        op.web.save("config.json", CONFIG)
        (self.base / "controller.lock").touch()
        (self.base / "premerge.py").write_text("verify = None")
        return image, job

    def test_beta_copy_requires_both_checks_and_same_web_inputs_before_data_access(self):
        image, job = self.promote_fixture()
        with patch.object(op.web, "check_node"), patch.object(op.web, "head", return_value=REV), \
                patch.object(op.web, "live", return_value=image), patch.object(op.web, "same_website") as same, \
                patch.object(op.web, "main_checks", return_value=(9, 1)) as latest, \
                patch.object(op.web, "evidence", return_value=dict(commit=OLD, run=7, attempt=1, job=8)) as proof, \
                patch.object(beta.source, "copy_data") as copy:
            beta.source.copy(self.base, OLD, image["digest"])
            same.assert_called_once_with(CONFIG["repo"], OLD, REV)
            copy.assert_called_once_with(self.base, OLD)
            copy.reset_mock()
            same.side_effect = op.web.Hold("website changed")
            with self.assertRaisesRegex(op.web.Hold, "website changed"):
                beta.source.copy(self.base, OLD, image["digest"])
            same.side_effect = None
            latest.side_effect = [(9, 1), (9, 2)]
            with self.assertRaisesRegex(op.web.Hold, "rerun"):
                beta.source.copy(self.base, OLD, image["digest"])
            latest.side_effect = None
            proof.side_effect = op.web.Hold("image failed")
            with self.assertRaisesRegex(op.web.Hold, "image failed"):
                beta.source.copy(self.base, OLD, image["digest"])
            op.web.save(op.web.BETA + ".json", dict(after=image, candidate=dict(job, attempt=2)))
            with self.assertRaisesRegex(SystemExit, "promotion"):
                beta.source.copy(self.base, OLD, image["digest"])
            copy.assert_not_called()

    def test_beta_open_binds_the_migrated_profile_to_both_original_receipts(self):
        image, _ = self.promote_fixture()
        changed = dict(image, shared_home=True, tables=True, config=REV)
        journal = dict(old=image, revision=REV)
        with patch.object(op.web, "head", return_value=REV), patch.object(op.web, "live") as live, \
                patch.object(op.web, "same_website") as same, patch.object(op.web, "main_checks", return_value=(9, 1)), \
                patch.object(op.web, "check_source") as check:
            live.side_effect = [image, changed]
            self.assertEqual(beta.confirmed(CONFIG, **image, migrated=journal), changed)
            same.assert_called_once_with(CONFIG["repo"], OLD, REV)
            self.assertEqual(check.call_args.kwargs["newer"], (REV, (9, 1)))
            for other in (image, dict(changed, config=OLD), dict(changed, digest="sha256:" + "d"*64)):
                live.side_effect = [image, other]
                with self.assertRaisesRegex(SystemExit, "selection"):
                    beta.confirmed(CONFIG, **image, migrated=journal)
            live.side_effect = [image, changed]
            same.side_effect = op.web.Hold("website changed")
            with self.assertRaisesRegex(op.web.Hold, "website changed"):
                beta.confirmed(CONFIG, **image, migrated=journal)

    def test_beta_recovery_never_reverts_new_writes(self):
        with patch.object(beta, "ROOT", self.base), patch.object(beta, "JOURNAL", self.base / "journal"), \
                patch.object(op, "get") as get, patch.object(beta, "profiles", return_value=({}, {})), \
                patch.object(op, "change") as change:
            (self.base / "active").touch()
            journal = {name: {"spec": {}, "uid": "one"} for name in (beta.NS, beta.LOGIN)}
            beta.JOURNAL.write_text(json.dumps({**journal, "revision": REV}))
            beta.JOURNAL.chmod(0o600)
            get.return_value = {"metadata":{"uid":"one"}, "spec":{"egress":[op.ROUTE]}}
            with self.assertRaises(SystemExit):
                beta.finish(CONFIG, False)
            change.assert_not_called()

    def test_private_route(self):
        route = list(yaml.safe_load_all((HERE / "workload/route.yaml").read_text()))[1]
        pod = route["spec"]["template"]["spec"]
        proxy, = pod["containers"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertEqual([e["valueFrom"]["secretKeyRef"]["key"] for e in proxy["env"]], ["endpoint"])
        self.assertNotIn("volumes", pod)
        code = proxy["command"][-1]
        compile(code, "route", "exec")
        host = "stca" + "1" * 20 + ".table.core.windows.net"
        env = {}
        with patch.dict(os.environ, ENDPOINT="https://" + host):
            exec(code.split("async def relay")[0].replace("logging.disable(logging.CRITICAL)", ""), env)
        for destination in (host, "login.microsoftonline.com"):
            self.assertEqual(env["allowed"](f"CONNECT {destination}:443 HTTP/1.1".encode()), destination)
        for destination in ("127.0.0.1:443", "example.invalid:443", host + ":444", host + ".evil:443",
                            "other.table.core.windows.net:443", "login.microsoftonline.com@evil:443"):
            with self.assertRaises(ValueError):
                env["allowed"](f"CONNECT {destination} HTTP/1.1".encode())
        policy = yaml.safe_load((HERE / "route-policy.yaml").read_text())["spec"]
        self.assertEqual(policy["egress"][0]["ports"], [{"port": 443}])
        self.assertEqual(policy["ingress"][0]["from"][0]["podSelector"]["matchLabels"], {"app": "course"})

    @unittest.skipUnless(shutil.which("kubectl"), "Render locally with kubectl")
    def test_rendered_course(self):
        raw = subprocess.check_output(["kubectl", "kustomize", HERE / "workload"])
        docs = {(o["kind"], o["metadata"]["name"]): o for o in yaml.safe_load_all(raw)}
        self.assertEqual(set(docs), {(k, n) for k in ("Deployment", "Service") for n in ("course", "course-route")})
        spec = docs["Deployment", "course"]["spec"]["template"]["spec"]
        course, probe = spec["containers"]
        self.assertEqual([course["name"], probe["name"]], ["course", "readiness"])
        self.assertEqual(course["image"], probe["image"])
        self.assertEqual(course["readinessProbe"]["failureThreshold"], 3)
        self.assertEqual(course["readinessProbe"]["successThreshold"], 2)
        self.assertIn("signed_out", course["readinessProbe"]["exec"]["command"][-1])
        code = probe["command"][-1]
        compile(code, "readiness", "exec")
        self.assertIn("127.0.0.1", code)
        self.assertIn("client.query_entities", code)
        for container in (course, probe):
            env = {e["name"]: e for e in container["env"]}
            self.assertEqual(env["DRILL_DATABASE_URL"]["valueFrom"]["secretKeyRef"],
                             {"name": "course-tables-runtime", "key": "endpoint"})
            self.assertEqual(env["AZURE_TOKEN_CREDENTIALS"]["value"], "EnvironmentCredential")
            self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        env = {e["name"]: e for e in course["env"]}
        self.assertEqual(env["DRILL_ACCESS"]["value"], "approval")
        self.assertEqual(env["DRILL_ADMINS"]["valueFrom"]["secretKeyRef"]["name"], "course-runtime")
        self.assertEqual(env["DRILL_USER_HEADER"]["value"], "x-forwarded-email")
        beta = subprocess.check_output(["kubectl", "kustomize", HERE.parent / "beta/workload"])
        self.assertNotIn(b"course-tables-runtime", beta)
        self.assertIn(b"psycopg.connect", beta)

        shared = subprocess.check_output(["kubectl", "kustomize", HERE / "beta"])
        docs = {o["metadata"]["name"]: o for o in yaml.safe_load_all(shared) if o["kind"] == "Deployment"}
        self.assertEqual(set(docs), {"course", "course-route"})
        for obj in docs.values():
            self.assertEqual(obj["metadata"]["namespace"], "local-course-beta")
        course, probe = docs["course"]["spec"]["template"]["spec"]["containers"]
        self.assertEqual(course["readinessProbe"]["failureThreshold"], 1)
        env = {e["name"]: e for e in course["env"]}
        self.assertEqual(env["DRILL_ACCESS"]["value"], "approval")
        self.assertEqual(env["DRILL_COURSE_DEFAULT"]["value"], "lessons")
        self.assertEqual(env["DRILL_ADMINS"]["valueFrom"]["secretKeyRef"],
                         {"name": "course-home-access", "key": "admins"})
        self.assertEqual(env["DRILL_DATABASE_URL"]["valueFrom"]["secretKeyRef"]["name"], "course-tables-runtime")
        self.assertEqual(env["DRILL_IDENTITY"]["value"], "drill.server.identity:entra_proxy")
        route, = docs["course-route"]["spec"]["template"]["spec"]["containers"]
        self.assertIn({"name": "COURSE_TIER", "value": "beta"}, route["env"])
        code = route["command"][-1].split("async def relay")[0].replace("logging.disable(logging.CRITICAL)", "")
        for tier, other in [("beta", "stca"), ("alpha", "stcb")]:
            endpoint = "https://" + other + "a" * 20 + ".table.core.windows.net"
            with patch.dict(os.environ, ENDPOINT=endpoint, COURSE_TIER=tier), self.assertRaises(ValueError):
                exec(code, {})


if __name__ == "__main__":
    unittest.main()
