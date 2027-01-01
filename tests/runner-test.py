"""Runner routing and crash cleanup. No Mac services, GitHub or credentials required."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runners"))
import runner

REPO = "owner/private"
TARGET = REPO + ":tests.yml:smoke"
LABELS = ["self-hosted", "apple-vm", "apple-job-123-2"]
RUN = {
    "status": "in_progress", "event": "pull_request", "path": ".github/workflows/tests.yml",
    "repository": {"private": True, "full_name": REPO}, "head_repository": {"full_name": REPO},
    "actor": {"login": "owner"}, "triggering_actor": {"login": "owner"}, "id": 123, "run_attempt": 2,
}
JOB = {"name": "smoke", "labels": LABELS, "status": "queued"}


class QueueOrder(unittest.TestCase):
    """Exercise real ticket creation without sleeping or touching a live queue."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "logging-off").touch()

    def ticket(self, arrival, command, *, purpose="", event="", limit=30):
        guard = runner._guard["RunStats"]
        env = {"LOCAL_CI_PURPOSE": purpose, "GITHUB_ACTIONS": "true" if event else "",
               "GITHUB_EVENT_NAME": event}
        def inspect(ticket, seconds, nested):
            return int(ticket.name.split("-")[1]), seconds

        with patch.dict(os.environ, env), patch.dict(guard.acquire.__globals__, admit=inspect), \
                patch("time.clock_gettime_ns", return_value=arrival * 10**9):
            return guard(self.root, command).acquire(self.root, seconds=limit, nested=False)

    def test_focused_work_can_pass_a_recent_full_check_but_not_an_old_one(self):
        full = ["make", "--no-print-directory", "-j1", "check-all"]
        order, limit = self.ticket(1000, full)
        self.assertLess(self.ticket(1119, ["make", "test"])[0], order)
        self.assertGreater(self.ticket(1121, ["make", "test"])[0], order)
        self.assertEqual(limit, 150)
        self.assertEqual(self.ticket(1000, full, purpose="required"), (1000 * 10**9, 30))
        self.assertEqual(self.ticket(1000, full, limit=0)[1], 0)

    def test_queue_windows_and_rollback(self):
        normal = self.ticket(1000, ["make", "test"])
        for event in ("schedule", "push"):
            self.assertEqual(self.ticket(1000, ["make", "check"], event=event), normal)
        self.assertLess(self.ticket(1599, ["make", "check"], event="pull_request"), normal)
        self.assertGreater(self.ticket(1601, ["make", "check"], event="pull_request"), normal)
        self.assertEqual(self.ticket(1000, ["deploy", "--upload"]), normal)
        self.assertEqual(self.ticket(1000, ["make", "check"], purpose="development"), normal)
        self.assertEqual(self.ticket(1000, ["make", "check"], purpose="background")[1], 150)
        (self.root / "strict-fifo").touch()
        self.assertEqual(self.ticket(1000, ["make", "check"]), normal)
        self.assertFalse(list(self.root.glob("waiting-*")))


