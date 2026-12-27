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

LANE, PLAY, DRILL = alpha.APPS


def pull(number=1, commit="a" * 40, fork=False):
    return {"number": number, "headRefName": "x", "headRefOid": commit, "isCrossRepository": fork, "state": "OPEN"}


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
    def test_the_one_with_the_label(self):
        self.assertEqual(alpha.choose([pull(7)], {})[0]["number"], 7)

    def test_a_branch_from_another_copy_is_never_built(self):
        self.assertIsNone(alpha.choose([pull(fork=True)], {}, again=True)[0])

    def test_two_labels_build_nothing(self):
        found, why = alpha.choose([pull(1), pull(2)], {})
        self.assertIsNone(found)
        self.assertIn("1, 2", why)

    def test_a_commit_is_tried_once_unless_asked(self):
        tried = {"a" * 40: "failed."}
        self.assertIsNone(alpha.choose([pull()], tried)[0])
        self.assertIsNotNone(alpha.choose([pull()], tried, again=True)[0])
        self.assertIsNotNone(alpha.choose([pull(commit="b" * 40)], tried)[0])


class Looking(Base):
    def setUp(self):
        super().setUp()
        self.pulls = {("o/lane", "alpha"): [pull()], ("o/lane", "alpha-play"): [], ("o/drill", "alpha"): []}
        self.locked = False
        self.put(out=self.out, locked=lambda: self.locked, check_out=mock.Mock(), comment=mock.Mock(), check=mock.Mock(),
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


class Checking(Base):
    def setUp(self):
        super().setUp()
        self.pulls, self.files, self.sent = [self.pull(1)], "ios/App.swift", []
        self.put(out=self.out, check_out=mock.Mock(return_value=self.home), step=mock.Mock(return_value=True), look=mock.Mock())
        alpha.save({"apps": {LANE.name: ["o/lane", "/x"]}, "tried": {}, "comments": {}})

    def pull(self, number, commit="a" * 40, fork=False, author="o"):
        return pull(number, commit, fork) | {"author": {"login": author}}

    def out(self, *command, cwd=None):
        if command[0] == "git":
            return self.files if command[1] == "diff" else ""
        if command[1] == "pr":
            return json.dumps(self.pulls)
        self.sent.append(dict(word.split("=", 1) for word in command if "=" in word) | {"commit": command[2][-40:]})
        return ""

    def ran(self):
        return [call.args[1].stem for call in alpha.step.call_args_list]

    def test_the_change_decides_which_checks_run(self):
        every = ["security-scan", "core-tests", "sprint-test-set", "Python-runner"]
        for files, expected in (("ios/App.swift", every), ("scripts/evals/x.py", every), ("README.md\nios/README.md", every[:1])):
            alpha.step.reset_mock()
            self.files = files
            alpha.save(alpha.load() | {"checked": {}})
            alpha.run()
            self.assertEqual(self.ran(), expected)

    def test_a_commit_is_checked_once_and_marked(self):
        alpha.run()
        alpha.run()
        self.assertEqual(alpha.step.call_count, 4)
        self.assertEqual([m["state"] for m in self.sent], ["pending", "success"])
        self.assertEqual(self.sent[1]["description"], "Passed: security scan, core tests, sprint test set, Python runner")

    def test_a_failure_does_not_hide_the_next_check_and_can_be_repeated(self):
        alpha.step.side_effect = [False] + [True] * 7
        alpha.run()
        self.assertEqual(self.sent[-1]["state"], "failure")
        self.assertIn("Failed: security scan.", self.sent[-1]["description"])
        alpha.run()
        self.assertEqual(alpha.step.call_count, 4)
        alpha.run(again=True)
        self.assertEqual(self.sent[-1]["state"], "success")

    def test_code_from_others_is_never_run(self):
        self.pulls = [self.pull(1, fork=True), self.pull(2, author="stranger")]
        alpha.run()
        alpha.check_out.assert_not_called()

    def test_a_package_update_is_scanned_but_not_run(self):
        self.pulls = [self.pull(1, author=alpha.BOT)]
        alpha.run()
        self.assertEqual(self.ran(), ["security-scan"])

    def test_a_mark_that_was_not_sent_goes_later_without_a_second_check(self):
        real = alpha.mark
        self.put(mark=mock.Mock(side_effect=[None, alpha.Stop("GitHub did not answer")]))
        alpha.run()
        self.put(mark=real)
        alpha.run()
        self.assertEqual((alpha.step.call_count, self.sent[-1]["state"]), (4, "success"))

    def test_one_in_trouble_does_not_stop_the_others_or_the_apps(self):
        self.pulls = [self.pull(1), self.pull(2, "b" * 40)]
        alpha.check_out.side_effect = [alpha.Stop("git failed"), self.home]
        alpha.run()
        self.assertEqual(self.sent[-1]["commit"], "a" * 40)
        alpha.look.assert_called_once()

    def test_the_key_never_reaches_a_check(self):
        with mock.patch.dict(os.environ, {"BOTLANE_ASC_KEY_ID": "x"}):
            alpha.run()
        self.assertFalse([n for call in alpha.step.call_args_list for n in call.args[3] if "ASC_" in n])


class Building(Base):
    def build(self, app=LANE, script="--alpha)", steps=(True, True), locked=(False, False), key=None):
        (self.home / app.script).parent.mkdir(parents=True, exist_ok=True)
        (self.home / app.script).write_text(script)
        (alpha.folder(app)).mkdir()
        (alpha.folder(app) / "build.txt").write_text("Uploaded build 20261227.5 from abc. App Store")
        self.put(step=mock.Mock(side_effect=steps), locked=mock.Mock(side_effect=locked), tidy=mock.Mock())
        return alpha.build(app, self.home, upload=True, key=key or {})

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
