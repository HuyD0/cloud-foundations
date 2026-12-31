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
import runtime

REV, OLD = "b" * 40, "a" * 40
REPO = "https://example.invalid/source"
CONFIG = dict(foundation=REPO)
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
        store = Mock()
        store.every_row.side_effect = [[]] * 5 + [[{"changed": True}]] + [[]] * 4
        with self.assertRaises(ValueError):
            runtime.snapshot(store)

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


if __name__ == "__main__":
    unittest.main()