class Routing(unittest.TestCase):
    def setUp(self):
        # Never inherit a real pause flag from the Mac running the tests.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        state = patch.object(runner, "STATE", Path(folder.name))
        state.start()
        self.addCleanup(state.stop)

    def test_paused_vm_only_queue_skips_api_until_resumed(self):
        pause = runner.STATE / "vm-paused"
        pause.touch()
        workflows = runner.routes([TARGET])[REPO]
        with patch.object(runner, "api", side_effect=[{"workflow_runs": [RUN]}, {"jobs": [JOB]}]) as api:
            self.assertIsNone(runner.waiting(REPO, workflows))
            api.assert_not_called()
            pause.unlink()
            self.assertEqual(runner.waiting(REPO, workflows), (REPO, LABELS))

    def test_vm_pause_allows_only_the_manual_docker_job_in_a_mixed_queue(self):
        (runner.STATE / "vm-paused").touch()
        workflows = {"tests.yml": {"smoke", "docker+publish"}}
        labels = ["self-hosted", "apple-docker", "apple-job-123-2-publish"]
        jobs = [dict(JOB, labels=LABELS[:-1] + ["apple-job-123-2-smoke"]),
                dict(JOB, name="publish", labels=labels)]
        run = dict(RUN, event="workflow_dispatch", head_branch="main", head_sha="current")
        with patch.object(runner, "private", return_value="main"), patch.object(
                runner, "api", side_effect=[{"workflow_runs": [run]}, {"jobs": jobs}, {"commit": {"sha": "current"}}]):
            self.assertEqual(runner.waiting(REPO, workflows), (REPO, labels))

    def test_exact_job_and_attempt_only(self):
        for edits in ({}, {"status": "in_progress"}, {"name": "deploy"},
                      {"labels": ["self-hosted", "macOS"]}, {"labels": LABELS[:-1] + ["apple-job-123-1"]}):
            with patch.object(runner, "api", side_effect=[
                {"workflow_runs": [RUN]}, {"jobs": [dict(JOB, **edits)]}, {"workflow_runs": []}
            ]):
                self.assertEqual(runner.waiting(REPO, runner.routes([TARGET])[REPO]), None if edits else (REPO, LABELS))

    def test_older_visible_job_has_first_turn_in_a_project(self):
        with patch.object(runner, "api", side_effect=[
                {"workflow_runs": [dict(RUN, id=124), RUN]}, {"jobs": [JOB]}]) as api:
            self.assertEqual(runner.waiting(REPO, runner.routes([TARGET])[REPO]), (REPO, LABELS))
            self.assertIn("/runs/123/", api.call_args.args[0])

    def test_reject_other_repositories_events_and_actors(self):
        for edits in ({"repository": dict(RUN["repository"], private=False)},
                      {"head_repository": {"full_name": "some/fork"}}, {"head_repository": None},
                      {"actor": {"login": "other"}}, {"triggering_actor": {"login": "other"}},
                      {"event": "pull_request_target"}, {"path": ".github/workflows/other.yml"},
                      {"status": "completed"}):
            with patch.object(runner, "api", return_value={"workflow_runs": [dict(RUN, **edits)]}) as api:
                self.assertIsNone(runner.waiting(REPO, runner.routes([TARGET])[REPO]))
                self.assertEqual(api.call_count, 2)

    def test_native_docker_requires_current_default_branch_and_manual_dispatch(self):
        workflows = {"tests.yml": {"docker+publish"}}
        labels = ["self-hosted", "apple-docker", "apple-job-123-2-publish"]
        job = dict(JOB, name="publish", labels=labels)
        base = dict(RUN, event="workflow_dispatch", head_branch="main", head_sha="current")
        for edit in ({}, {"event": "pull_request"}, {"event": "push"}, {"head_branch": "side"},
                     {"head_sha": "stale"}, {"actor": {"login": "stranger"}}):
            with patch.object(runner, "private", return_value="main"), patch.object(
                    runner, "api", side_effect=[{"workflow_runs": [dict(base, **edit)]},
                                                {"jobs": [job], "workflow_runs": []},
                                                {"commit": {"sha": "current"}, "workflow_runs": []},
                                                {"workflow_runs": []}]):
                self.assertEqual(runner.waiting(REPO, workflows), None if edit else (REPO, labels))

    def test_distinct_labels_in_a_multi_job_run(self):
        targets = [TARGET, REPO + ":tests.yml:lint=Lint checks", REPO + ":other.yml:test"]
        workflows = runner.routes(targets)[REPO]
        labels = LABELS[:-1] + ["apple-job-123-2-lint"]
        for name in ("Lint checks", "smoke", "unknown"):
            with patch.object(runner, "api", side_effect=[
                    {"workflow_runs": [RUN]}, {"jobs": [dict(JOB, name=name, labels=labels)]},
                    {"workflow_runs": []}]) as api:
                self.assertEqual(runner.waiting(REPO, workflows), (REPO, labels) if name == "Lint checks" else None)
                self.assertEqual(api.call_count, 2 if name == "Lint checks" else 3)

    def test_private_checked_again_before_registration(self):
        for data in ({"private": False}, {"private": True, "full_name": "other/private"}):
            with patch.object(runner, "api", return_value=data) as api:
                with self.assertRaises(RuntimeError):
                    runner.serve(REPO, LABELS)
                self.assertEqual(api.call_count, 1)

    def test_guest_receives_only_stdin_and_no_host_mounts(self):
        with patch.dict("os.environ", {"GH_TOKEN": "host-only"}), patch.object(subprocess, "run") as run:
            run.return_value.returncode = 0
            runner.guest("example", "single-use")
            command = run.call_args.args[0]
            self.assertIn("--rm", command)
            for option in ("-v", "--volume", "--mount", "--ssh", "-p", "--publish", "--publish-socket",
                           "--virtualization", "--env", "-e", "single-use"):
                self.assertNotIn(option, command)
            self.assertEqual(run.call_args.kwargs["input"], "single-use\n")
            self.assertNotIn("GH_TOKEN", run.call_args.kwargs["env"])


