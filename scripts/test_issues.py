"""Offline end-to-end checks for the issue logger, in throwaway projects and a throwaway inbox."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


class Case(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name) / "project"
        self.root.mkdir()
        self.home = Path(project.name) / "home"
        self.env = {**os.environ, "ISSUE_LOGGER_HOME": str(self.home), "PYTHONIOENCODING": "utf-8"}
        self.env.pop("CLAUDE_CODE_REMOTE", None)
        self.log = self.root / "docs/ISSUES.md"
        self.tool = self.root / "scripts/issues.py"
        self.tool.parent.mkdir()
        shutil.copyfile(Path(__file__).with_name("issues.py"), self.tool)
        self.run_tool("--init")
        self.id = self.run_tool("--id").strip()
        self.record = f"""
### {self.id}

Low · search · navigation · Back resets the query

**Check** Enter a query, open a result and return on a short phone.

- 2026-12-01 | report | Tester | unknown | Search resets on Back.
"""

    def run_tool(self, *args, ok=True):
        result = subprocess.run([sys.executable, str(self.tool), *args], cwd=self.root, env=self.env,
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout if ok else result.stderr

    def append(self, events):
        with self.log.open("a", encoding="utf-8") as log:
            log.write(events)


class IssueLogTests(Case):
    """The log itself, as Markdown edited by hand."""

    def test_single_sighting_refutation_and_disclosure(self):
        self.assertRegex(self.id, r"^ISS-[0-9A-F]{6}$")
        self.append(self.record)
        self.assertIn("Needs check", self.run_tool("--find", "BACK"))
        self.assertIn("stale", self.run_tool("--check", ok=False))
        self.append("- 2026-12-02 | refute | Reviewer | b1 | The recording shows Clear was tapped.\n")
        self.assertIn("Refuted", self.run_tool("--find", "search"))
        self.assertIn("Clear", self.run_tool("--since", "2026-12-02"))
        self.assertNotIn("Tester", self.run_tool("--since", "2026-12-02"))
        self.assertNotIn("search/navigation", self.run_tool("--trends"))

    def test_repeat_failed_retest_and_post_verification_recurrence(self):
        self.append(self.record + """- 2026-12-01 | report | Reviewer | b1 | Same symptom.
- 2026-12-01 | confirm | QA | b1 | Back loses query.
- 2026-12-02 | fix | Dev | b2 | Keep query in search state.
- 2026-12-02 | confirm | QA | b2 | Still lost after rotating.
- 2026-12-03 | fix | Dev | b3 | Keep state across rotation.
- 2026-12-03 | verify | QA | b3 | PASS query persists with and without rotation.
""")
        self.assertIn("Verified", self.run_tool("--find", "search"))
        self.assertIn("1 issue · 2 reports", self.run_tool())
        self.append("- 2026-12-04 | report | Tester | b4 | Lost query again.\n")
        self.assertIn("Needs check", self.run_tool("--find", "search"))
        self.assertNotIn("Regressions 1", self.run_tool("--trends"))
        self.append("- 2026-12-04 | reopen | QA | b4 | Lost after rotation, passed on b3.\n")
        trend = self.run_tool("--trends")
        self.assertEqual(trend.count("First confirmed 1"), 1)
        self.assertEqual(trend.count("Regressions 1"), 1)
        self.assertIn("×3", self.run_tool())
        self.assertIn("Open", self.run_tool("--find", "navigation"))

    def test_invalid_transitions_and_duplicate_ids_fail_before_writing(self):
        self.append(self.record)
        first = self.log.read_text(encoding="utf-8")
        fixed = """- 2026-12-02 | confirm | QA | b1 | Lost query.
