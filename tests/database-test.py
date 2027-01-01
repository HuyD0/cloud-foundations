# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Offline checks of the shared database. No Docker, cluster, cloud account or saved record.

`make database-rehearse` tries the same code for real, in a cluster that is removed afterwards.
"""
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "local/database"
sys.path[:0] = [str(HERE), str(ROOT / "local/course")]
import control
import move
import pg
import release as web

NOW = datetime(2027, 1, 31, 3, 30, tzinfo=timezone.utc)
COLUMNS = {"docs": {"owner": "text", "path": "text", "body": "text", "updated_at": "number"}, "lessons": {"id": "text", "position": "whole"}}


def objects(path):
    return {(v["kind"], v["metadata"]["name"]): v for v in yaml.safe_load_all((HERE / path).read_text())}


class NothingByItself(unittest.TestCase):
    """A merge, a check or a timer must never make this server appear."""

    def test_no_app_that_argo_already_runs_includes_it(self):
        apps = [p for p in (ROOT / "local").rglob("*.yaml") if "kind: Application\n" in p.read_text()]
        self.assertGreater(len(apps), 3)
        for path in apps:
            if path != HERE / "application.yaml":
                self.assertNotIn("local/database", path.read_text(), path)
        for path in (ROOT / "local").rglob("kustomization.yaml"):
            if HERE not in path.parents:
                self.assertNotIn("database/", path.read_text(), path)

    def test_no_workflow_or_other_installer_starts_it(self):
        for path in [*(ROOT / ".github").rglob("*.yml"), *(ROOT / "local").rglob("*.py"), *(ROOT / "local").rglob("*.sh"), *(ROOT / "tools").iterdir()]:
            if path.is_file() and HERE not in path.parents:
                text = path.read_text(errors="replace")
                for word in ("database-install", "database-drill-", "database-timer", "database/control", "database/application"):
                    self.assertNotIn(word, text, path)

    def test_every_change_needs_the_owner(self):
        for action in ("install", "backup", "timer-on", "timer-off"):
            with patch.object(sys, "argv", ["control.py", action]), patch.object(pg, "this_mac") as mac, \
                    patch.object(control, "timer") as timer, self.assertRaisesRegex(SystemExit, "Ask the owner"):
                control.main()
            mac.assert_not_called()
            timer.assert_not_called()
        code = (HERE / "alpha.py").read_text()
        self.assertLess(code.index('require(args.owner_approved, "Ask the owner'), code.index("with pg.this_mac()"))

    def test_no_real_move_before_a_copy_off_the_mac(self):
        import alpha
        self.assertFalse(alpha.OFF_THE_MAC)
        with patch.object(sys, "argv", ["alpha.py", "move", "--owner-approved"]), patch.object(pg, "this_mac") as mac, \
                self.assertRaisesRegex(SystemExit, "encrypted copy"):
            alpha.main()
        mac.assert_not_called()

    def test_only_this_mac(self):
        for name in ("GITHUB_ACTIONS", "CI", "DOCKER_HOST", "DOCKER_CONTEXT"):
            with patch.dict(os.environ, {name: "true"}), patch.object(subprocess, "run") as run, self.assertRaises(SystemExit):
                with pg.this_mac():
                    pass
            run.assert_not_called()


class Files(unittest.TestCase):
    def test_the_server_is_private_and_small(self):
        made = objects("foundation.yaml") | objects("claim.yaml") | objects("server/server.yaml")
        self.assertEqual(made["Namespace", "data"]["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
        self.assertEqual(made["NetworkPolicy", "isolated"]["spec"], {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
        self.assertEqual(made["NetworkPolicy", "postgres"]["spec"]["ingress"], [
            {"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "local-course"}},
                       "podSelector": {"matchLabels": {"app": "course"}}}], "ports": [{"port": 5432}]}])
        self.assertEqual(made["Service", "postgres"]["spec"]["type"], "ClusterIP")
        self.assertEqual(made["PersistentVolumeClaim", "shared-data"]["spec"]["storageClassName"], "course-local-retain")
        self.assertFalse(any(kind == "Secret" for kind, _ in made))
        spec = made["Deployment", "postgres"]["spec"]
        self.assertEqual((spec["replicas"], spec["strategy"]["type"]), (1, "Recreate"))
        box, = spec["template"]["spec"]["containers"]
        self.assertRegex(box["image"], "@sha256:[0-9a-f]{64}$")
        self.assertFalse(spec["template"]["spec"]["automountServiceAccountToken"])
        self.assertIn("-clog_min_error_statement=panic", box["args"])
        self.assertIn(f"-cmax_connections={pg.MOST_CONNECTIONS}", box["args"])

    def test_the_door_list_names_exactly_the_apps(self):
        lines = [line.split() for line in (HERE / "server/door-list.conf").read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(lines[0], ["local", "all", "postgres", "peer"])
        self.assertEqual(lines[-1], ["host", "all", "all", "all", "reject"])
        self.assertEqual(lines[1:-1], [["host", db, login, "all", "scram-sha-256"] for db, (login, _) in control.APPS.items()])
        self.assertLessEqual(sum(n for _, n in control.APPS.values()), pg.MOST_CONNECTIONS - pg.KEPT_FREE)

    @unittest.skipUnless(shutil.which("kubectl"), "Render locally with kubectl")
    def test_the_website_differs_only_in_where_it_saves(self):
        def course(path):
            text = subprocess.run(["kubectl", "kustomize", str(ROOT / path)], capture_output=True, text=True, check=True).stdout
            items = list(yaml.safe_load_all(text))
            deploy, = [i for i in items if i["kind"] == "Deployment"]
            box, = deploy["spec"]["template"]["spec"]["containers"]
            env = {e.pop("name"): e for e in box.pop("env")}
            box["readinessProbe"].pop("failureThreshold")
            return deploy, env, len(items)
        (old, before, n), (new, after, m) = course("local/course/workload"), course("local/database/daily-drill")
        self.assertEqual((old, n), (new, m))
        self.assertEqual(after.pop("DRILL_DATABASE_URL"), {"valueFrom": {"secretKeyRef": {"name": "course-shared-database", "key": "database"}}})
        self.assertLessEqual(int(after.pop("DRILL_DB_POOL")["value"]), control.APPS["drill_alpha"][1] - 2)
        before.pop("DRILL_DATABASE_URL")
        self.assertEqual(before, after)


class Backups(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def fill(self, days):
        for day in range(days):
            (self.folder / ((NOW - timedelta(days=day)).strftime("%Y-%m-%dT%H%M%SZ") + ".dump")).touch()

    def test_what_is_kept(self):
        self.fill(400)
        (self.folder / "the-owners-own.dump").touch()
        gone = control.old_ones(self.folder)
        kept = sorted((p.name[:10] for p in self.folder.iterdir() if p not in gone), reverse=True)
        self.assertEqual(kept, ["the-owners", "2027-01-31", "2027-01-30", "2027-01-29", "2027-01-28", "2027-01-27", "2027-01-26", "2027-01-25",
                                "2027-01-24", "2027-01-17", "2027-01-10", "2026-12-31", "2026-11-30", "2026-10-31", "2026-09-30", "2026-08-31"])

    def test_the_only_copies_are_never_too_old_to_keep(self):
        (self.folder / "2020-01-01T000000Z.dump").touch()
        self.assertEqual(control.old_ones(self.folder), [])

    def test_late(self):
        self.assertEqual(control.late(self.folder.parent, [self.folder.name], NOW), [self.folder.name])
        self.fill(1)
        self.assertEqual(control.late(self.folder.parent, [self.folder.name], NOW + timedelta(hours=25)), [])
        self.assertEqual(control.late(self.folder.parent, [self.folder.name], NOW + timedelta(hours=27)), [self.folder.name])

    def test_one_failure_does_not_stop_the_rest_or_remove_an_old_copy(self):
        kube = Mock()
        kube.run.return_value = b"head\n/dev/x 1 1 99999999 1% /data\n"
        (self.folder / "one").mkdir()
        old = self.folder / "one/2020-01-01T000000Z.dump"
        old.touch()
        with patch.object(control, "databases", return_value=["one", "two"]), \
                patch.object(control, "backup_one", side_effect=[pg.Stop("no"), self.folder / "two.dump"]), \
                patch.object(control, "old_ones", side_effect=lambda place: [old] if place.name == "one" else []):
            made, failed = control.backup(kube, self.folder, NOW)
        self.assertEqual((len(made), failed), (1, ["one"]))
        self.assertTrue(old.exists())

    def test_a_failed_night_is_told(self):
        def night(**mac):
            with patch.object(sys, "argv", ["control.py", "nightly"]), patch.object(control, "HOME", self.folder), \
                    patch.object(pg, "this_mac", **mac), patch.object(control, "tell") as tell:
                try:
                    control.main()
                except (SystemExit, OSError, RuntimeError):
                    self.assertEqual(tell.call_count, 1)
                    return "told"
                tell.assert_not_called()
        os.chmod(self.folder, 0o700)
        good = {"return_value": MagicMock()}
        self.assertEqual(night(side_effect=pg.Stop("The cluster is stopped.")), "told")
        with patch.object(control, "backup", return_value=([], ["one"])):
            self.assertEqual(night(**good), "told")
        with patch.object(control, "backup", side_effect=RuntimeError):
            self.assertEqual(night(**good), "told")
        with patch.object(control, "backup", return_value=(["x"], [])):
            self.assertIsNone(night(**good))
            with (self.folder / "lock").open("a") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                self.assertEqual(night(**good), "told")

    def test_a_database_that_disappeared_is_told(self):
        kube = Mock()
        kube.run.return_value = b"head\n/dev/x 1 1 99999999 1% /data\n"
        os.chmod(self.folder, 0o700)
        control.in_use(self.folder, "drill_alpha")
        with patch.object(control, "databases", return_value=[]):
            self.assertEqual(control.backup(kube, self.folder, NOW), ([], ["drill_alpha"]))
            control.in_use(self.folder, "drill_alpha", False)
            self.assertEqual(control.backup(kube, self.folder, NOW), ([], []))

    def test_a_full_disk_is_told(self):
        kube = Mock()
        kube.run.return_value = b"head\n/dev/x 1 1 1000 99% /data\n"
        with patch.object(control, "databases", return_value=[]):
            self.assertEqual(control.backup(kube, self.folder, NOW), ([], ["space"]))


class Moving(unittest.TestCase):
    ROW = {"owner": "local", "path": "/people/1", "body": json.dumps({"key": "a", "state": "removed", "last": 1}), "updated_at": 2}

    def test_the_same_number_written_two_ways_is_the_same(self):
        one, two = ({"docs": [dict(self.ROW, updated_at=n)], "lessons": []} for n in (2, 2.0))
        self.assertEqual(move.form(COLUMNS, one), move.form(COLUMNS, two))

    def test_anything_unknown_stops_it(self):
        good = {"docs": [self.ROW], "lessons": [{"id": "a", "position": 1}]}
        move.form(COLUMNS, good)
        move.form(COLUMNS, dict(good, docs=[dict(self.ROW, saves="x")]))
        for bad in ({"docs": []}, dict(good, more=[]), dict(good, docs=[dict(self.ROW, new=1)]), dict(good, docs=[dict(self.ROW, updated_at="2")]),
                    dict(good, docs=[dict(self.ROW, updated_at=float("nan"))]), dict(good, docs=[dict(self.ROW, updated_at=True)]),
                    dict(good, lessons=[{"id": "a", "position": 1.0}]), dict(good, lessons=[{"id": "a", "position": 1, "saves": "x"}])):
            with self.assertRaises(SystemExit):
                move.form(COLUMNS, bad)

    def test_a_visit_is_no_decision_but_a_removal_is(self):
        def found(**fields):
            return move.decisions({"docs": [dict(self.ROW, body=json.dumps({"key": "a", "state": "approved", "last": 1, **fields}))]})
        self.assertEqual(found(), found(last=99))
        for change in ({"state": "removed"}, {"ai": 3}, {"out": 4.5}, {"requested_at": 1}):
            self.assertNotEqual(found(), found(**change))

    def test_a_persons_words_never_become_a_command(self):
        self.assertRegex(pg.packed("'); DROP TABLE docs; -- é"), r"^convert_from\(decode\('[0-9a-f]+', 'hex'\), 'UTF8'\)$")

    def test_an_interrupted_file_never_gets_the_real_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError):
                pg.write_private(Path(tmp) / "x", b"one")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_a_private_file_is_never_replaced_or_shared(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pg.write_private(Path(tmp) / "x", b"one")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                pg.write_private(path, b"two")
            os.chmod(tmp, 0o755)
            with self.assertRaises(SystemExit):
                pg.private_folder(tmp)


class GoingBack(unittest.TestCase):
    """Every part can be cut off, and a second try must not undo what people did in between."""

    def setUp(self):
        import alpha
        self.alpha = alpha
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "alpha"
        self.home.mkdir(mode=0o700)
        self.now = alpha.notes(self.home)
        pg.write_private(self.now / "journal.json", json.dumps({"choice": {}, "admins": move.digest(["a"])}).encode())
        self.site, self.carry = Mock(), Mock()
        self.site.admins.return_value = {"a"}
        pg.write_private(self.now / "verified.json", b'{"records": "same"}')
        for where, name, value in ((alpha, "left_over", True), (alpha, "mine", "7 8"), (alpha, "whole", "same"), (control, "shut_out", None), (pg, "sql", "")):
            fake = patch.object(where, name, return_value=value)
            setattr(self, name, fake.start())
            self.addCleanup(fake.stop)

    def undo(self):
        return self.alpha.undo(self.site, None, self.home, self.home.parent / "backups", self.carry)

    def test_a_second_try_never_copies_again_once_the_site_is_open(self):
        (self.now / "opened").touch()
        (self.now / "created").write_text("7 8")
        self.shut_out.side_effect = pg.Refused("down")
        with self.assertRaises(pg.Refused):
            self.undo()
        self.site.open.assert_called_once()  # Azure is back, although the database server is broken
        self.shut_out.side_effect = None
        self.undo()
        self.assertEqual((self.carry.call_count, self.site.shut.call_count, self.site.open.call_count), (1, 1, 1))
        self.sql.assert_not_called()  # people used it, so it is kept
        self.assertFalse(self.now.exists())

    def test_cut_off_after_the_copy(self):
        (self.now / "opened").touch()
        (self.now / "created").write_text("7 8")
        self.site.open.side_effect = OSError
        with self.assertRaises(OSError):
            self.undo()
        self.site.open.side_effect = None
        self.undo()
        self.carry.assert_called_once()

    def test_the_notes_go_all_at_once(self):
        (self.now / "opened").touch()
        (self.now / "created").write_text("7 8")
        with patch.object(Path, "rename", side_effect=OSError), self.assertRaises(OSError):
            self.undo()
        self.assertEqual({p.name for p in self.now.iterdir()}, {"journal.json", "verified.json", "opened", "created", "admins", "carried", "back"})
        self.undo()
        self.sql.assert_not_called()

    def test_a_database_this_move_did_not_make_is_never_touched(self):
        self.undo()
        self.alpha.notes(self.home)
        pg.write_private(self.now / "journal.json", json.dumps({"choice": {}, "admins": move.digest(["a"])}).encode())
        (self.now / "created").write_text("9 9")
        with patch.object(self.alpha, "now", return_value=NOW):
            self.undo()
        self.sql.assert_not_called()
        self.shut_out.assert_not_called()

    def test_an_unopened_move_removes_only_its_own(self):
        (self.now / "created").write_text("7 8")
        self.undo()
        self.assertEqual([c.args[1].split()[:2] for c in self.sql.call_args_list], [["DROP", "DATABASE"], ["DROP", "ROLE"]])
        self.carry.assert_not_called()

    def test_nothing_is_copied_from_another_database(self):
        (self.now / "opened").touch()
        (self.now / "created").write_text("9 9")
        with self.assertRaises(SystemExit):
            self.undo()
        self.carry.assert_not_called()
        self.site.open.assert_not_called()

    def test_a_changed_database_is_kept(self):
        (self.now / "created").write_text("7 8")
        self.whole.return_value = "other"
        self.undo()
        self.shut_out.assert_called_once()
        self.sql.assert_not_called()

    def test_an_administrator_added_while_it_goes_back_keeps_it_closed(self):
        (self.now / "opened").touch()
        (self.now / "created").write_text("7 8")
        self.site.admins.side_effect = [{"a", "on purpose"}, {"a", "on purpose", "late"}]
        with self.assertRaises(SystemExit):
            self.undo()
        self.site.open.assert_not_called()

    def test_a_new_administrator_keeps_it_closed(self):
        self.site.admins.return_value = {"a", "b"}
        with self.assertRaises(SystemExit):
            self.undo()
        self.site.open.assert_not_called()

    def test_a_storage_choice_is_never_lost(self):
        web_ = Mock(BASE=self.home)
        site = self.alpha.Site(Mock(web=web_), {}, None)
        (self.home / "alpha-tables.json").write_text("{}")
        with patch.object(pg, "replace_private", side_effect=OSError), self.assertRaises(OSError):
            site.pin(True, {"revision": "a"})
        self.assertTrue((self.home / "alpha-tables.json").exists())
        site.pin(True, {"revision": "a"})
        self.assertEqual([p.name for p in self.home.glob("alpha-*")], ["alpha-shared.json"])
        site.pin(False, {"revision": "b"})
        self.assertEqual([p.name for p in self.home.glob("alpha-*")], ["alpha-tables.json"])

    def test_another_rule_that_lets_people_in_stops_it(self):
        mine = {"metadata": {"name": "course"}, "spec": {"podSelector": {"matchLabels": {"app": "course"}}, "policyTypes": ["Ingress", "Egress"],
                                                         "ingress": [], "egress": [self.alpha.TO_SHARED]}}
        def site(*others):
            ops = Mock(LOGIN=["login"], ROUTE={}, web=Mock(BASE=self.home))
            ops.get.return_value = {"spec": {"template": {"metadata": {"labels": {"app": "course", "part": "web"}}}}}
            rules = [mine, *({"metadata": {"name": "x"}, "spec": o} for o in others)]
            pods = [{"metadata": {"labels": {"app": "course", "added": "later"}}}]
            ops.k.side_effect = lambda _, kind, *a: json.dumps({"items": pods if kind == "pods" else rules}).encode()
            return self.alpha.Site(ops, {}, None)
        names = self.alpha.names()
        site({"podSelector": {}}, {"podSelector": {}, "egress": names}, {"podSelector": {"matchLabels": {"app": "login"}}, "ingress": [{}]}).stays_shut()
        for other in ({"podSelector": {}, "ingress": [{}]}, {"podSelector": {"matchExpressions": [1]}, "ingress": [{}]},
                      {"podSelector": {"matchLabels": {"part": "web"}}, "ingress": [{}]},
                      {"podSelector": {"matchLabels": {"added": "later"}}, "ingress": [{}]}, {"podSelector": {}, "egress": [{}]}):
            with self.assertRaises(SystemExit):
                site(other).stays_shut()


class Releases(unittest.TestCase):
    """The web update job must know where Alpha saves, or it would back up the wrong database before an update."""

    def test_the_release_job_follows_the_one_private_choice(self):
        repo, pin, support = "https://example.invalid/source", "b" * 40, "a" * 40
        config = {"foundation": repo}
        def app(path, prune):
            return {"project": web.ALPHA, "destination": {"server": "https://kubernetes.default.svc", "namespace": web.ALPHA},
                    "source": {"repoURL": repo, "targetRevision": pin, "path": path, "kustomize": {"images": [web.OVERRIDE + web.IMAGE + "c" * 40]}},
                    "syncPolicy": {"automated": {"selfHeal": True, "prune": prune}}}
        def answers(spec):
            def kube(ns, what, kind, name, *args):
                if name == web.ALPHA:
                    return json.dumps({"spec": spec, "metadata": {"uid": "1"}})
                part = "proxy" if name.endswith("-login") else "postgres"
                return json.dumps({"spec": {"project": name, "destination": spec["destination"], "syncPolicy": {"automated": {"selfHeal": True}},
                                            "source": {"repoURL": repo, "targetRevision": support, "path": "local/course/" + part}},
                                   "status": {"sync": {"status": "Synced", "revision": support}, "health": {"status": "Healthy"}}})
            return kube
        with tempfile.TemporaryDirectory() as tmp, patch.object(web, "BASE", Path(tmp)):
            def selected(path, prune):
                with patch.object(web, "kube", side_effect=answers(app(path, prune))):
                    return web.selected(web.ALPHA, config)[1]
            shared = web.SHARED_PATH
            with self.assertRaises(web.Hold):
                selected(shared, True)  # no private choice was made
            web.save("alpha-shared.json", {"revision": pin, "support": support})
            self.assertEqual(selected(shared, True), "c" * 40)
            for path, prune in ((shared, False), (web.TABLES_PATH, False), ("local/course/workload", True)):
                with self.assertRaises(web.Hold):
                    selected(path, prune)
            web.save("alpha-tables.json", {"revision": pin, "support": support})
            with self.assertRaises(web.Hold):
                selected(shared, True)  # two choices

    def test_the_site_script_checks_exactly_where_the_site_saves(self):
        text = (ROOT / "local/course/control.sh").read_text()
        code = re.search(r"saves_in_shared\(\) \{.*?-c '\n(.*?)'\n\}", text, re.S)[1]
        good = "postgresql+psycopg://drill_alpha_app:" + "a" * 64 + "@postgres.data.svc.cluster.local:5432/drill_alpha"
        for url, fine in ((good, True), (good + "?host=other", False), (good.replace("data.svc", "local-course.svc"), False), (good + "2", False)):
            done = subprocess.run([sys.executable, "-c", code], env={"DRILL_DATABASE_URL": url}, capture_output=True)
            self.assertEqual(done.returncode == 0, fine, url)

    def test_the_site_script_copies_the_database_in_use(self):
        text = (ROOT / "local/course/control.sh").read_text()
        body = text[text.index("backup() {"):text.index("storage() {")]
        self.assertRegex(body, re.compile(r"if \[\[ \$profile == shared \]\]; then\s+where=data\s+database=drill_alpha"))
        self.assertIn('kubectl -n "$where" exec deploy/postgres -- pg_dump -U postgres -d "$database"', body)


if __name__ == "__main__":
    unittest.main()