class Lifecycle(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        directory = patch.object(runner, "SLOT_DIR", return_value=self.state / "slot")
        directory.start()
        self.addCleanup(directory.stop)
        space = patch.object(runner.shutil, "disk_usage", return_value=unittest.mock.Mock(free=runner.MIN_FREE))
        space.start()
        self.addCleanup(space.stop)
        quiet = patch.dict(runner._guard["reserve"].__globals__, memory_busy=lambda: False)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.lease = self.state / "active.json"
        (self.state / "image-id").write_text("approved")
        for key, value in (("STATE", self.state), ("LEASE", self.lease)):
            setting = patch.object(runner, key, value)
            setting.start()
            self.addCleanup(setting.stop)

    def test_pause_after_selection_prevents_vm_registration(self):
        (self.state / "vm-paused").touch()
        with patch.object(runner, "private"), patch.object(runner, "engine"), patch.object(
                runner, "image_id", return_value="approved"), patch.object(runner, "api") as api, patch.object(
                runner.shutil, "disk_usage", return_value=unittest.mock.Mock(free=runner.MIN_FREE)):
            runner.serve(REPO, LABELS)
            api.assert_not_called()
            self.assertFalse(self.lease.exists())

    def test_fair_turns_persist_through_restarts_and_failed_launch(self):
        targets = [f"owner/{i}:tests.yml:smoke" for i in range(8)]
        def waiting(repo, _workflows):
            if repo == "owner/2":
                raise RuntimeError("offline")
            if repo != "owner/3":
                return repo, LABELS
        with patch.object(runner, "waiting", side_effect=waiting), patch.object(runner, "serve") as serve:
            serve.side_effect = RuntimeError("failed startup")
            with self.assertRaisesRegex(RuntimeError, "startup"):
                runner.dispatch(targets)
            serve.side_effect = None
            for _ in range(11):
                runner.dispatch(targets)
            self.assertEqual([c.args[0] for c in serve.call_args_list],
                             [f"owner/{i}" for i in (0, 1, 4, 5, 6, 7)] * 2)
            runner.dispatch(targets[:1])
            self.assertEqual(serve.call_args.args[0], "owner/0")

    def test_eight_projects_get_one_admission_each_for_two_nested_steps(self):
        targets = [f"owner/{i}:tests.yml:smoke" for i in range(8)]
        policy = runner._guard["reserve"].__globals__
        admit = unittest.mock.Mock(wraps=policy["admit"])
        order = []

        def serve(repo, labels):
            order.append(repo)
            self.assertTrue(runner._guard["covered"](watched=True))
            self.assertEqual(runner._guard["batch"]([["first"], ["second"]]), 0)

        with patch.dict(policy, directory=runner.SLOT_DIR, admit=admit, pressure=lambda: 1), \
                patch.object(sys, "platform", "darwin"), \
                patch.object(runner, "waiting", side_effect=lambda repo, jobs: (repo, LABELS)), \
                patch.object(runner, "serve", side_effect=serve), \
                patch.object(subprocess, "call", return_value=0) as command:
            for _ in targets:
                runner.dispatch(targets)
        self.assertEqual(order, [f"owner/{i}" for i in range(8)])
        self.assertEqual(admit.call_count, 8)
        self.assertEqual(command.call_count, 16)
        self.assertFalse(list(runner.SLOT_DIR().glob("waiting-*.slot")))

    def test_busy_or_unhealthy_mac_keeps_the_job_and_turn(self):
        cursor = self.state / "last-project"
        with patch.object(runner, "waiting", return_value=(REPO, LABELS)), patch.object(
                runner, "serve") as serve:
            with runner._guard["slot"](runner.SLOT_DIR()):
                runner.dispatch([TARGET])
            with patch.object(runner.shutil, "disk_usage") as disk:
                disk.return_value.free = runner.MIN_FREE - 1
                runner.dispatch([TARGET])
            with patch.dict(runner._guard["reserve"].__globals__, memory_busy=lambda: True):
                runner.dispatch([TARGET])
            serve.assert_not_called()
            self.assertFalse(cursor.exists())
            runner.dispatch([TARGET])
            serve.assert_called_once_with(REPO, LABELS)

    def test_no_waiting_job_does_not_move_cursor(self):
        with patch.object(runner, "waiting", return_value=None), patch.object(runner, "serve") as serve:
            runner.dispatch([TARGET])
            serve.assert_not_called()
            self.assertFalse((self.state / "last-project").exists())

    def test_low_disk_refuses_to_register(self):
        with patch.object(runner, "private"), patch.object(runner.shutil, "disk_usage") as disk:
            disk.return_value.free = runner.MIN_FREE - 1
            with self.assertRaisesRegex(RuntimeError, "GiB"):
                runner.serve(REPO, LABELS)
            self.assertFalse(self.lease.exists())

    def test_guest_timeout_removes_only_our_vm_and_registration(self):
        name = "apple-ci-" + "a" * 16
        other = {"id": 1, "name": "existing-mac"}
        mine = {"id": 2, "name": name}
        with (patch.object(runner, "private"), patch.object(runner, "engine"),
              patch.object(runner, "image_id", return_value="approved"),
              patch.object(runner.secrets, "token_hex", return_value="a"*16),
              patch.object(runner, "guest", side_effect=subprocess.TimeoutExpired("guest", 1)),
              patch.object(runner, "containers", return_value=["existing", name]),
              patch.object(subprocess, "run") as run,
              patch.object(runner, "api", side_effect=[
                  {"runner": mine, "encoded_jit_config": "one-time"},
                  {"runners": [other, mine]}, None]) as api):
            with self.assertRaises(subprocess.TimeoutExpired):
                runner.serve(REPO, LABELS)
            self.assertEqual(run.call_args.args[0], ["container", "delete", "--force", name])
            api.assert_called_with("repos/owner/private/actions/runners/2", "DELETE")
            self.assertFalse(self.lease.exists())
            self.assertNotIn("one-time", (self.state / "history").read_text())


if __name__ == "__main__":
    unittest.main()
