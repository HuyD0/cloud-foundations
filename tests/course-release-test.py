"""Web delivery tests use fake state and never reach GitHub, Docker or the Mac."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


def module(name):
    source = Path(__file__).resolve().parents[1] / "local/course" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, source)
    code = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(code)
    return code


web = module("release")
setup = module("install_release")
SHA, OLD, NEW = "a" * 40, "b" * 40, "c" * 40
DIGEST, LAST = "sha256:" + "a" * 64, "sha256:" + "b" * 64
CONFIG = {"repo": "sample/course", "foundation": "https://example.invalid/source"}
JOB = dict(commit=SHA, run=42, job=91, attempt=2)
CANDIDATE = dict(JOB, digest=DIGEST)
BEFORE = dict(commit=OLD, digest=LAST, uid="original", config="f" * 40)
AFTER = dict(BEFORE, commit=SHA, digest=DIGEST)


class Release(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.change("BASE", self.base)

    def change(self, name, value):
        p = patch.object(web, name, value)
        p.start()
        self.addCleanup(p.stop)

    def fake(self, name, **kwargs):
        p = patch.object(web, name, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock

    def test_timer_can_only_poll(self):
        spec = setup.spec()
        self.assertEqual(spec["StartInterval"], 600)
        self.assertEqual(spec["ProgramArguments"][-1], "poll")
        self.assertNotIn("promote", str(spec))
        self.assertNotIn("KeepAlive", spec)

    def test_change_range_includes_old_paths_and_rejects_truncation(self):
        response = dict(status="ahead", behind_by=0, files=[{"filename": "ios/file"}])
        self.fake("gh", return_value=response)
        self.assertFalse(web.changed("sample/course", OLD, SHA))
        for file in ("deploy/app/include_cached.py", "deploy/app/check.sh", "deploy/app/IncludedApps.Dockerfile"):
            response["files"][0]["filename"] = file
            self.assertTrue(web.changed("sample/course", OLD, SHA))
        response["files"][0]["filename"] = "ios/file"
        response["files"][0]["previous_filename"] = "src/old"
        self.assertTrue(web.changed("sample/course", OLD, SHA))
        response["files"] *= 300
        with self.assertRaises(web.Hold):
            web.changed("sample/course", OLD, SHA)

    def test_failed_or_hosted_check_cannot_supply_a_receipt(self):
        def verify(api, *args):
            api("jobs")
            raise SystemExit("HOLD. Required test missing.")
        self.fake("files", return_value=set())
        job = dict(labels=["ubuntu"], conclusion="success")
        self.fake("gh", return_value={"jobs": [job]})
        with self.assertRaisesRegex(web.Hold, "hosted"):
            web.evidence("sample/course", SHA, verify)
        job["labels"] = ["self-hosted"]
        with self.assertRaisesRegex(web.Hold, "test missing"):
            web.evidence("sample/course", SHA, verify)

    def comparison(self, *paths):
        diff = dict(status="ahead", ahead_by=2, behind_by=0, base_commit={"sha": SHA},
                    merge_base_commit={"sha": SHA}, files=[dict(filename=p, status="modified") for p in paths])
        def tree():
            return dict(truncated=False, tree=[
                dict(path=name, type="tree", mode="040000", sha=OLD)
                for name in ("src", "deploy", ".github", ".claude", "content-packs", "uv.lock", "pyproject.toml")])
        values = {f"compare/{SHA}...{NEW}?per_page=1": diff,
                  "git/trees/" + SHA: tree(), "git/trees/" + NEW: tree()}
        self.fake("gh", side_effect=lambda repo, path: values[path])
        return diff, values["git/trees/" + NEW]

    def test_website_change_hidden_among_unrelated_files_stops_promotion(self):
        diff, tree = self.comparison("ios/Screen.swift", "releases/drill.json", "docs/Guide.md")
        web.same_website(CONFIG["repo"], SHA, NEW)
        for name in ("src/drill/lesson.py", "deploy/app/check.sh", ".github/workflows/test.yml",
                     "scripts/premerge.py", "scripts/mac_job.py", "uv.lock", "content-packs/topic",
                     ".claude/skills/vet-ai-use-case/rule", "pyproject.toml", "new-tool"):
            with self.subTest(name=name), self.assertRaisesRegex(web.Hold, "reviewed paths"):
                diff["files"][-1]["filename"] = name
                web.same_website(CONFIG["repo"], SHA, NEW)
        diff["files"][-1] = dict(status="renamed", filename="docs/old.md", previous_filename="src/old.md")
        with self.assertRaises(web.Hold):
            web.same_website(CONFIG["repo"], SHA, NEW)
        diff["files"].pop()
        tree["tree"][0]["sha"] = NEW
        with self.assertRaisesRegex(web.Hold, "sources differ"):
            web.same_website(CONFIG["repo"], SHA, NEW)
        tree["truncated"] = True
        with self.assertRaisesRegex(web.Hold, "Incomplete"):
            web.same_website(CONFIG["repo"], SHA, NEW)

    def test_uncertain_comparisons_never_qualify(self):
        diff, _ = self.comparison("README.md")
        original = diff.copy()
        for change in (dict(status="diverged"), dict(behind_by=1), dict(merge_base_commit={"sha": OLD}),
                       dict(files=[]), dict(files=original["files"] * 300),
                       dict(files=[dict(filename="docs/new.md", status="renamed")])):
            diff.update(original)
            diff.update(change)
            with self.assertRaises(web.Hold):
                web.same_website(CONFIG["repo"], SHA, NEW)

    def test_newer_push_needs_its_own_successful_checks_without_inventing_an_image_job(self):
        run = dict(head_sha=NEW, event="push", head_branch="main", path=".github/workflows/test.yml",
                   id=17, run_attempt=2, status="completed", conclusion="success", actor=dict(id=2),
                   triggering_actor=dict(id=2), repository=dict(private=True, full_name=CONFIG["repo"], owner=dict(id=2)))
        runs = [run]
        self.fake("gh", return_value=dict(workflow_runs=runs))
        self.fake("files", return_value={"ios/Screen.swift"})
        def verify(api, sha, number, base, changed):
            self.assertEqual((sha, number, base, changed), (NEW, None, NEW, {"ios/Screen.swift"}))
            api("runs")
        self.assertEqual(web.main_checks(CONFIG["repo"], NEW, verify), (17, 2))
        for change in (dict(id=18, conclusion=None, status="queued"), dict(id=18, conclusion="failure"),
                       dict(id=18, triggering_actor=dict(id=3)), dict(path=".github/workflows/app-image.yml")):
            runs[:] = [run, dict(run, **change)]
            with self.assertRaises(web.Hold):
                web.main_checks(CONFIG["repo"], NEW, verify)
        for change in (dict(head_sha=OLD), dict(event="pull_request"), dict(head_branch="feature")):
            runs[:] = [dict(run, **change)]
            with self.assertRaisesRegex(web.Hold, "Missing"):
                web.main_checks(CONFIG["repo"], NEW, verify)

    def test_only_one_full_matching_receipt(self):
        proof = f"2026-01-01T01:01:01Z Verified web image {SHA} {DIGEST}\n"
        run = self.fake("run", return_value=proof)
        self.assertEqual(web.image_proof(CONFIG["repo"], JOB), CANDIDATE)
        for text in ["", proof * 2, proof.replace(SHA, OLD), proof.replace(DIGEST, "bad")]:
            run.return_value = text
            with self.assertRaises(web.Hold):
                web.image_proof(CONFIG["repo"], JOB)

    def test_retagged_image_never_imported(self):
        self.fake("docker", return_value=LAST)
        proc = self.fake("run")
        with self.assertRaises(web.Hold):
            web.stage(CANDIDATE)
        proc.assert_not_called()

    def test_import_reuses_the_original_image_id(self):
        cli = self.fake("docker", side_effect=[DIGEST, "", ""])
        self.fake("cluster", return_value='{"images":[]}')
        self.fake("node_image", return_value=DIGEST)
        proc = self.fake("run")
        web.stage(CANDIDATE)
        cli.assert_called_with("tag", DIGEST, web.IMAGE + SHA)
        self.assertEqual(proc.call_args.args[1:4], ("image", "import", web.IMAGE + SHA))

    def test_shared_login_is_explicit_paired_and_beta_only(self):
        def application(name, directory):
            source = dict(repoURL=CONFIG["foundation"], targetRevision=BEFORE["config"], path=directory)
            if name == web.BETA:
                source["kustomize"] = {"images": [web.OVERRIDE + web.IMAGE + OLD]}
            return dict(metadata=dict(uid="original", resourceVersion="3"), spec=dict(
                project=name, source=source,
                destination=dict(server="https://kubernetes.default.svc", namespace=web.BETA),
                syncPolicy=dict(automated=dict(selfHeal=True, prune=False))),
                status=dict(health=dict(status="Healthy"), sync=dict(status="Synced",
                            revision=BEFORE["config"], comparedTo=dict(source=source))))

        course = application(web.BETA, "local/course/beta/workload")
        login = application(web.BETA + "-login", "local/course/home/proxy")
        kube = self.fake("kube", side_effect=lambda *args: json.dumps(login if args[3].endswith("-login") else course))
        self.assertEqual(web.selected(web.BETA, CONFIG)[1], OLD)
        course["spec"]["source"]["path"] = web.HOME_PATH
        with self.assertRaises(web.Hold):
            web.selected(web.BETA, CONFIG)
        web.save("shared-home.json", {"revision": OLD})
        with self.assertRaises(web.Hold):
            web.selected(web.BETA, CONFIG)
        web.save("shared-home.json", {"revision": BEFORE["config"]})
        self.assertEqual(web.selected(web.BETA, CONFIG)[1], OLD)
        with self.assertRaises(web.Hold):
            web.selected(web.ALPHA, CONFIG)
        for target, key, value in [
            (course["spec"]["source"], "path", "local/course/beta/workload"),
            (course["spec"]["source"]["kustomize"], "patches", ["unexpected"]),
            (course["spec"]["syncPolicy"]["automated"], "prune", True),
            (login["spec"]["source"], "path", "local/course/beta/proxy"),
            (login["spec"]["source"], "repoURL", "https://different.example.invalid"),
            (login["spec"]["source"], "targetRevision", OLD),
            (login["spec"]["destination"], "namespace", web.ALPHA),
            (login["spec"]["syncPolicy"]["automated"], "prune", True),
            (login["status"]["health"], "status", "Degraded"),
            (login["status"]["sync"], "revision", OLD),
            (login["status"]["sync"], "status", "OutOfSync"),
        ]:
            with self.subTest(key=key, value=value), patch.dict(target, {key: value}), self.assertRaises(web.Hold):
                web.selected(web.BETA, CONFIG)
        # A recovery receipt for the other profile cannot be reused at the same revision.
        with self.assertRaises(web.Hold):
            web.replace(web.BETA, CONFIG, BEFORE, AFTER)
        self.assertTrue(all(call.args[1] == "get" for call in kube.call_args_list))
        self.fake("node_image", return_value=DIGEST)
        web.replace(web.BETA, CONFIG, dict(BEFORE, shared_home=True), AFTER)
        self.assertEqual(kube.call_args.args[1], "patch")
        changes = json.loads(kube.call_args.args[-1])
        self.assertEqual([c["path"] for c in changes if c["op"] != "test"], ["/spec/source/kustomize/images/0"])

        course["spec"]["source"]["path"] = web.BETA_TABLES_PATH
        with self.assertRaises(web.Hold):
            web.selected(web.BETA, CONFIG)
        web.save("beta-tables.json", {"revision": BEFORE["config"], "support": OLD})
        self.assertEqual(web.selected(web.BETA, CONFIG)[1], OLD)
        with self.assertRaises(web.Hold):
            web.replace(web.BETA, CONFIG, dict(BEFORE, shared_home=True), AFTER)
        web.save("shared-home.json", {"revision": OLD})
        with self.assertRaises(web.Hold):
            web.selected(web.BETA, CONFIG)

    def test_shared_image_probe_requires_both_apps_and_engine(self):
        shop = self.base / "shopping"
        shop.mkdir()
        play = self.base / "play"
        play.mkdir()
        for name in ("index.html", "list.js", "list.css"):
            (shop / name).write_text("sample")
        for name in ("shopping.png", "play.png", "play/index.html", "play/drills.json", "play/GLTFLoader.js",
                     "play/three.core.js", "play/three.module.js", "play/RoundedBoxGeometry.js",
                     "play/Reflector.js", "play/BufferGeometryUtils.js"):
            (self.base / name).write_text("sample")
        apps = SimpleNamespace(SHOP=shop, bundle=Mock(return_value=self.base))
        modules = {"drill.server.identity": SimpleNamespace(entra_proxy=Mock()), "drill.server.included_apps": apps}
        with patch.dict("sys.modules", modules), contextlib.redirect_stdout(io.StringIO()) as output:
            exec(web.HOME_CHECK, {})
            self.assertEqual(output.getvalue(), "ready\n")
            for item in (play / "Reflector.js", shop / "list.js", self.base / "play.png"):
                item.write_text("")
                with self.assertRaises(SystemExit):
                    exec(web.HOME_CHECK, {})
                item.write_text("sample")
            apps.bundle.return_value = None
            with self.assertRaises(SystemExit):
                exec(web.HOME_CHECK, {})
            self.assertEqual(output.getvalue(), "ready\n")

    def test_shared_site_checks_the_verified_pod_for_apps_and_sign_in(self):
        source = dict(path="local/course/workload", targetRevision=BEFORE["config"])
        app = dict(metadata=dict(uid="original"), spec=dict(source=source), status=dict(
            health=dict(status="Healthy"), sync=dict(status="Synced", revision=BEFORE["config"],
                                                    comparedTo=dict(source=source))))
        self.fake("selected", return_value=(app, SHA))
        pod = dict(metadata=dict(name="verified"), status=dict(phase="Running", containerStatuses=[
            dict(name="course", ready=True, imageID=DIGEST, image=web.IMAGE + SHA)]))
        self.fake("node_image", return_value=DIGEST)
        kube = self.fake("kube")
        pods = json.dumps(dict(items=[pod]))
        kube.side_effect = [pods, SHA]
        self.assertEqual(web.live(web.ALPHA, CONFIG), AFTER)
        for ns in (web.ALPHA, web.BETA):
            source["path"] = web.HOME_PATH if ns == web.BETA else "local/course/workload"
            for missing in ("", subprocess.CalledProcessError(1, "python")):
                kube.side_effect = [pods, SHA, missing]
                with self.assertRaisesRegex(web.Hold, "private app bundle"):
                    web.live(ns, CONFIG, require_home=ns == web.ALPHA)
            kube.side_effect = [pods, SHA, "ready"]
            self.assertEqual(web.live(ns, CONFIG, require_home=ns == web.ALPHA)["digest"], DIGEST)
            self.assertEqual(kube.call_args.args, (ns, "exec", "verified", "-c", "course", "--",
                                                  "python", "-B", "-c", web.HOME_CHECK))

    def test_shared_promotion_rechecks_candidate_before_patch(self):
        transition = self.ready()
        web.save(web.ALPHA + ".json", dict(candidate=CANDIDATE, after=AFTER))
        target = dict(BEFORE, shared_home=True)
        web.live.side_effect = [AFTER, target, AFTER, target, web.Hold("missing bundle")]
        transition.side_effect = lambda ns, config, target, candidate, check: check()
        with self.assertRaisesRegex(web.Hold, "missing bundle"):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        web.live.assert_called_with(web.ALPHA, CONFIG, require_home=True)
        self.assertFalse(web.read("pending.json"))

    def test_only_the_image_override_can_change(self):
        app = {"metadata": dict(uid="original", resourceVersion="3"), "spec": {
            "source": {"targetRevision": BEFORE["config"]}}}
        self.fake("selected", return_value=(app, OLD))
        self.fake("node_image", return_value=DIGEST)
        command = self.fake("kube")
        web.replace(web.ALPHA, CONFIG, BEFORE, AFTER)
        args = command.call_args.args
        self.assertEqual(args[:4], ("argocd", "patch", "applications.argoproj.io", web.ALPHA))
        changes = json.loads(args[-1])
        self.assertEqual([v["op"] for v in changes], ["test", "test", "test", "replace"])
        self.assertEqual(changes[-1]["path"], "/spec/source/kustomize/images/0")
        self.assertEqual(changes[-1]["value"], web.OVERRIDE + web.IMAGE + SHA)
        app["metadata"]["uid"] = "other"
        with self.assertRaises(web.Hold):
            web.replace(web.BETA, CONFIG, BEFORE, AFTER)
        self.assertEqual(command.call_count, 1)

    def arrange(self):
        self.fake("health")
        self.fake("backup", return_value="dump")
        self.fake("live", return_value=BEFORE)
        return self.fake("replace")

    def test_success_records_a_binding_after_verification(self):
        self.arrange()
        wait = self.fake("wait_for")
        web.transition(web.ALPHA, CONFIG, BEFORE, CANDIDATE, lambda: None)
        wait.assert_called_once_with(web.ALPHA, CONFIG, AFTER)
        self.assertEqual(web.read(web.ALPHA + ".json")["candidate"], CANDIDATE)
        self.assertFalse(web.read("pending.json"))

    def test_main_advance_or_backup_failure_blocks_the_patch(self):
        update = self.arrange()
        def moved():
            raise web.Hold("main advanced")
        with self.assertRaises(web.Hold):
            web.transition(web.ALPHA, CONFIG, BEFORE, CANDIDATE, moved)
        web.backup.side_effect = OSError
        with self.assertRaises(OSError):
            web.transition(web.ALPHA, CONFIG, BEFORE, CANDIDATE, lambda: None)
        update.assert_not_called()

    def test_bad_rollout_restores_the_previous_image(self):
        update = self.arrange()
        self.fake("wait_for", side_effect=[web.Hold("bad health"), None])
        self.fake("selected", return_value=({}, SHA))
        with self.assertRaisesRegex(web.Hold, "Previous image verified"):
            web.transition(web.ALPHA, CONFIG, BEFORE, CANDIDATE, lambda: None)
        self.assertEqual(update.call_args_list[-1].args, (web.ALPHA, CONFIG, AFTER, BEFORE))
        self.assertFalse(web.read("pending.json"))
        self.assertEqual(web.read("failed.json")["candidate"], CANDIDATE)
        self.assertFalse(web.read(web.ALPHA + ".json"))

    def test_unknown_result_prevents_further_updates(self):
        self.arrange()
        self.fake("wait_for", side_effect=subprocess.TimeoutExpired("check", 1))
        self.fake("selected", return_value=({}, SHA))
        with self.assertRaisesRegex(web.Hold, "uncertain"):
            web.transition(web.BETA, CONFIG, BEFORE, CANDIDATE, lambda: None)
        with self.assertRaisesRegex(web.Hold, "Unfinished"):
            web.process(CONFIG, "poll")
        self.assertEqual(web.read("pending.json")["environment"], web.BETA)

    def ready(self, *, real_recheck=False):
        self.fake("check_node")
        self.fake("head", return_value=SHA)
        self.fake("changed", return_value=True)
        self.fake("live", side_effect=lambda ns, config, **kwargs: AFTER if ns == web.ALPHA else BEFORE)
        self.fake("evidence", return_value=JOB)
        self.fake("image_proof", return_value=CANDIDATE)
        self.fake("slot", side_effect=contextlib.nullcontext)
        self.fake("queued_slot", side_effect=contextlib.nullcontext)
        self.fake("health")
        if not real_recheck:
            self.fake("check_source")
        (self.base / "premerge.py").write_text("verify = None")
        return self.fake("transition")

    def test_alpha_and_beta_wait_once_and_release_their_slot_on_error(self):
        for label in ("Alpha", "Beta"):
            with self.subTest(label=label):
                self.check_slot(label)

    def check_slot(self, label):
        stats = Mock()
        guard = dict(directory=lambda: self.base, RunStats=Mock(return_value=stats), WAIT=1800)
        self.fake("message")
        with patch.object(web.runpy, "run_path", return_value=guard), patch.object(web.os, "close") as close:
            stats.acquire.return_value = 17
            with self.assertRaisesRegex(web.Hold, "changed"):
                with web.queued_slot(label):
                    raise web.Hold("changed")
            stats.acquire.assert_called_once_with(self.base, seconds=1800, nested=False)
            close.assert_called_once_with(17)
            stats.finish.assert_called_once_with("controller_error")
            stats.acquire.side_effect = SystemExit("pressure")
            with self.assertRaisesRegex(web.Hold, "resources"):
                with web.queued_slot(label):
                    self.fail("started without a slot")
            close.assert_called_once_with(17)

    def test_stale_queue_entry_stops_before_import_or_backup(self):
        apply = self.ready()
        stage = self.fake("stage")
        web.live.side_effect = None
        web.live.return_value = BEFORE
        web.check_source.side_effect = web.Hold("new push")
        with self.assertRaisesRegex(web.Hold, "new push"):
            web.process(CONFIG, "poll")
        web.queued_slot.assert_called_once_with("Alpha")
        web.slot.assert_not_called()
        web.check_source.side_effect = None
        web.live.side_effect = [BEFORE, AFTER]
        with self.assertRaisesRegex(web.Hold, "Alpha moved"):
            web.process(CONFIG, "poll")
        stage.assert_not_called()
        apply.assert_not_called()

    def test_timer_never_promotes_and_a_second_poll_does_nothing(self):
        apply = self.ready()
        stage = self.fake("stage")
        web.live.side_effect = None
        web.live.return_value = BEFORE
        web.process(CONFIG, "poll")
        self.assertEqual(apply.call_args.args[0], web.ALPHA)
        web.live.return_value = AFTER
        web.process(CONFIG, "poll")
        self.assertEqual(apply.call_count, 1)
        stage.assert_called_once_with(CANDIDATE)

    def test_beta_needs_current_verified_receipt_and_exact_approval(self):
        apply = self.ready()
        stage = self.fake("stage")
        with self.assertRaises(web.Hold):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        web.save(web.ALPHA + ".json", dict(candidate=CANDIDATE, after=AFTER))
        for value in [None, (OLD, DIGEST), (SHA, LAST)]:
            with self.assertRaises(web.Hold):
                web.process(CONFIG, "promote", value)
        apply.assert_not_called()
        web.process(CONFIG, "promote", (SHA, DIGEST))
        self.assertEqual(apply.call_args.args[:4], (web.BETA, CONFIG, BEFORE, CANDIDATE))
        web.queued_slot.assert_called_once_with("Beta")
        web.slot.assert_not_called()
        stage.assert_not_called()
        web.image_proof.return_value = dict(CANDIDATE, attempt=3)
        with self.assertRaises(web.Hold):
            web.process(CONFIG, "promote", (SHA, DIGEST))

    def promotion(self):
        transition = web.transition
        self.ready(real_recheck=True).side_effect = transition
        web.head.return_value = NEW
        web.save(web.ALPHA + ".json", dict(candidate=CANDIDATE, after=AFTER))
        self.comparison("AGENTS.md", "docs/Guide.md", "scripts/pr_checks.py",
                        "scripts/test_ci.py", "tests/test_checks.py")
        self.fake("main_checks", return_value=(77, 1))
        self.fake("backup", return_value="dump")
        self.fake("wait_for")
        self.fake("stage")
        return self.fake("replace")

    def test_non_web_merge_promotes_only_the_original_image_and_records_its_proof(self):
        update = self.promotion()
        result = web.process(CONFIG, "promote", (SHA, DIGEST))
        self.assertEqual(result, f"Beta verified. {SHA} {DIGEST}")
        web.queued_slot.assert_called_once_with("Beta")
        web.slot.assert_not_called()
        web.stage.assert_not_called()
        web.backup.assert_called_once_with(web.BETA)
        update.assert_called_once_with(web.BETA, CONFIG, BEFORE, AFTER)
        self.assertEqual(web.read(web.BETA + ".json")["candidate"], CANDIDATE)
        self.assertEqual([call.args[1] for call in web.evidence.call_args_list], [SHA] * 3)
        self.assertEqual([call.args[1] for call in web.main_checks.call_args_list], [NEW] * 3)

    def test_newer_revision_cannot_supply_approval_or_skip_failing_checks(self):
        update = self.promotion()
        with self.assertRaisesRegex(web.Hold, "Approval"):
            web.process(CONFIG, "promote", (NEW, DIGEST))
        web.main_checks.side_effect = web.Hold("test failed")
        with self.assertRaisesRegex(web.Hold, "test failed"):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        web.queued_slot.assert_not_called()
        web.backup.assert_not_called()
        update.assert_not_called()

    def test_changes_during_beta_wait_stop_before_health_or_backup(self):
        update = self.promotion()
        web.queued_slot.side_effect = web.Hold("queue timed out")
        with self.assertRaisesRegex(web.Hold, "timed out"):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        web.queued_slot.side_effect = contextlib.nullcontext
        web.main_checks.side_effect = [(77, 1), (77, 2)]
        with self.assertRaisesRegex(web.Hold, "rerun"):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        web.main_checks.side_effect = None
        web.evidence.side_effect = [JOB, dict(JOB, attempt=3)]
        with self.assertRaisesRegex(web.Hold, "rerun"):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        web.evidence.side_effect = None
        for states, reason in (([AFTER, BEFORE, BEFORE], "Alpha changed"),
                               ([AFTER, BEFORE, AFTER, AFTER], "Beta moved")):
            web.live.side_effect = states
            with self.assertRaisesRegex(web.Hold, reason):
                web.process(CONFIG, "promote", (SHA, DIGEST))
        web.health.assert_not_called()
        web.backup.assert_not_called()
        update.assert_not_called()
        self.assertFalse(web.read("pending.json"))

    def test_moving_main_or_changed_receipt_after_backup_blocks_beta_patch(self):
        update = self.promotion()
        web.head.side_effect = [NEW, NEW, NEW, NEW, OLD]
        with self.assertRaisesRegex(web.Hold, "advanced"):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        web.backup.assert_called_once_with(web.BETA)
        web.head.side_effect = None
        web.backup.side_effect = lambda ns: web.save(web.ALPHA + ".json", {})
        with self.assertRaisesRegex(web.Hold, "records changed"):
            web.process(CONFIG, "promote", (SHA, DIGEST))
        update.assert_not_called()
        self.assertFalse(web.read("pending.json"))

    def test_unrelated_push_never_triggers_automatic_beta(self):
        update = self.promotion()
        web.changed.return_value = False
        for mode in ("poll", "plan"):
            self.assertIn("No web build inputs changed", web.process(CONFIG, mode))
        web.queued_slot.assert_not_called()
        update.assert_not_called()

    def test_manual_queue_failure_updates_status_and_exits_unsuccessfully(self):
        web.save("config.json", CONFIG)
        self.change("HERE", self.base)
        status = self.fake("message")
        self.fake("process", side_effect=web.Hold("queue timed out"))
        args = ["release.py", "promote", SHA, DIGEST, "--owner-approved"]
        with patch.object(web.sys, "argv", args), patch.object(web.sys, "platform", "darwin"), \
                patch.dict(web.os.environ, {}, clear=True), patch.object(web.sys, "stdin", Mock(isatty=lambda: True)):
            with self.assertRaisesRegex(web.Hold, "queue timed out"):
                web.main()
        status.assert_called_once_with("HOLD. queue timed out")


if __name__ == "__main__":
    unittest.main()
