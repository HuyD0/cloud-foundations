#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline test of tools/alpha.py. Nothing is built, uploaded or posted."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import alpha
import alpha_replay

LANE, PLAY, DRILL = alpha.APPS


def pull(number=1, commit="a" * 40, fork=False):
    return {"number": number, "headRefName": "x", "headRefOid": commit, "isCrossRepository": fork, "state": "OPEN",
            "author": {"login": "o"}, "labels": [{"name": "alpha"}]}


def key_file(home, text='# mine\nexport X_ASC_KEY_ID=a\nX_ASC_ISSUER_ID="b-1"\nexport X_ASC_KEY_PATH=k.p8\n'):
    (home / "k.p8").touch()
    (home / "key.env").write_text(text)
    return str(home / "key.env")


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.put(HOME=self.home)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def put(self, **values):
        for name, value in values.items():
            patch = mock.patch.object(alpha, name, value)
            patch.start()
            self.addCleanup(patch.stop)


class Choosing(unittest.TestCase):
    @staticmethod
    def choose(pulls, tried, again=False):
        return alpha.choose(pulls, tried, "o/lane", again)

    def test_no_bot_or_other_author_or_closed_pr(self):
        for edits in ({"author": {"login": "bot"}}, {"author": {"is_bot": True, "login": "o"}},
                      {"author": None}, {"state": "CLOSED"}):
            self.assertIsNone(self.choose([pull() | edits], {})[0])

    def test_recheck_stops_withdrawn_or_changed_approval(self):
        for edits in ({"labels": []}, {"headRefOid": "b" * 40}, {"number": 4},
                      {"state": "CLOSED"}, {"author": {"login": "other"}}):
            with mock.patch.object(alpha, "out", side_effect=[
                    "a"*40, "b"*40, "", "", "", json.dumps([pull() | edits])]):
                with self.assertRaises(alpha.Later):
                    alpha.recheck(LANE, "o/lane", pull(), Path("."))

    def test_current_approval_checks_script_and_worktree(self):
        with mock.patch.object(alpha, "out", side_effect=[
                "a"*40, "b"*40, "", "", "", json.dumps([pull()])]) as command:
            alpha.recheck(LANE, "o/lane", pull(), Path("."))
            self.assertIn(LANE.script, command.call_args_list[-3].args)
            self.assertIn("HEAD", command.call_args_list[-2].args)
            self.assertIn("--label", command.call_args.args)

    def test_low_space_and_another_build_defer_alpha(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(alpha, "SLOT_DIR", return_value=Path(home)), \
                mock.patch.dict(alpha._guard["reserve"].__globals__, memory_busy=lambda: False), \
                mock.patch.object(alpha.shutil, "disk_usage") as disk:
            disk.return_value.free = 1
            with self.assertRaises(alpha.Later), alpha.heavy_slot():
                self.fail("no space")
            disk.return_value.free = 30 * 1024**3
            with alpha.heavy_slot(), self.assertRaises(alpha.Later), alpha.heavy_slot():
                self.fail("busy")
            with alpha.heavy_slot():
                pass

    def test_pressure_leaves_alpha_eligible(self):
        with (tempfile.TemporaryDirectory() as home,
              mock.patch.object(alpha, "SLOT_DIR", return_value=Path(home)),
              mock.patch.object(alpha.shutil, "disk_usage") as disk,
              mock.patch.dict(alpha._guard["reserve"].__globals__, memory_busy=lambda: True)):
            disk.return_value.free = 20 * 1024**3
            with self.assertRaisesRegex(alpha.Later, "pressure"), alpha.heavy_slot():
                self.fail("should defer")

    def test_the_one_with_the_label(self):
        self.assertEqual(self.choose([pull(7)], {})[0]["number"], 7)

    def test_a_branch_from_another_copy_is_never_built(self):
        self.assertIsNone(self.choose([pull(fork=True)], {}, again=True)[0])

    def test_two_labels_build_nothing(self):
        found, why = self.choose([pull(1), pull(2)], {})
        self.assertIsNone(found)
        self.assertIn("1, 2", why)

    def test_a_commit_is_tried_once_unless_asked(self):
        tried = {"a" * 40: "failed."}
        self.assertIsNone(self.choose([pull()], tried)[0])
        self.assertIsNotNone(self.choose([pull()], tried, again=True)[0])
        self.assertIsNotNone(self.choose([pull(commit="b" * 40)], tried)[0])


class Looking(Base):
    def setUp(self):
        super().setUp()
        self.pulls = {("o/lane", "alpha"): [pull()], ("o/lane", "alpha-play"): [], ("o/drill", "alpha"): []}
        self.locked = False
        self.put(heavy_slot=contextlib.nullcontext)
        self.put(out=self.out, locked=lambda: self.locked, check_out=mock.Mock(), comment=mock.Mock(),
                 build=mock.Mock(return_value="build 5"))  # fmt: skip
        apps = {LANE.name: ["o/lane", "/x"], PLAY.name: ["o/lane", "/x"], DRILL.name: ["o/drill", "/y"]}
        alpha.save({"apps": apps, "tried": {}, "comments": {}})

    def out(self, *command, cwd=None):
        if command[:3] == ("gh", "pr", "view"):
            return json.dumps(pull(int(command[3])))
        self.assertEqual(command[:3], ("gh", "pr", "list"))
        return json.dumps(self.pulls[command[4], command[6]])

    def built(self):
        return [call.args[0].name for call in alpha.build.call_args_list]

    def test_documentation_never_builds_or_signs_and_again_runs_full(self):
        self.pulls["o/lane", "alpha"] = [pull() | {"baseRefOid": "b" * 40, "baseRefName": "main"}]
        self.put(changed_paths=mock.Mock(return_value=b"docs/notes.md\0"), step=mock.Mock(return_value=True))
        alpha.run()
        alpha.build.assert_not_called()
        self.assertEqual(alpha.step.call_args.args[0][:3], ("git", "diff", "--check"))
        self.assertIn("No build was sent", alpha.comment.call_args.args[4])
        alpha.run(again=True)
        self.assertEqual(self.built(), ["BotLane Alpha"])
        self.assertIsNone(alpha.build.call_args.kwargs["paths"])
        self.assertEqual(alpha.build.call_args.kwargs["tested_sha"], "a" * 40)

    def test_each_label_goes_to_its_own_app(self):
        self.pulls = {("o/lane", "alpha"): [pull(1)], ("o/lane", "alpha-play"): [pull(1)], ("o/drill", "alpha"): [pull(9)]}
        alpha.run()
        self.assertEqual(self.built(), ["BotLane Alpha", "Play Alpha", "Drill Alpha"])

    def test_it_is_remembered_and_reported_once(self):
        alpha.run()
        alpha.run()
        self.assertEqual(self.built(), ["BotLane Alpha"])
        self.assertIn("build 5", alpha.comment.call_args.args[4])

    def test_a_failure_is_reported_and_not_repeated(self):
        alpha.build.side_effect = alpha.Failed("The tests failed, so nothing was uploaded.")
        alpha.run()
        alpha.run()
        self.assertEqual(len(self.built()), 1)
        self.assertIn("tests failed", alpha.comment.call_args.args[4])

    def test_a_locked_mac_waits_and_does_not_use_up_the_commit(self):
        self.locked = True
        alpha.run()
        alpha.build.assert_not_called()
        self.locked = False
        alpha.build.side_effect = [alpha.Later("the Mac was locked while it was building"), "build 6"]
        alpha.run()
        alpha.comment.assert_not_called()
        alpha.run()
        self.assertEqual(len(self.built()), 2)
        self.assertIn("build 6", alpha.comment.call_args.args[4])

    def test_a_comment_that_failed_is_sent_later_without_a_second_upload(self):
        alpha.comment.side_effect = alpha.Stop("GitHub did not answer")
        alpha.run()
        self.assertEqual(len(alpha.load()["unsent"]), 1)
        alpha.comment.side_effect = None
        alpha.run()
        self.assertIn("build 5", alpha.comment.call_args.args[4])
        self.assertEqual(alpha.load()["unsent"], {})
        self.assertEqual(len(self.built()), 1)

    def test_one_app_in_trouble_does_not_stop_the_others(self):
        self.pulls["o/drill", "alpha"] = [pull(9)]
        alpha.build.side_effect = [alpha.Stop("git failed"), "build 7"]
        alpha.run()
        self.assertEqual(self.built(), ["BotLane Alpha", "Drill Alpha"])

    def test_with_a_key_a_locked_mac_does_not_wait(self):
        self.locked = True
        alpha.save(alpha.load() | {"key": key_file(self.home)})
        alpha.run()
        self.assertEqual(alpha.build.call_args.kwargs["key"]["KEY_ID"], "a")

    def test_a_trial_leaves_no_trace(self):
        alpha.run(only="Drill Alpha", trial=4)
        self.assertEqual(self.built(), ["Drill Alpha"])
        self.assertFalse(alpha.build.call_args.kwargs["upload"])
        alpha.comment.assert_not_called()
        self.assertEqual(alpha.load()["tried"], {})


class Selection(Base):
    def test_paths_must_be_complete_and_documentation_only(self):
        self.assertTrue(alpha.docs_only(b"README.md\0ios/README.md\0docs/a b.md\0"))
        for paths in (None, b"", b"docs/a.md", b"docs/a.md\0ios/App.swift\0", b"ios/feature.md\0"):
            self.assertFalse(alpha.docs_only(paths))

    def test_main_moving_defers_signing(self):
        with mock.patch.object(alpha, "out", side_effect=["a"*40, "c"*40]):
            with self.assertRaises(alpha.Later):
                alpha.recheck(LANE, "o/lane", pull() | {"baseRefName": "main", "baseRefOid": "b"*40}, self.home)

    def test_local_diff_preserves_deletions_renames_and_newlines(self):
        root = self.home
        git = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(root))
        alpha.out(*git, "init", "-q")
        alpha.out(*git, "remote", "add", "origin", str(root))
        selector = root / alpha.CHECKS
        selector.parent.mkdir()
        selector.write_text("# fixture")
        (root / "Shared.swift").write_text("old")
        alpha.out(*git, "add", "--", alpha.CHECKS, "Shared.swift")
        alpha.out(*git, "commit", "-qm", "base")
        base = alpha.out(*git, "rev-parse", "HEAD")
        meta = {"baseRefName": "main", "baseRefOid": base}
        self.assertIsNone(alpha.changed_paths(root, pull(commit=base) | meta))
        (root / "Shared.swift").rename(root / "new\nfile.md")
        alpha.out(*git, "add", "--", "Shared.swift", "new\nfile.md")
        alpha.out(*git, "commit", "-qm", "rename")
        head = alpha.out(*git, "rev-parse", "HEAD")
        pr = pull(commit=head) | meta
        paths = alpha.changed_paths(root, pr)
        self.assertEqual(set(paths[:-1].split(b"\0")), {b"Shared.swift", b"new\nfile.md"})
        self.assertFalse(alpha.docs_only(paths))
        for app in alpha.APPS:
            self.assertEqual(alpha.test_command(app, root, paths), ("python3", "-I", alpha.CHECKS, app.name))
            for value in (None, b"", b"scripts/alpha_checks.py\0"):
                self.assertEqual(alpha.test_command(app, root, value), app.tests)
        self.assertIsNone(alpha.changed_paths(root, pr | {"baseRefName": "other"}))
        self.assertIsNone(alpha.changed_paths(root, pr | {"baseRefOid": "bad"}))
        (root / "extra").touch()
        self.assertIsNone(alpha.changed_paths(root, pr))
        with self.assertRaises(alpha.Stop):
            alpha.changed_paths(root, pr | {"headRefOid": base})

    def test_replay_counts_decisions_without_running_the_tests(self):
        selector = self.home / alpha.CHECKS
        selector.parent.mkdir()
        selector.write_text("def select(app, paths): return 'widgets' if paths else 'full'")
        changes = [b"docs/notes.md\0", b"scripts/alpha_checks.py\0", b"ios/widget.swift\0", b""]
        with mock.patch.object(alpha_replay, "history", return_value=changes):
            summary = alpha_replay.replay(self.home, [LANE], 4)
        self.assertEqual(summary[LANE.name], {"docs": 1, "widgets": 1, "full": 2})

    def test_old_branch_falls_back_to_all_checks(self):
        for app in alpha.APPS:
            self.assertEqual(alpha.test_command(app, self.home, b"ios/App.swift\0"), app.tests)