- 2026-12-02 | fix | Dev | b2 | Persist query.
"""
        for bad in [self.record, "- 2026-12-01 | reopen | QA | b1 | No earlier pass.\n",
                    fixed + "- 2026-12-02 | verify | Dev | b2 | PASS own fix.\n",
                    fixed + "- 2026-12-02 | verify | QA | b2 | No proof.\n",
                    "<<<<<<< unresolved\n"]:
            with self.subTest(bad=bad):
                self.log.write_text(first + bad, encoding="utf-8")
                self.run_tool("--refresh", ok=False)
                self.assertEqual(self.log.read_text(encoding="utf-8"), first + bad)

    def test_refresh_preserves_history_and_includes_clean_review(self):
        self.append(self.record)
        self.log.write_text(self.log.read_text(encoding="utf-8").replace("## Reviews\n", "## Reviews\n\n- 2026-12-02 | b2 | Clean search review\n"), encoding="utf-8")
        self.run_tool("--refresh")
        saved = self.log.read_text(encoding="utf-8")
        self.assertTrue(saved.endswith(self.record))
        self.assertIn("First confirmed 0", self.run_tool("--trends"))
        self.run_tool("--refresh")
        self.run_tool("--init", ok=False)
        self.assertEqual(saved, self.log.read_text(encoding="utf-8"))
        self.run_tool("--check")


class InboxTests(Case):
    """Findings are saved outside the branch, and private ones never reach a log."""

    def setUp(self):
        super().setUp()
        self.configure(public=False)

    def configure(self, **conf):
        path = self.root / ".agents/skills/issue-logger/project.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"project": "shop", "prefix": "SH", **conf}), encoding="utf-8")

    def add(self, title="Total is wrong", *more, mode="logic", ok=True, text="Saw 2, expected 3."):
        out = self.run_tool("--add", title, "--severity", "High", "--feature", "cart", "--mode", mode, "--source", "Owner",
                            "--build", "b1", "--closing-check", "Add three items", "--text", text, *more, ok=ok)
        return out.split()[0] if ok else out

    def event(self, key, kind, source="Codex", build="b2", text="Seen.", ok=True, *more):
        return self.run_tool("--event", key, "--kind", kind, "--source", source, "--build", build, "--text", text, *more, ok=ok)

    def box(self, name):
        return list((self.home / "shop" / name).glob("*.md"))

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null", *args],
                              cwd=self.root, check=True, capture_output=True, encoding="utf-8").stdout

    def test_a_finding_is_searchable_at_once_and_leaves_the_branch_untouched(self):
        before = self.log.read_text(encoding="utf-8")
        key = self.add()
        self.assertRegex(key, r"^SH-[0-9A-F]{6}$")
        self.assertIn(key, self.run_tool("--find", "total"))
        self.assertIn("1 waiting, 0 private", self.run_tool())
        self.assertEqual(before, self.log.read_text(encoding="utf-8"))
        if os.name == "posix":
            self.assertEqual(self.box("inbox")[0].stat().st_mode & 0o077, 0)

    def test_the_whole_life_of_an_issue_through_the_inbox(self):
        key = self.add()
        self.assertIn("confirm the issue", self.event(key, "fix", "Claude", ok=False))
        self.event(key, "confirm")
        self.event(key, "fix", "Claude")
        self.assertIn("independent", self.event(key, "verify", "Claude", text="PASS mine", ok=False))
        self.event(key, "verify", "Codex", text="PASS three items")
        self.assertIn("Verified", self.run_tool("--find", "total"))
        self.run_tool("--collect")
        self.run_tool("--check")
        self.assertIn("Added 0", self.run_tool("--collect"))

    def test_an_abandoned_branch_loses_nothing_and_main_settles_the_inbox(self):
        self.git("init", "-q", "-b", "main")
        self.run_tool("--refresh")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")
        key = self.add()
        self.git("switch", "-qc", "abandoned")
        self.run_tool("--collect")
        self.git("commit", "-qam", "log")
        self.git("switch", "-q", "main")
        self.git("branch", "-qD", "abandoned")
        self.assertNotIn(key, self.log.read_text(encoding="utf-8"))
        self.assertIn(key, self.run_tool("--find", "total"))
        self.run_tool("--collect")
        self.git("commit", "-qam", "log")
        self.assertEqual(len(self.box("inbox")), 1)
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.assertIn(key, self.run_tool("--find", "total"))
        self.assertEqual((len(self.box("inbox")), len(self.box("merged"))), (0, 1))

    def test_two_sessions_add_to_the_same_issue(self):
        first, second = self.add(), self.add("Coupon is ignored")
        self.run_tool("--collect")
        self.event(first, "report", "Claude", text="Again, from one session.")
        self.event(first, "report", "Codex", text="Again, from another.")
        self.event(second, "note", text="Related.")
        self.run_tool("--collect")
        self.run_tool("--check")
        body = self.log.read_text(encoding="utf-8")
        one = body.split(f"### {first}")[1].split("\n### ")[0]
        self.assertTrue("one session" in one and "another" in one and "Related" not in one, body)
        self.assertIn(f"{first}](#{first.lower()}) ×3", body)

    def test_a_public_project_keeps_findings_private_until_shared(self):
        self.configure(public=True)
        key = self.add()
        self.assertIn("0 waiting, 1 private", self.run_tool())
        self.run_tool("--collect")
        self.assertNotIn(key, self.log.read_text(encoding="utf-8"))
        self.run_tool("--share", key)
        self.run_tool("--collect")
        self.assertIn(key, self.log.read_text(encoding="utf-8"))
        self.run_tool("--check")

    def test_security_and_personal_findings_never_reach_a_public_log(self):
        self.configure(public=True)
        keys = [self.add("Door is open", "--public", mode="security"),
                self.add("Shows an address", "--public", text="Saw someone" + "@company.ca in the list."),
                self.add("Path is shown", "--public", text="It printed /Us" + "ers/someone/thing.")]
        self.assertEqual((len(self.box("inbox")), len(self.box("private"))), (0, 3))
        for key in keys:
            self.run_tool("--share", key, ok=False)
        self.event(keys[0], "note", "Codex", "b2", "More.", True, "--public")
        self.assertEqual(len(self.box("inbox")), 0)
        self.run_tool("--collect")
        self.assertNotIn("SH-", self.log.read_text(encoding="utf-8"))
        self.assertIn("private", self.run_tool("--find", "door"))
        # One written into the log by hand is caught by the check that make check and GitHub run.
        self.append("\n### SH-ABCDEF\n\nHigh · api · security · Open door\n\n**Check** Knock.\n\n- 2026-12-01 | report | T | b | Open.\n")
        self.run_tool("--refresh")
        self.assertIn("should not be in a public log", self.run_tool("--check", ok=False))

    def test_an_unknown_project_counts_as_public_and_a_key_is_never_saved(self):
        (self.root / ".agents/skills/issue-logger/project.json").unlink()
        self.assertIn("private", self.run_tool("--add", "Odd", "--severity", "Low", "--feature", "x", "--mode", "logic",
                                               "--source", "Claude", "--closing-check", "Look", "--text", "Odd."))
        self.configure(public=False)
        error = self.add(text="It logged ghp_" + "a" * 36, ok=False)
        self.assertIn("key or password", error)
        self.assertNotIn("ghp_", error)
        self.assertEqual(self.box("inbox") + self.box("private"), [])

    def test_a_finding_that_no_longer_fits_is_kept_and_shown(self):
        key = self.add()
        self.run_tool("--collect")
        self.event(key, "refute", text="It was a coupon.")
        self.append("- 2099-01-01 | confirm | QA | b3 | Proven.\n")
        path = self.box("inbox")[-1]
        path.write_text(path.read_text(encoding="utf-8").replace("| refute |", "| reopen |"), encoding="utf-8")
        self.assertIn("Needs attention", self.run_tool())
        self.assertIn("Still waiting", self.run_tool("--collect"))
        self.assertTrue(path.exists())

    def test_quality_counts_by_tool_and_warns_against_ranking(self):
        self.add("A", "--made-by", "codex/gpt-6", "--task", "bug-fix")
        out = self.run_tool("--quality")
        self.assertIn("codex/gpt-6 · report 1, asked by the owner 1, task bug-fix 1", out)
        self.assertIn("not a score", out)

    def on_main(self):
        """A repository whose origin/main holds the log as it is now."""
        if not (self.root / ".git").exists():
            self.git("init", "-q", "-b", "main")
        self.run_tool("--refresh")
        self.git("add", "-A")
        self.git("commit", "-qm", "log", "--allow-empty")
        self.git("update-ref", "refs/remotes/origin/main", "main")

    def test_sessions_saving_at_once_while_the_inbox_settles_lose_nothing(self):
        for n in range(6):
            self.add(f"Early {n}")
        self.run_tool("--collect")
        self.on_main()
        with ThreadPoolExecutor(8) as pool:
            keys = list(pool.map(lambda n: self.add(f"Late {n}"), range(8)))
        shown = self.run_tool("--find", "late")
        self.assertTrue(all(key in shown for key in keys))
        self.assertEqual((len(self.box("inbox")), len(self.box("merged"))), (8, 6))

    def test_only_one_of_two_fixes_saved_at_once_is_accepted(self):
        key = self.add()
        self.event(key, "confirm")
        fix = [sys.executable, str(self.tool), "--event", key, "--kind", "fix", "--source", "Claude", "--build", "b3", "--text", "Done."]
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda _: subprocess.run(fix, env=self.env, capture_output=True).returncode, range(2)))
        self.assertEqual(sorted(codes), [0, 1])
        self.assertFalse((self.home / "shop/lock").exists())

    def test_a_broken_log_does_not_stop_a_finding_being_saved(self):
        self.append("<<<<<<< HEAD\n")
        key = self.add()
        self.assertIn(key, self.run_tool("--find", "total"))
        self.assertIn("needs repair", self.run_tool())
        self.run_tool("--collect", ok=False)

    def test_correcting_the_wording_in_review_does_not_bring_the_old_words_back(self):
        self.add()
        self.run_tool("--collect")
        text = self.log.read_text(encoding="utf-8").replace("Saw 2", "Saw two")
        self.log.write_text(text, encoding="utf-8")
        self.on_main()
        self.assertIn("1 report ", self.run_tool())
        self.assertEqual(len(self.box("inbox")), 0)
        self.assertIn("Added 0", self.run_tool("--collect"))

    def test_an_older_branch_still_sees_what_main_has(self):
        self.on_main()
        self.git("branch", "older")
        key = self.add()
        self.run_tool("--collect")
        self.on_main()
        self.run_tool()
        self.git("switch", "-q", "older")
        self.assertIn(key, self.run_tool("--find", "total"))
        self.event(key, "confirm")
        self.assertIn("Open", self.run_tool("--find", "total"))

    def test_sharing_leaves_out_what_was_marked_private_and_shows_the_rest(self):
        self.configure(public=True)
        key = self.add()
        self.event(key, "note", "Claude", "b2", "Customer Acme hit this.", True, "--private")
        self.event(key, "report", "Claude", "b2", "Seen again.")
        out = self.run_tool("--share", key)
        self.assertIn("Seen again", out)
        self.assertNotIn("Acme", out)
        self.run_tool("--collect")
        self.assertNotIn("Acme", self.log.read_text(encoding="utf-8"))
        # A private note does not hide later public updates to a public issue.
        self.assertNotIn("Kept private", self.event(key, "confirm", "Codex", "b2", "Proven.", True, "--public"))
        self.assertIn("stays here", self.run_tool("--share", self.add("Secret plan", "--private"), ok=False))

    def test_the_overview_marks_private_findings(self):
        self.configure(public=True)
        self.add("Door is open", mode="security")
        self.assertRegex(self.run_tool(), r"Door is open · private, do not publish")

    def test_what_was_queued_while_private_stays_out_once_public(self):
        self.add("Door is open", mode="security")
        self.add("Customer Acme complained")
        self.configure(public=True)
        self.assertIn("strangers may read", self.run_tool("--collect"))
        self.assertNotIn("SH-", self.log.read_text(encoding="utf-8"))

    def test_private_lines_are_marked_in_recent_activity(self):
        self.configure(public=True)
        key = self.add("Total is wrong", "--public")
        self.event(key, "note", "Claude", "b2", "Customer Acme hit this.", True, "--private")
        lines = self.run_tool("--since", "2026-01-01").splitlines()
        self.assertTrue([x for x in lines if "Acme" in x][0].endswith("(private, do not publish)"))
        self.assertFalse([x for x in lines if "Saw 2" in x][0].endswith("publish)"))

    def test_an_issue_changed_on_two_branches_does_not_hide_the_others(self):
        key = self.add()
        self.event(key, "confirm")
        self.run_tool("--collect")
        self.on_main()
        self.git("branch", "other")
        fix = "- 2099-01-01 | fix | Dev | b9 | Done {}.\n"
        self.append(fix.format("here"))
        other = self.add("Coupon is ignored")
        self.run_tool("--collect")
        self.on_main()
        self.run_tool()
        self.git("switch", "-q", "other")
        self.append(fix.format("there"))
        self.assertIn(other, self.run_tool("--find", "coupon"))
        self.assertIn(f"{key} was changed here and on main", self.run_tool())

    def test_a_pass_needs_evidence(self):
        key = self.add()
        self.event(key, "confirm")
        self.event(key, "fix", "Claude")
        self.assertIn("with evidence", self.event(key, "verify", "Codex", text="PASS", ok=False))

    def test_the_review_section_is_checked_too(self):
        self.configure(public=True)
        self.log.write_text(self.log.read_text(encoding="utf-8").replace(
            "## Reviews\n", "## Reviews\n\n- 2026-12-02 | b2 | Checked by jane" + "@company.ca\n"), encoding="utf-8")
        self.run_tool("--refresh")
        self.assertIn("personal", self.run_tool("--check", ok=False))

    def test_a_folder_that_cannot_be_written_still_allows_searching(self):
        if os.name != "posix" or os.geteuid() == 0:
            self.skipTest("needs an ordinary user and Unix permissions")
        self.add()
        self.run_tool("--collect")
        self.on_main()
        folder = self.home / "shop"
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        self.assertIn("Total is wrong", self.run_tool("--find", "total"))
        self.assertIn("NOT SAVED", self.add(ok=False))

    def test_shapes_of_secrets_and_addresses(self):
        spec = importlib.util.spec_from_file_location("issues", Path(__file__).with_name("issues.py"))
        tool = importlib.util.module_from_spec(spec)
        sys.modules["issues"] = tool
        spec.loader.exec_module(tool)
        x = "a1B2c3D4" * 5
        for text in ("postgresql://admin:" + x + "@db/x", "password=" + x, "Password: " + x, "AccountKey=" + x, "?sig=" + x,
                     "Authorization: Bearer " + x, "xoxb-" + x, "GOCSPX-" + x, "sk_live_" + x, "sk-" + x, "ASIA" + "A1" * 8,
                     "glpat-" + x, "hf_" + x, "gho_" + x, '"api_key": "' + x + '"', '"password":"' + "OnlyLetters" + '"'):
            self.assertTrue(tool.SECRET.search(text), text)
        for text in ("the token expired", "docs/risk-assessment-notes.md", "task-switching-between-screens", "max_tokens=1000",
                     "The password: field is hidden", "Secret: ask the owner", "https://example.com/a:b", "sign-in token missing"):
            self.assertFalse(tool.SECRET.search(text), text)
        for text in ("jane" + "@company.ca", "/Us" + "ers/jane/x", "/ho" + "me/jane", "C:\\\\Us" + "ers\\\\jane", "10." + "1.2.3",
                     "x1." + "cloud.databricks.com", "a.blob." + "core.windows.net", "0a1b" * 8):
            self.assertTrue(tool.PERSONAL.search(text), text)
        for text in ("GET /api/users/42", "/users/me", "react@18.2.0", "actions/checkout@v4.1.2", "version 1.2.3.4", "127.0.0.1",
                     "0.0.0.0", "t@example.com", "170f28b313fe", "0a1b2" * 8, "Xcode 27.1.0"):
            self.assertFalse(tool.PERSONAL.search(text), text)

    def test_another_repository_can_keep_the_log(self):
        game = self.root / "game"
        (game / "scripts").mkdir(parents=True)
        shutil.copyfile(self.tool, game / "scripts/issues.py")
        self.add("Shared problem")
        self.run_tool("--collect")
        self.tool = game / "scripts/issues.py"
        self.root, outer = game, self.root
        self.configure(public=False, log_owner="shop-app")
        self.assertIn("Shared problem", self.run_tool("--find", "shared"))
        self.assertIn("Collect there", self.run_tool("--collect", ok=False))
        self.assertIn("log lives in shop-app", self.run_tool("--check"))
        self.assertFalse((outer / "game/docs").exists())
        # On its own, it reads the log from the other project's checkout, and says so when it cannot.
        alone = outer.parent / "alone"
        shutil.copytree(game, alone)
        self.tool, self.root = alone / "scripts/issues.py", alone
        shutil.rmtree(self.home)
        self.assertIn("may be missing", self.run_tool("--find", "shared"))
        self.root = outer
        self.on_main()
        (self.home / "projects").mkdir(parents=True)
        (self.home / "projects/shop-app.json").write_text(json.dumps({"project": "shop", "checkout": str(outer)}), encoding="utf-8")
        self.assertIn("Shared problem", self.run_tool("--find", "shared"))

    def test_a_cloud_computer_says_the_finding_must_be_copied(self):
        self.env["CLAUDE_CODE_REMOTE"] = "true"
        out = self.run_tool("--add", "Odd", "--severity", "Low", "--feature", "x", "--mode", "logic", "--source", "Claude",
                            "--closing-check", "Look", "--text", "Odd thing.")
        self.assertIn("temporary", out)
        self.assertIn("Odd thing.", out)


def main():
    """Each test has its own folders and mostly waits for Python to start, so run a few side by side."""
    loader = unittest.defaultTestLoader
    tests = [t for case in (IssueLogTests, InboxTests) for t in loader.loadTestsFromTestCase(case)]

    def run(test):
        result = unittest.TestResult()
        test.run(result)
        return result

    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as pool:
        results = list(pool.map(run, tests))
    bad = [text for r in results for _, text in r.failures + r.errors]
    print(*bad, f"Issue logger tests: {len(tests)} run, {len(bad)} failed.", sep="\n")
    return 1 if bad or not tests else 0


if __name__ == "__main__":
    sys.exit(main())
