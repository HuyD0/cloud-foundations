"""No credentials, containers, cloud, repository changes or GitHub connection."""
import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("dispatch", Path(__file__).resolve().parents[1] / "dispatch.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)

REPO = "owner/example"
SHA = "a" * 40
LABEL = "ci-aca-12-2"


def worker():
    return {"properties": {
        "environmentId": (f"/subscriptions/{ci.SETTINGS['subscription_id']}/resourceGroups/{ci.GROUP}"
                          f"/providers/Microsoft.App/managedEnvironments/cae-{ci.SUFFIX}"),
        "provisioningState": "Succeeded", "workloadProfileName": "Consumption",
        "configuration": {"triggerType": "Manual", "replicaTimeout": 900, "replicaRetryLimit": 0,
                          "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                          "secrets": [{"name": "jit"}]},
        "template": {"containers": [{"image": ci.IMAGE, "command": ["/bin/bash", "-ec"],
            "args": [(ci.HERE / "start.sh").read_text()], "resources": {"cpu": 2, "memory": "4Gi"},
            "env": [{"name": "CI_JIT", "secretRef": "jit"}]}]}}}


class TestDispatch(unittest.TestCase):
    def setUp(self):
        settings = patch.dict(ci.SETTINGS, github_owner="owner")
        settings.start()
        self.addCleanup(settings.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.run_info = dict(repository=dict(private=True, full_name=REPO), head_repository=dict(full_name=REPO),
                             status="in_progress", event="workflow_dispatch", head_sha=SHA, head_branch="main",
                             actor=dict(login="owner"), triggering_actor=dict(login="owner"),
                             path=".github/workflows/test.yml", run_attempt=2)
        self.jobs = [dict(name="security / scan", conclusion="success"),
                     dict(name="test", status="queued", labels=["self-hosted", LABEL])]
        self.calls = []

    def github(self, path, method="GET", body=None):
        if path.endswith("/branches/main"):
            return {"commit": {"sha": SHA}}
        if path.endswith("/runs/12"):
            return self.run_info
        if "/attempts/2/jobs?" in path:
            return {"total_count": 2, "jobs": self.jobs}
        if method == "POST" and path.endswith("/generate-jitconfig"):
            self.assertEqual(body["labels"], ["self-hosted", LABEL])
            self.calls.append("jit")
            return dict(runner=dict(id=3), encoded_jit_config="fixture")
        if method == "DELETE" and path.endswith("/runners/3"):
            self.calls.append("delete")
            return
        self.fail("Unexpected request")

    def azure(self, *args, secret=None):
        if args == ("show",):
            return worker()
        if args == ("execution", "list"):
            return []
        if args == ("secret", "set", "--secrets", "@-"):
            self.calls.append(secret)
        elif args == ("start",):
            self.calls.append("start")
            return {"name": "one"}
        elif args == ("execution", "show", "--job-execution-name", "one"):
            return {"properties": {"status": "Succeeded"}}
        else:
            self.fail("Unexpected cloud operation")

    def test_pilot_guards(self):
        with self.assertRaises(RuntimeError):
            ci.queued("other/example", 12, SHA)
        with patch.dict(ci.trusted, private=lambda _: "main"), patch.object(ci, "api", self.github):
            self.assertEqual(ci.queued(REPO, 12, SHA), LABEL)
            for key, value in [("head_sha", "b" * 40), ("event", "pull_request"), ("head_branch", "other"),
                               ("triggering_actor", dict(login="guest")), ("repository", dict(private=False)),
                               ("head_repository", dict(full_name="fork/example")), ("path", "other")]:
                with patch.dict(self.run_info, {key: value}), self.assertRaises(RuntimeError):
                    ci.queued(REPO, 12, SHA)
            for index, change in [(1, dict(labels=["self-hosted", "macOS"])), (1, dict(status="completed")),
                                  (0, dict(conclusion="skipped")), (0, dict(conclusion="failure"))]:
                with patch.dict(self.jobs[index], change), self.assertRaises(RuntimeError):
                    ci.queued(REPO, 12, SHA)

    def test_disabled_and_drift(self):
        for secret in ("", "disabled"):
            self.assertNotEqual(subprocess.run(["bash", str(ci.HERE / "start.sh")],
                                               env={"CI_JIT": secret}).returncode, 0)
        job = worker()
        ci.validate(job, [])
        self.assertIn(ci.IMAGE, (ci.HERE / "main.tf").read_text())
        for target, change in [
            (job, {"identity": {"type": "SystemAssigned"}}),
            (job["properties"]["configuration"], {"replicaRetryLimit": 1}),
            (job["properties"]["configuration"], {"replicaTimeout": 901}),
            (job["properties"]["template"]["containers"][0], {"image": "unexpected"}),
            (job["properties"]["template"], {"volumes": [{}]}),
        ]:
            with patch.dict(target, change), self.assertRaises(RuntimeError):
                ci.validate(job, [])
        with self.assertRaises(RuntimeError):
            ci.validate(job, [{"properties": {"status": "Running"}}])

    def test_budget_and_duplicate(self):
        now = datetime(2026, 10, 12, tzinfo=timezone.utc)
        for allocation in (0, 14, 1501):
            with self.assertRaises(RuntimeError):
                ci.reserve(self.folder, LABEL, allocation, now)
        ci.reserve(self.folder, LABEL, 15, now)
        with self.assertRaises(RuntimeError):
            ci.reserve(self.folder, LABEL, 15, now)
        for i in range(49):
            ci.reserve(self.folder, str(i), 1500, now)
        with self.assertRaises(RuntimeError):
            ci.reserve(self.folder, "overflow", 1500, now)

    def test_start_once_and_clean_up(self):
        with patch.dict(ci.trusted, private=lambda _: "main"), patch.object(ci, "STATE", self.folder), \
                patch.object(ci, "api", self.github), patch.object(ci, "az", self.azure), \
                patch.object(ci.time, "sleep"), patch.dict(os.environ, {"CI": "", "GITHUB_ACTIONS": ""}), \
                patch.object(sys, "argv", ["dispatch", REPO, "12", SHA]), contextlib.redirect_stdout(io.StringIO()):
            ci.main()
            self.assertFalse(self.calls)
            ci.launch(REPO, 12, SHA, 15)
            self.assertEqual(self.calls, ["jit", "jit=fixture", "start", "jit=disabled", "delete"])

    def test_moved_main_never_starts(self):
        with patch.object(ci, "STATE", self.folder), patch.object(ci, "api", self.github), \
                patch.object(ci, "az", self.azure), patch.object(ci, "queued", side_effect=[LABEL, RuntimeError()]):
            with self.assertRaises(RuntimeError):
                ci.launch(REPO, 12, SHA, 15)
            self.assertEqual(self.calls, ["jit", "jit=fixture", "jit=disabled", "delete"])


if __name__ == "__main__":
    unittest.main()