class CheckingOut(Base):
    def test_nothing_of_the_last_branch_is_left(self):
        git = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main")
        origin, source, there = self.home / "origin", self.home / "source", self.home / "checkouts/lane"
        origin.mkdir()
        alpha.out(*git, "init", "-q", cwd=origin)
        alpha.out(*git, "commit", "-q", "--allow-empty", "-m", "x", cwd=origin)
        alpha.out("git", "update-ref", "refs/pull/1/head", "HEAD", cwd=origin)
        alpha.out("git", "clone", "-q", str(origin), str(source))
        alpha.folder(LANE).mkdir()
        (alpha.folder(LANE) / "settings").touch()
        mine = pull(1, alpha.out("git", "rev-parse", "HEAD", cwd=origin))
        with self.assertRaises(FileNotFoundError):  # this small repository has no place for the settings
            alpha.check_out(LANE, "o/lane", str(source), mine)
        alpha.out(*git, "init", "-q", str(there / "play"))
        (there / LANE.settings).parent.mkdir(parents=True)
        (there / "left.txt").touch()
        with self.assertRaises(FileNotFoundError):
            alpha.check_out(LANE, "o/lane", str(source), mine)
        self.assertEqual([p.name for p in there.iterdir()], [".git"])


class Building(Base):
    def build(self, app=LANE, script="--alpha)", steps=(True, True), locked=(False, False), key=None):
        (self.home / app.script).parent.mkdir(parents=True, exist_ok=True)
        (self.home / app.script).write_text(script)
        (alpha.folder(app)).mkdir()
        (alpha.folder(app) / "build.txt").write_text("Uploaded build 20261227.5 from abc. App Store")
        self.put(step=mock.Mock(side_effect=steps), locked=mock.Mock(side_effect=locked), tidy=mock.Mock())
        return alpha.build(app, self.home, upload=True, key=key or {}, before_sign=mock.Mock())

    def test_only_tests_receive_paths_and_only_archive_gets_the_revision(self):
        for app in alpha.APPS:
            checkout = self.home / app.name
            script = checkout / app.script
            script.parent.mkdir(parents=True)
            script.write_text("--alpha")
            alpha.folder(app).mkdir()
            (alpha.folder(app) / "build.txt").write_text("Exported build 1.2")
            self.put(step=mock.Mock(return_value=True), tidy=mock.Mock())
            command = ("python3", "-I", alpha.CHECKS, app.name)
            with mock.patch.object(alpha, "test_command", return_value=command):
                alpha.build(app, checkout, True, {"KEY_ID": "example"}, mock.Mock(),
                            b"ios/Feature.swift\0", "a"*40)
            tests, archive = alpha.step.call_args_list
            self.assertTrue(tests.kwargs["tests"])
            self.assertNotIn("tests", archive.kwargs)
            self.assertEqual(tests.kwargs["paths"], b"ios/Feature.swift\0")
            self.assertNotIn("paths", archive.kwargs)
            self.assertEqual(archive.args[3]["ALPHA_TESTED_SHA"], "a"*40)
            self.assertFalse(any("ASC_" in key for key in tests.args[3]))

    def test_controller_enforces_failure_even_without_checkout_hook(self):
        log = self.home / "step.txt"
        wait = mock.Mock(return_value=1)
        with (mock.patch.dict(alpha._guard, wait_for_tests=wait),
              mock.patch.object(alpha.subprocess, "Popen") as launch,
              mock.patch.object(alpha.subprocess, "run") as plain):
            plain.return_value.returncode = 0
            child = launch.return_value.__enter__.return_value
            wait.side_effect = lambda *a, **kw: int(launch.call_args.kwargs["stdin"].read() == b"x\0")
            self.assertFalse(alpha.step(("make", "check"), log, 30, {}, self.home, paths=b"x\0", tests=True))
            wait.assert_called_once_with(child, timeout=1800)
            plain.assert_not_called()
            self.assertTrue(alpha.step(("archive",), log, 60, {}, self.home))
            self.assertEqual(wait.call_count, 1)
            wait.side_effect = alpha.subprocess.TimeoutExpired("test", 60)
            self.assertFalse(alpha.step(("make", "check"), log, 1, {}, self.home, tests=True))
            child.kill.assert_called_once()
            self.assertIn("Stopped after 1", log.read_text())

    def test_every_upload_is_an_alpha(self):
        for app in alpha.APPS:
            self.assertEqual((app.upload[0], app.trial[0]), ("--alpha", "--alpha"))

    def test_the_build_number_is_read(self):
        self.assertEqual(self.build(), "build 20261227.5")
        self.assertEqual(alpha.step.call_args.args[0], (str(self.home / LANE.script), "--alpha"))

    def test_failed_tests_stop_the_upload(self):
        with self.assertRaises(alpha.Failed):
            self.build(steps=[False])
        self.assertEqual(alpha.step.call_count, 1)

    def test_a_branch_without_alpha_never_reaches_the_script(self):
        with self.assertRaises(alpha.Failed):
            self.build(script="--play)")
        alpha.step.assert_not_called()

    def test_locking_the_mac_is_not_the_commits_fault(self):
        with self.assertRaises(alpha.Later):
            self.build(steps=[True, False], locked=[False, True])
        alpha.tidy.assert_called_once()

    def test_only_the_build_gets_the_key(self):
        with mock.patch.dict(os.environ, {"BOTLANE_ASC_KEY_ID": "another", "ASC_KEY_ID": "another"}):
            self.build(app=DRILL, key={"KEY_ID": "x"}, locked=[])
        tests, build = (call.args[3] for call in alpha.step.call_args_list)
        self.assertEqual([name for name in tests if "ASC_" in name], [])
        self.assertEqual({name: build[name] for name in build if "ASC_" in name}, {"DRILL_ASC_KEY_ID": "x"})

    def test_with_a_key_a_failure_is_not_put_down_to_the_lock(self):
        with self.assertRaises(alpha.Failed):
            self.build(key={"KEY_ID": "x"}, steps=[True, False], locked=[])

    def test_only_old_builds_go(self):
        for n in range(5):
            (self.home / "b" / str(n)).mkdir(parents=True)
            os.utime(self.home / "b" / str(n), (n, n))
        alpha.tidy(self.home / "b")
        self.assertEqual(sorted(p.name for p in (self.home / "b").iterdir()), ["2", "3", "4"])


