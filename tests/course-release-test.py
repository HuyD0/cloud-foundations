"""Web delivery tests use fake state and never reach GitHub, Docker or the Mac."""
import contextlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


def module(name):
    source = Path(__file__).resolve().parents[1] / "local/course" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, source)
    code = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(code)
    return code


web = module("release")
setup = module("install_release")
SHA, OLD = "a" * 40, "b" * 40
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

    def ready(self):
        self.fake("check_node")
        self.fake("head", return_value=SHA)
        self.fake("changed", return_value=True)
        self.fake("live", side_effect=lambda ns, config: AFTER if ns == web.ALPHA else BEFORE)
        self.fake("evidence", return_value=JOB)
        self.fake("image_proof", return_value=CANDIDATE)
        self.fake("slot", side_effect=contextlib.nullcontext)
        self.fake("alpha_slot", side_effect=contextlib.nullcontext)
        self.fake("health")
        self.fake("check_source")
        (self.base / "premerge.py").write_text("verify = None")
        return self.fake("transition")

    def test_alpha_waits_once_and_releases_its_slot_on_error(self):
        stats = Mock()
        guard = dict(directory=lambda: self.base, RunStats=Mock(return_value=stats), WAIT=1800)
        self.fake("message")
        with patch.object(web.runpy, "run_path", return_value=guard), patch.object(web.os, "close") as close:
            stats.acquire.return_value = 17
            with self.assertRaisesRegex(web.Hold, "changed"):
                with web.alpha_slot():
                    raise web.Hold("changed")
            stats.acquire.assert_called_once_with(self.base, seconds=1800, nested=False)
            close.assert_called_once_with(17)
            stats.finish.assert_called_once_with("controller_error")
            stats.acquire.side_effect = SystemExit("pressure")
            with self.assertRaisesRegex(web.Hold, "resources"):
                with web.alpha_slot():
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
        web.alpha_slot.assert_called_once_with()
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
        web.alpha_slot.assert_not_called()
        stage.assert_not_called()
        web.image_proof.return_value = dict(CANDIDATE, attempt=3)
        with self.assertRaises(web.Hold):
            web.process(CONFIG, "promote", (SHA, DIGEST))


if __name__ == "__main__":
    unittest.main()
