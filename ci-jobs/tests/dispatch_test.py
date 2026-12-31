"""No credentials, containers, cloud, repository changes or GitHub connection."""
import contextlib
import importlib.util
import io
import json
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
                             path=".github/workflows/pilot.yml", run_attempt=2)
        self.jobs = [dict(name="container", status="queued", labels=["self-hosted", LABEL])]
        self.proof = dict(repo=REPO, sha=SHA, label=LABEL, privacy="passed")
        stream = patch.object(sys, "stdin", io.StringIO(json.dumps(self.proof)))
        stream.start()
        self.addCleanup(stream.stop)
        self.calls = []
        self.worker = dict(id=3, name=LABEL, status="offline", busy=False)
        self.terminal = "Succeeded"

    def github(self, path, method="GET", body=None):
        if path.endswith("/branches/main"):
            return {"commit": {"sha": SHA}}
        if path.endswith("/runs/12"):
            return self.run_info
        if "/attempts/2/jobs?" in path:
            return {"total_count": len(self.jobs), "jobs": self.jobs}
        if method == "POST" and path.endswith("/generate-jitconfig"):
            self.assertEqual(body["labels"], ["self-hosted", LABEL])
            self.calls.append("jit")
            return dict(runner=dict(id=3), encoded_jit_config="fixture")
        if path.endswith("/runners?per_page=100"):
            workers = [self.worker] if self.worker else []
            return dict(runners=workers, total_count=len(workers))
        if method == "POST" and path.endswith("/runs/12/cancel"):
            self.calls.append("cancel")
            return
        if method == "DELETE" and path.endswith("/runners/3"):
            self.assertIs(self.worker["busy"], False)
            self.worker = None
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
        elif args == ("secret", "show", "--secret-name", "jit"):
            return {"value": "disabled"}
        elif args == ("start",):
            self.calls.append("start")
            return {"name": "one"}
        elif args == ("execution", "show", "--job-execution-name", "one"):
            return {"properties": {"status": self.terminal}}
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
            for change in [dict(labels=["self-hosted", "macOS"]), dict(status="completed"), dict(name="test")]:
                with patch.dict(self.jobs[0], change), self.assertRaises(RuntimeError):
                    ci.queued(REPO, 12, SHA)
            self.jobs.append(dict(name="other", status="queued"))
            with self.assertRaises(RuntimeError):
                ci.queued(REPO, 12, SHA)

    def test_privacy_is_required_before_reserving_or_registering(self):
        for change in (dict(repo="someone/example"), dict(sha="b"*40), dict(label="ci-aca-12-1"),
                       dict(privacy="skipped"), dict(extra="other")):
            with self.assertRaises(RuntimeError):
                ci.preflight(io.StringIO(json.dumps(dict(self.proof, **change))), REPO, SHA, LABEL)
        with patch.object(ci, "queued", return_value=LABEL), patch.object(sys, "stdin", io.StringIO("")), \
                patch.object(ci, "az") as azure, patch.object(ci, "api") as github, self.assertRaises(RuntimeError):
            ci.launch(REPO, 12, SHA, 15)
        azure.assert_not_called()
        github.assert_not_called()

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

    def test_expired_execution_reconciles_only_its_busy_runner(self):
        self.jobs[0].update(status="in_progress", runner_id=3)
        self.worker.update(busy=True)
        observations = [True, True, False, False, False]
        rejected = False

        def github(path, method="GET", body=None):
            nonlocal rejected
            if path.endswith("/runners?per_page=100") and self.worker:
                self.worker["busy"] = observations.pop(0)
            if method == "DELETE" and not rejected:
                self.assertIs(self.worker["busy"], False)
                rejected = True
                raise RuntimeError("GitHub DELETE failed (HTTP 422)")
            return self.github(path, method, body)

        self.terminal = "Failed"
        with patch.object(ci, "STATE", self.folder), patch.object(ci, "api", github), \
                patch.object(ci, "az", self.azure), patch.object(ci, "queued", return_value=LABEL), \
                patch.object(ci.time, "sleep"), self.assertRaisesRegex(RuntimeError, "Azure execution Failed"):
            ci.launch(REPO, 12, SHA, 15)
        self.assertTrue(rejected)
        self.assertEqual(self.calls, ["jit", "jit=fixture", "start", "jit=disabled", "cancel", "delete"])

    def test_no_cancellation_of_other_work(self):
        self.jobs[0].update(status="in_progress", runner_id=3)
        with patch.object(ci, "api", self.github):
            for change in (dict(run_attempt=3), dict(head_sha="b"*40), dict(event="push"),
                           dict(actor={"login": "someone"}), dict(head_branch="other")):
                with patch.dict(self.run_info, change), self.assertRaises(RuntimeError):
                    ci.cancel_failed_run(REPO, 12, SHA, LABEL, 3)
            for change in [dict(name="test"), dict(runner_id=4), dict(labels=["self-hosted", "macOS"])]:
                with patch.dict(self.jobs[0], change), self.assertRaises(RuntimeError):
                    ci.cancel_failed_run(REPO, 12, SHA, LABEL, 3)
            with patch.dict(self.run_info, status="completed"):
                ci.cancel_failed_run(REPO, 12, SHA, LABEL, 3)
            with patch.dict(self.worker, name="another"), self.assertRaises(RuntimeError):
                ci.remove_runner(REPO, 3, LABEL)
        self.assertFalse(self.calls)

    def test_busy_worker_cannot_hide_failure_or_be_deleted(self):
        self.worker.update(busy=True)
        self.terminal = "Stopped"
        diagnostic = io.StringIO()
        with patch.object(ci, "STATE", self.folder), patch.object(ci, "api", self.github), \
                patch.object(ci, "az", self.azure), patch.object(ci, "queued", return_value=LABEL), \
                patch.object(ci.time, "sleep"), contextlib.redirect_stderr(diagnostic), \
                self.assertRaisesRegex(RuntimeError, "Azure execution Stopped"):
            ci.launch(REPO, 12, SHA, 15)
        self.assertIn("runner removal", diagnostic.getvalue())
        self.assertNotIn("delete", self.calls)
        self.assertNotIn("fixture", diagnostic.getvalue())

    def test_reset_must_be_verified_even_after_success(self):
        with patch.object(ci, "api", self.github), patch.object(ci, "az", return_value={}), \
                patch.object(ci.time, "sleep"), self.assertRaisesRegex(RuntimeError, "credential reset"):
            ci.cleanup(REPO, 12, SHA, LABEL, 3, "Succeeded")
        self.assertEqual(self.calls, ["delete"])

    def test_start_once_and_clean_up(self):
        with patch.dict(ci.trusted, private=lambda _: "main"), patch.object(ci, "STATE", self.folder), \
                patch.object(ci, "api", self.github), patch.object(ci, "az", self.azure), \
                patch.object(ci.time, "sleep"), patch.dict(os.environ, {"CI": "", "GITHUB_ACTIONS": ""}), \
                patch.object(sys, "argv", ["dispatch", REPO, "12", SHA]), contextlib.redirect_stdout(io.StringIO()):
            ci.main()
            self.assertFalse(self.calls)
            ci.launch(REPO, 12, SHA, 15)
            self.assertEqual(self.calls, ["jit", "jit=fixture", "start", "jit=disabled", "delete"])

    @patch.object(ci.time, "sleep", lambda _: None)
    def test_moved_main_never_starts(self):
        with patch.object(ci, "STATE", self.folder), patch.object(ci, "api", self.github), \
                patch.object(ci, "az", self.azure), patch.object(ci, "queued", side_effect=[LABEL, RuntimeError()]):
            with self.assertRaises(RuntimeError):
                ci.launch(REPO, 12, SHA, 15)
            self.assertEqual(self.calls, ["jit", "jit=fixture", "jit=disabled", "delete"])


if __name__ == "__main__":
    unittest.main()