class Key(Base):
    def test_no_file_means_no_key(self):
        self.assertEqual(alpha.signing(""), {})

    def test_the_path_is_made_whole(self):
        found = alpha.signing(key_file(self.home))
        self.assertEqual(found, {"KEY_ID": "a", "ISSUER_ID": "b-1", "KEY_PATH": str((self.home / "k.p8").resolve())})

    def test_what_is_wrong_is_said_without_the_values(self):
        rest = "\nX_ASC_ISSUER_ID=b\nX_ASC_KEY_PATH="
        for text in ("X_ASC_KEY_ID=secret", f"X_ASC_KEY_ID=secret{rest}/nowhere", f"X_ASC_KEY_ID=secret;{rest}k.p8"):
            with self.assertRaises(alpha.Stop) as stop:
                alpha.signing(key_file(self.home, text))
            self.assertNotIn("secret", str(stop.exception))


class TurningOn(Base):
    def setUp(self):
        super().setUp()
        self.put(start=mock.Mock(), off=mock.Mock())
        alpha.save({"apps": {DRILL.name: ["o/drill", "/y"]}, "tried": {}, "comments": {}})

    def test_the_key_is_kept_until_it_is_dropped(self):
        alpha.on([], key_file(self.home))
        alpha.on([])
        self.assertEqual(alpha.load()["key"], str((self.home / "key.env").resolve()))
        alpha.on([], "off")
        self.assertEqual(alpha.load()["key"], "")

    def test_a_key_that_is_gone_is_said_at_once(self):
        alpha.on([], key_file(self.home))
        (self.home / "k.p8").unlink()
        alpha.start.reset_mock()
        with self.assertRaises(alpha.Stop):
            alpha.on([])
        alpha.start.assert_not_called()

    def test_not_while_a_build_runs(self):
        with alpha.alone(), self.assertRaises(alpha.Stop):
            alpha.on([], key_file(self.home))
        alpha.off.assert_not_called()
        self.assertNotIn("key", alpha.load())

    def test_the_first_look_finds_the_lock_free(self):
        def look():
            with alpha.alone():
                pass

        alpha.start.side_effect = look
        alpha.on([])


if __name__ == "__main__":
    unittest.main()
