# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Offline checks of the shared database. No Docker, cluster, cloud account or saved record.

`make database-rehearse` tries the same code for real, in a cluster that is removed afterwards.
"""
import contextlib
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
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
        self.assertEqual(lines[1:-1], [["host", db, login, "all", "scram-sha-256"] for db, people in control.APPS.items() for login in people])
        self.assertLessEqual(sum(control.logins(control.APPS).values()), pg.MOST_CONNECTIONS - pg.KEPT_FREE)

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
        self.assertLessEqual(int(after.pop("DRILL_DB_POOL")["value"]), control.APPS["drill_alpha"]["drill_alpha_app"] - 2)
        before.pop("DRILL_DATABASE_URL")
        self.assertEqual(before, after)


class Backups(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        fake = patch.object(control, "SELECTION", self.folder / "no-choice")  # never this Mac's own
        fake.start()
        self.addCleanup(fake.stop)

    def fill(self, days):
        for day in range(days):
            (self.folder / ((NOW - timedelta(days=day)).strftime("%Y-%m-%dT%H%M%SZ") + ".dump")).write_text("x")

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

    def test_the_timer_is_off_only_when_the_mac_says_so(self):
        plist = self.folder / "x.plist"
        plist.touch()
        for still_there, code in ((True, 0), (False, 113)):
            with patch.object(control, "PLIST", plist), patch.object(subprocess, "run", return_value=Mock(returncode=code)):
                if still_there:
                    with self.assertRaises(SystemExit):
                        control.timer(False)
                else:
                    control.timer(False)
            self.assertEqual(plist.exists(), still_there)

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
        with patch.object(control, "databases", return_value=["one"]), patch.object(control, "backup_one") as copy:
            self.assertEqual(control.backup(kube, self.folder, NOW), ([], ["space"]))
        copy.assert_not_called()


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

    def test_a_note_is_on_the_disk_with_its_name(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pg, "settle") as settled:
            path = Path(tmp) / "x"
            settled.side_effect = lambda folder: self.assertEqual((folder, path.exists()), (path.parent, True))
            pg.write_private(path, b"one")
            settled.assert_called_once()
            settled.side_effect = lambda folder: None
            pg.replace_private(path, b"two")
            self.assertEqual((path.read_bytes(), settled.call_args.args), (b"two", (path.parent,)))

    def test_an_app_in_use_must_be_able_to_enter(self):
        for answer, fine in (("t", True), ("f", False), ("", False)):
            with patch.object(control, "sql", return_value=answer):
                if fine:
                    control.check_ways_in(None, {"drill_alpha"})
                else:
                    with self.assertRaisesRegex(SystemExit, "no longer enter"):
                        control.check_ways_in(None, {"drill_alpha"})

    def test_a_private_file_is_never_replaced_or_shared(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pg.write_private(Path(tmp) / "x", b"one")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                pg.write_private(path, b"two")
            os.chmod(tmp, 0o755)
            with self.assertRaises(SystemExit):
                pg.private_folder(tmp)


class Item(dict):
    def __init__(self, data, version):
        super().__init__(data)
        self.metadata = {"etag": version}


class Table:
    """Azure's table as far as this code can tell: every write has a version, and a write for an older one is refused."""

    def __init__(self):
        self.items, self.count, self.left = {}, 0, None

    def put(self, data):
        self.count += 1
        self.items[data["PartitionKey"], data["RowKey"]] = Item(data, self.count)

    def turn(self):
        if self.left is not None:
            if not self.left:
                raise ConnectionError
            self.left -= 1

    def same(self, at, etag):
        if at not in self.items or self.items[at].metadata["etag"] != etag:
            raise ConnectionError("modified")

    def list_entities(self):
        return list(self.items.values())

    def create_entity(self, data):
        self.turn()
        if (data["PartitionKey"], data["RowKey"]) in self.items:
            raise ConnectionError("exists")
        self.put(data)

    def update_entity(self, data, mode, etag, match_condition):
        self.turn()
        self.same((data["PartitionKey"], data["RowKey"]), etag)
        self.put(data)

    def delete_entity(self, partition, row, etag, match_condition):
        self.turn()
        self.same((partition, row), etag)
        del self.items[partition, row]


class GoingBack(unittest.TestCase):
    """Undo can be cut off anywhere. A second try must never undo, recreate or lose what someone did in between."""

    def setUp(self):
        import alpha
        self.alpha = alpha
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "alpha"
        self.home.mkdir(mode=0o700)
        self.now = alpha.notes(self.home)
        self.journal = {"id": "m1", "where": move.digest(("here", "drill")), "choice": {}, "admins": move.digest(["a"]), "people": "x", "open": True}
        pg.write_private(self.now / "journal.json", json.dumps(self.journal).encode())
        pg.write_private(self.now / "verified.json", b'{"records": "same"}')
        (self.now / "created").write_text("7 8")
        self.site = Mock()
        self.site.admins.return_value = {"a"}
        self.site.listed.return_value = {"a"}
        self.site.is_open.return_value = True
        self.site.saves_in.return_value = ("here", "drill")
        self.site.open_on_tables.return_value = False
        core = Mock()
        fake = patch.dict(sys.modules, {"azure": Mock(core=core), "azure.core": core})
        fake.start()
        self.addCleanup(fake.stop)
        # `marks` is what the shared database holds; `held` is whether nobody else can write there.
        self.mark, self.held = "same", False
        self.real_seen = alpha.seen
        for where, name, value in ((alpha, "left_over", True), (alpha, "mine", "7 8"), (alpha, "whole", None), (control, "shut_out", None),
                                   (pg, "sql", ""), (alpha, "seen", None), (alpha, "frozen", None)):
            fake = patch.object(where, name, return_value=value)
            setattr(self, name, fake.start())
            self.addCleanup(fake.stop)
        self.whole.side_effect = lambda *_: self.mark
        self.seen.side_effect = lambda *_: ({"docs": [dict(row) for row in self.newer]}, self.mark)

        @contextmanager
        def hold(*_):
            self.held = True
            try:
                yield lambda: None
            finally:
                self.held = False
        self.frozen.side_effect = hold
        # Azure as it was at the move, and the shared database as it is when Alpha closes again.
        self.table = Table()
        for path, body in (("/people/a", "approved"), ("/people/b", "approved"), ("gone", "x"), ("list", "milk")):
            self.table.put(self.entity(self.row(path, body, saves="s1")))
        self.newer = [self.row("/people/a", "approved"), self.row("/people/b", "removed"), self.row("list", "bread"), self.row("new", "y")]
        module = Mock(TABLES={"docs": COLUMNS["docs"]})
        self.azure = alpha.Azure(Mock(_tables={"docs": self.table}), module, lambda _, name, row: self.entity(row),
                                 lambda name, item: {k: v for k, v in item.items() if k not in ("PartitionKey", "RowKey")}, "here")
        pg.write_private(self.now / "azure", alpha.exact(self.azure.read()).encode())

    @staticmethod
    def row(path, body, **more):
        return {"owner": "local", "path": path, "body": json.dumps({"key": path, "state": body}), "updated_at": 1.5, **more}

    @staticmethod
    def entity(row):
        return {"PartitionKey": row["owner"], "RowKey": row["path"].replace("/", "-"), **row}

    def bodies(self):
        return {item["path"]: json.loads(item["body"])["state"] for item in self.table.list_entities()}

    def undo(self, agreed=None):
        return self.alpha.undo(self.site, None, self.azure, self.home, self.home.parent / "backups", agreed)

    def asks(self, agreed=None):
        """Undo stops with a question and changes nothing in Azure. Returns what it said and the code."""
        before = dict(self.table.items)
        with self.assertRaisesRegex(SystemExit, "AGREED=[0-9a-f]{12}$") as no:
            self.undo(agreed)
        self.assertEqual(self.table.items, before)
        self.site.open.assert_not_called()
        return str(no.exception), str(no.exception)[-12:]

    def stays_closed(self, kind=SystemExit, agreed=None):
        with self.assertRaises(kind):
            self.undo(agreed)
        self.site.open.assert_not_called()

    def opened(self):
        (self.now / "opened").touch()

    def by_hand(self, path, body):
        self.table.put(self.entity(self.row(path, body, saves="s1")))

    WANTED = {"/people/a": "approved", "/people/b": "removed", "list": "bread", "new": "y"}
    NOBODY = {**WANTED, "/people/a": "removed"}

    def test_everything_goes_back_and_nothing_is_deleted(self):
        self.opened()
        older = self.bodies()
        self.assertTrue(self.undo())
        self.assertEqual(self.bodies(), self.WANTED)
        self.assertEqual({i["path"]: i.get("saves") for i in self.table.list_entities()}, {"/people/a": "s1", "/people/b": "s1", "list": "s1", "new": None})
        self.sql.assert_not_called()
        self.shut_out.assert_called_once()
        self.assertFalse(self.now.exists())
        kept, = self.home.glob("undone-*/azure-before.json")
        self.assertEqual({row["path"]: json.loads(row["body"])["state"] for row in json.loads(kept.read_bytes())["docs"]}, older)

    def test_cut_off_anywhere_a_person_decides_and_then_it_is_complete(self):
        self.opened()
        start = dict(self.table.items)
        places = [("use_tables", None), ("stop", None), ("shut", None), *(("write", n) for n in range(4)), *(("arrived", n) for n in range(4))]
        for name, count in places:
            with self.subTest(name, count=count):
                self.table.items, self.table.left = dict(start), None
                for note in ("trying", "closed", "azure-before.json", "left", "opening", "reset"):
                    (self.now / note).unlink(missing_ok=True)
                self.site.reset_mock()
                real, writes = self.azure.write, iter(range(count or 0))
                def cut(*args):
                    last = next(writes, None) is None
                    if name == "arrived" or not last:
                        real(*args)
                    if last:
                        raise ConnectionError
                if count is None:
                    getattr(self.site, name).side_effect = ConnectionError
                    self.stays_closed(ConnectionError)
                    getattr(self.site, name).side_effect = None
                else:
                    with patch.object(self.azure, "write", cut):
                        self.stays_closed(ConnectionError)
                said, code = self.asks()
                self.assertIn("cut off", said)
                wrote = name not in ("stop", "shut")
                with patch.object(Path, "rename"):
                    self.assertEqual(self.undo(code), "reset" if wrote else True)
                self.assertEqual(self.bodies(), self.NOBODY if wrote else self.WANTED)
                self.site.open.assert_called_once()

    def test_a_code_is_only_for_the_state_that_was_described(self):
        """Any later change, on either side or to the administrators, needs a new look. A wrong or old code never helps."""
        self.opened()
        self.table.left = 2
        self.stays_closed(ConnectionError)
        self.table.left = None
        half = dict(self.table.items)
        _, code = self.asks()
        self.asks("0" * 12)
        for path, body in (("/people/a", "removed"), ("/people/b", "approved"), ("list", "eggs"), ("more", "z")):
            self.table.items = dict(half)
            self.by_hand(path, body)
            self.assertNotEqual(self.asks(code)[1], code, path)
        self.table.items = dict(half)
        del self.table.items["local", "-people-a"]
        self.asks(code)
        self.table.items = dict(half)
        self.mark = "older"
        self.assertIn("shared database changed", self.asks(code)[0])
        self.mark = "same"
        self.newer = self.newer[:2]
        self.asks(code)
        self.newer = self.newer + [self.row("list", "bread"), self.row("new", "y")]
        self.site.listed.return_value = {"a", "late"}
        self.site.admins.side_effect = OSError
        self.asks(code)
        self.site.listed.return_value = {"a"}
        self.site.admins.side_effect = [OSError, {"a"}]
        self.undo(code)
        self.assertEqual(self.bodies(), self.NOBODY)

    def test_azure_changed_since_the_move(self):
        self.opened()
        self.by_hand("/people/a", "removed")
        said, code = self.asks()
        self.assertIn("would be lost", said)
        self.assertIn("must be let in again", said)
        self.assertEqual(self.undo(code), "reset")  # one look is enough, although the first try has closed the site
        self.assertEqual(self.bodies(), self.NOBODY)

    def test_when_the_two_disagree_on_access_nobody_is_let_in(self):
        """Every way a removal could be forgotten: an older copy put back, or a change by hand, before or after the first write."""
        self.opened()
        start, newer = dict(self.table.items), self.newer
        older = [self.row("/people/a", "approved"), self.row("/people/b", "approved"), self.row("list", "bread"), self.row("new", "y")]
        def put_back():
            self.newer, self.mark = older, "older"
        def by_hand():
            self.by_hand("/people/a", "removed")
        def someone_else():
            self.by_hand("/people/c", "removed")
        def new_one_deleted():
            self.newer = [*newer, self.row("/people/d", "approved")]
        for cut in ("use_tables", "write"):
            for change in (put_back, by_hand, someone_else, new_one_deleted):
                with self.subTest(cut, change=change.__name__), patch.object(Path, "rename"):
                    self.table.items, self.newer, self.mark = dict(start), newer, "same"
                    with patch.object(self.site if cut == "use_tables" else self.azure, cut, side_effect=ConnectionError):
                        self.stays_closed(ConnectionError)
                    change()
                    said, code = self.asks()
                    self.assertIn("must be let in again", said)
                    with patch.object(self.site, "use_tables", side_effect=ConnectionError):
                        self.stays_closed(ConnectionError, code)
                    self.assertEqual(self.undo(self.asks()[1]), "reset")  # a later try remembers it
                    self.assertEqual({state for path, state in self.bodies().items() if "people" in path}, {"removed"})
                    self.assertEqual(self.bodies()["list"], "bread")
                    self.site.open.assert_called_once()
                self.site.open.reset_mock()
                for note in ("trying", "closed", "left", "opening", "reset"):
                    (self.now / note).unlink()
                for copy in self.now.glob("azure-before*.json"):
                    copy.unlink()

    def test_a_lost_database_that_comes_back_half_way_lets_nobody_in(self):
        self.opened()
        self.by_hand("/people/a", "removed")
        with patch.object(self.alpha, "mine", return_value="9 9"):
            _, code = self.asks()
            with patch.object(self.azure, "write", side_effect=ConnectionError):
                self.stays_closed(ConnectionError, code)
        self.assertEqual(self.undo(self.asks()[1]), "reset")
        self.assertEqual(self.bodies(), self.NOBODY)

    def test_a_private_document_of_someone_else_with_the_same_path_stays(self):
        mine, theirs = self.row("/people/a", "approved"), {**self.row("/people/a", "approved"), "owner": "someone"}
        new = self.alpha.nobody_in({"docs": [mine, theirs]}, {"docs": []})["docs"]
        self.assertEqual([(row["owner"], json.loads(row["body"])["state"]) for row in new], [("someone", "approved"), ("local", "removed")])

    def test_a_document_too_big_for_azure_is_left_out_after_a_question(self):
        self.opened()
        real = self.azure.encode
        def encode(module, name, row):
            if row["path"] == "new" or "huge" in row["path"]:
                raise ValueError("too large")
            return real(module, name, row)
        with patch.object(self.azure, "encode", encode):
            said, code = self.asks()
            self.assertIn("1 documents are too big", said)
            self.newer.append(self.row("/people/huge", "approved"))
            self.stays_closed(agreed=code)  # never for a record of who may enter
            self.newer.pop()
            self.assertIs(self.undo(code), True)
        self.assertEqual(self.bodies(), {path: body for path, body in self.WANTED.items() if path != "new"})

    def test_another_list_of_administrators_on_a_later_try_is_a_question(self):
        self.opened()
        with patch.object(self.site, "use_tables", side_effect=ConnectionError):
            self.stays_closed(ConnectionError)
        self.site.admins.return_value = {"a", "someone removed"}
        self.assertIn("administrators changed", self.asks()[0])

    def test_a_table_that_is_gone_counts_as_lost_and_one_too_many_does_not(self):
        for there, kind in (({}, pg.Refused), ({"drill.docs": ["a", "b"], "drill.more": ["x"]}, pg.Stop), ({"drill.docs": ["a"]}, pg.Refused)):
            talk = Mock()
            talk.run.side_effect = lambda text: json.dumps(there) if "json_object_agg" in text else ""
            with patch.object(pg, "talk") as opened, self.assertRaises(kind):
                opened.return_value.__enter__.return_value = talk
                self.real_seen(None, {"docs": {"a": "text", "b": "text"}})

    def test_a_whole_second_is_the_same_time_in_both(self):
        self.opened()
        for row in self.newer:
            row["updated_at"] = 2  # as PostgreSQL writes 2.0
        self.undo()
        self.assertEqual({type(item["updated_at"]) for item in self.table.list_entities()}, {float})
        self.site.open.assert_called_once()

    def test_the_shared_database_is_lost(self):
        """There is a way out, but nobody except an administrator is let in by it."""
        self.opened()
        self.by_hand("/shopping-requests/a", "connected")
        for name, broken in (("mine", {"return_value": "9 9"}), ("mine", {"side_effect": pg.Refused("down")}), ("seen", {"side_effect": pg.Refused("gone")})):
            start = dict(self.table.items)
            self.shut_out.side_effect = pg.Refused("down")
            with self.subTest(name, **broken), patch.object(self.alpha, name, **broken), patch.object(Path, "rename"):
                said, code = self.asks()
                self.assertIn("run undo again", said)
                with patch.object(self.azure, "write", side_effect=ConnectionError):
                    self.stays_closed(ConnectionError, code)
                self.assertEqual(self.undo(self.asks()[1]), "lost")
                self.assertEqual(self.bodies(), {"/people/a": "removed", "/people/b": "removed", "/shopping-requests/a": "revoked", "gone": "x", "list": "milk"})
                self.site.open.assert_called_once()
            self.site.open.reset_mock()
            self.table.items = start
            for note in ("trying", "opening", "lost"):
                (self.now / note).unlink()
            self.assertEqual(len(list(self.now.glob("azure-before*.json"))), 2)
            for copy in self.now.glob("azure-before*.json"):
                copy.unlink()

    def test_a_removal_right_after_the_comparison_is_never_overwritten(self):
        self.opened()
        real = self.azure.look
        for path in ("/people/a", "/people/b"):  # one that undo leaves alone, and one that it would write
            first, before = [True], dict(self.table.items)
            (self.now / "trying").unlink(missing_ok=True)
            def look():
                found = real()
                if first:
                    first.pop()
                    self.by_hand(path, "removed just now")
                return found
            with patch.object(self.azure, "look", look):
                self.stays_closed((SystemExit, ConnectionError))
            self.assertEqual(self.bodies()[path], "removed just now")
            self.asks()
            self.table.items = before

    def test_a_change_while_the_site_starts_keeps_it_closed(self):
        self.opened()
        self.site.use_tables.side_effect = lambda *_: self.by_hand("list", "eggs")
        self.stays_closed()

    def test_once_people_may_be_saving_nothing_is_written_again(self):
        self.opened()
        self.shut_out.side_effect = pg.Refused("down")
        with self.assertRaises(pg.Refused):
            self.undo()
        self.site.open.assert_called_once()  # Azure is back, although the database server is broken
        self.site.open_on_tables.return_value = True
        self.by_hand("/people/a", "removed")  # a real decision on the open site
        self.shut_out.side_effect = None
        self.mark = "changed by hand after that"
        self.undo()
        self.assertEqual(self.bodies()["/people/a"], "removed")
        self.site.shut.assert_called_once()
        self.site.open.assert_called_once()
        left, = self.home.glob("undone-*/left")
        self.assertEqual(left.read_text(), "same")  # so `clear` will refuse the changed copy

    def test_cut_off_around_the_opening_azure_is_the_newest(self):
        self.opened()
        self.site.open.side_effect = OSError
        with self.assertRaises(OSError):
            self.undo()
        self.site.open.reset_mock(side_effect=True)
        self.by_hand("/people/a", "removed")  # it may have been open for a moment
        del self.table.items["local", "new"]
        said, code = self.asks()
        self.assertIn("Azure is the newest", said)
        self.undo(code)
        self.assertEqual(self.bodies(), {"/people/a": "removed", "/people/b": "removed", "list": "bread"})

    def test_nobody_was_let_in(self):
        """Azure is the only truth then. It is never written, and the other copy is kept whatever it holds."""
        before = dict(self.table.items)
        self.undo()
        self.assertEqual(self.table.items, before)
        self.site.open.assert_called_once()
        self.sql.assert_not_called()

    def test_a_move_that_was_cut_off_left_the_site_stopped(self):
        """That alone is no question. Another list of administrators in the settings is."""
        self.site.listed.return_value = {"a", "late"}
        self.site.admins.side_effect = OSError
        self.assertIn("administrators is not", self.asks()[0])
        (self.now / "trying").unlink()
        self.site.listed.return_value = {"a"}
        self.site.admins.side_effect = [OSError, {"a"}]
        self.undo()
        self.site.open.assert_called_once()

    def test_nobody_was_let_in_but_something_changed(self):
        self.mark = "changed"
        _, code = self.asks()
        self.by_hand("/people/a", "changed by hand")
        said, newer = self.asks(code)
        self.assertIn("not as it was", said)
        self.whole.side_effect = pg.Refused("down")
        said, newest = self.asks(newer)
        self.assertIn("does not answer", said)
        with self.assertRaises(pg.Refused):
            self.undo(newest)
        self.site.open.assert_called_once()  # a broken server never keeps Azure closed once a person agreed
        self.assertEqual(self.bodies()["/people/a"], "changed by hand")

    def test_a_move_cut_off_before_azure_was_noted_compares_the_people(self):
        (self.now / "verified.json").unlink()
        (self.now / "azure").unlink()
        self.asks()
        (self.now / "trying").unlink()
        (self.now / "journal.json").write_text(json.dumps({**self.journal, "people": move.digest(move.decisions(self.azure.read()))}))
        self.undo()
        self.site.open.assert_called_once()

    def test_what_no_code_can_pass(self):
        """These are not for a person to agree to. They are wrong."""
        def other(name, **change):
            return patch.object(self.site, name, **change)
        for opened in (False, True):
            if opened:
                self.opened()
            for name, change in (("saves_in", {"return_value": ("elsewhere", "drill")}), ("known", {"side_effect": SystemExit}),
                                 ("tested", {"side_effect": SystemExit}), ("tested", {"side_effect": [None, SystemExit]})):
                (self.now / "trying").unlink(missing_ok=True)
                start = dict(self.table.items)
                with self.subTest(name, opened=opened), other(name, **change), self.assertRaises(SystemExit) as no:
                    self.undo()
                self.assertNotIn("AGREED", str(no.exception))
                self.site.open.assert_not_called()
                self.table.items = start
                (self.now / "azure-before.json").unlink(missing_ok=True)

    def test_another_azure_store_is_not_even_read(self):
        self.azure.where = ("elsewhere", "drill")
        with patch.object(self.azure, "look") as look:
            self.stays_closed()
        look.assert_not_called()
        self.site.shut.assert_not_called()

    def test_a_number_is_never_a_yes(self):
        item = self.entity(self.row("list", "x"))
        found = {("docs", "local", "list"): ({**item, "updated_at": True}, 1)}
        for value, steps in ((1.0, 1), (True, 0), (1, 1)):
            self.assertEqual(len(self.alpha.steps_to(self.azure, found, {"docs": [{**self.row("list", "x"), "updated_at": value}]})), steps)

    def test_nobody_can_write_from_the_first_look_until_it_is_open(self):
        self.opened()
        held = []
        self.seen.side_effect = lambda *_: held.append(self.held) or ({"docs": [dict(row) for row in self.newer]}, self.mark)
        for name in ("use_tables", "open", "look"):
            getattr(self.site, name).side_effect = lambda *_: held.append(self.held)
        self.undo()
        self.assertEqual((held[0], set(held[1:])), (False, {True}))  # the first only asks whether it can be read at all

    def test_administrators(self):
        self.site.admins.return_value = {"a", "b"}
        self.assertIn("administrators is not", self.asks()[0])
        (self.now / "trying").unlink()
        self.opened()
        self.site.admins.side_effect = [{"a", "on purpose"}, {"a", "on purpose", "late"}]
        self.stays_closed()

    def test_a_site_that_was_closed_before_stays_closed(self):
        (self.now / "journal.json").write_text(json.dumps({**self.journal, "open": False}))
        self.site.is_open.return_value, start = False, dict(self.table.items)
        for opened, was_open, opens in ((False, False, 0), (True, False, 0), (True, True, 1)):  # the second: `open` was cut off before it opened
            with self.subTest(opened=opened, was_open=was_open), patch.object(Path, "rename"), patch.object(self.table, "items", dict(start)):
                for name, there in (("opened", opened), ("was-open", was_open)):
                    if there:
                        (self.now / name).touch()
                for name in ("trying", "opening", "left", "azure-before.json"):
                    (self.now / name).unlink(missing_ok=True)
                self.undo()
                self.assertEqual(self.site.open.call_count, opens)

    def test_opening_needs_the_very_database_that_was_moved_and_a_fresh_copy(self):
        (self.now / "verified.dump").write_bytes(b"d")
        proof = {"at": datetime.now(timezone.utc).isoformat(), "backup": hashlib.sha256(b"d").hexdigest(), "image": 1, "records": "same",
                 "admins": move.digest(["a"]), "people": move.digest({})}
        (self.now / "verified.json").write_text(json.dumps(proof))
        self.site.look.return_value, self.site.in_app.return_value = 1, "{}"
        opened = []
        self.site.open.side_effect = lambda *_: opened.append(self.held)
        with patch.object(control, "in_use", return_value={self.alpha.DB}):
            def try_it(good=False):
                with contextlib.nullcontext() if good else self.assertRaises(SystemExit):
                    self.alpha.open_site(self.site, None, self.azure, self.home, self.home.parent / "backups")
            self.mine.return_value = "9 9"
            try_it()
            self.mine.return_value = "7 8"
            self.mark = "changed"
            try_it()
            self.mark = "same"
            self.site.tested.side_effect = SystemExit
            try_it()
            self.site.tested.side_effect = None
            (self.now / "verified.json").write_text(json.dumps({**proof, "at": "2020-01-01T00:00:00+00:00"}))
            try_it()
            self.assertFalse((self.now / "opened").exists())
            (self.now / "verified.json").write_text(json.dumps(proof))
            try_it(good=True)
        self.assertEqual(opened, [True])

    def test_the_notes_go_all_at_once(self):
        self.opened()
        with patch.object(Path, "rename", side_effect=OSError), self.assertRaises(OSError):
            self.undo()
        self.assertTrue({"journal.json", "opened", "created", "opening", "left"} <= {p.name for p in self.now.iterdir()})

    def test_argo_must_run_this_app_in_a_way_this_move_chose(self):
        site = self.alpha.Site(Mock(web=Mock(BASE=self.home, SHARED_PATH="s")), {}, None, "r2")
        spec = {"source": {"path": "t", "targetRevision": "r1", "kustomize": {"images": ["a"]}}, "syncPolicy": {"automated": {"prune": False}}}
        choice = {"uid": "1", "spec": spec, "shared": site.shared(spec)}
        def check(spec, uid="1"):
            with patch.object(site, "app", return_value={"metadata": {"uid": uid}, "spec": spec}):
                site.known(choice)
        newer = json.loads(json.dumps(choice["shared"]))
        newer["source"]["kustomize"]["images"] = ["b"]
        for fine in (spec, choice["shared"], site.paused(spec), newer):
            check(fine)
        bad = json.loads(json.dumps(spec))
        bad["source"]["targetRevision"] = "r3"
        more = json.loads(json.dumps(spec))
        more["source"]["kustomize"]["patches"] = []
        for wrong in ((bad,), (more,), (spec, "2")):
            with self.assertRaises(SystemExit):
                check(*wrong)

    def test_only_clear_deletes_and_only_what_undo_left(self):
        def clear(can_enter="f", half="f", others=("0", "1")):
            count = iter(others)
            self.sql.side_effect = lambda _, text: next(count) if "pg_stat_activity" in text else {"SELECT has": can_enter, "SELECT NOT": half}.get(text[:10], "")
            with patch.object(pg, "talk"), patch.object(pg, "fingerprint", side_effect=lambda _: self.mark):
                self.alpha.clear(None, self.home)
        def dropped():
            return [c.args[1].split()[1] for c in self.sql.call_args_list if "DROP" in c.args[1]]
        with self.assertRaises(SystemExit):
            clear()  # a move is under way
        self.undo()
        self.mine.return_value = "9 9"
        with self.assertRaises(SystemExit):
            clear()  # another database
        self.mine.return_value = "7 8"
        self.mark = "someone added a record"
        with self.assertRaises(SystemExit):
            clear()
        self.mark = "same"
        for wrong in ({"can_enter": "t"}, {"others": ("1", "1")}, {"others": ("0", "2")}):  # not shut, or someone is inside
            with self.assertRaises(SystemExit):
                clear(**wrong)
        self.assertEqual(dropped(), [])
        clear()
        self.assertEqual(dropped(), ["DATABASE", "ROLE"])
        words = [c.args[1] for c in self.sql.call_args_list]
        self.assertLess(max(i for i, w in enumerate(words) if "CONNECTIONS false" in w), words.index(f"DROP DATABASE {self.alpha.DB}"))
        self.sql.reset_mock()
        clear(half="t")  # cut off between the two
        self.assertEqual(dropped(), ["ROLE"])

    def test_only_the_released_version_counts_as_tested(self):
        image = web.OVERRIDE + web.IMAGE
        store = {"alpha.json": {"after": {"commit": "c", "digest": "d"}, "candidate": "x"}}
        web_ = Mock(BASE=self.home, OVERRIDE=web.OVERRIDE, IMAGE=web.IMAGE, read=lambda name: store.get(name, {}))
        site = self.alpha.Site(Mock(web=web_, NS="alpha"), {}, None)
        def check(image, **running):
            with patch.object(site, "app", return_value={"spec": {"source": {"kustomize": {"images": [image]}}}}):
                site.tested(running or None)
        check(image + "c")
        check(image + "c", commit="c", digest="d")
        for bad in (lambda: check(image + "e"), lambda: check(image + "c", commit="c", digest="other"), lambda: store.clear() or check(image + "c")):
            with self.assertRaises(SystemExit):
                bad()
        web_.save.assert_not_called()

    def test_only_the_password_of_this_move_is_removed(self):
        kube = Mock()
        site = self.alpha.Site(MagicMock(), {}, kube)
        with patch.object(site, "rule"), patch.object(site, "pin"), patch.object(site, "choose"), patch.object(site, "app", return_value=MagicMock()):
            site.use_tables({"spec": {"source": {"kustomize": {}}}, "pin": {}}, "m1")
        self.assertEqual(kube.run.call_args.args, ("delete", "secret", "-l", "shared-database/move=m1"))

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

    def test_cut_off_backups_take_space_but_are_no_backup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(web, "BASE", Path(tmp)):
            place = Path(tmp) / "backups" / web.ALPHA
            place.mkdir(mode=0o700, parents=True)
            good = place / "good"
            good.write_text("x")
            good.chmod(0o600)
            with patch.object(web, "run", return_value=f"Backup written to {good}"):
                for n in range(20):
                    (place / f".part.{n}").touch()
                self.assertEqual(web.backup(web.ALPHA), "good")
                with (place / ".part.big").open("wb") as big:
                    big.truncate(2 * 1024**3)  # takes no real space
                with self.assertRaises(web.Hold):
                    web.backup(web.ALPHA)

    def test_the_site_script_checks_exactly_where_the_site_saves(self):
        text = (ROOT / "local/course/control.sh").read_text()
        code = re.search(r"saves_in_shared\(\) \{.*?-c '\n(.*?)'\n\}", text, re.S)[1]
        good = "postgresql+psycopg://drill_alpha_app:" + "a" * 64 + "@postgres.data.svc.cluster.local:5432/drill_alpha"
        for url, fine in ((good, True), (good + "?host=other", False), (good.replace("data.svc", "local-course.svc"), False), (good + "2", False)):
            done = subprocess.run([sys.executable, "-c", code], env={"DRILL_DATABASE_URL": url}, capture_output=True)
            self.assertEqual(done.returncode == 0, fine, url)

    def test_the_site_script_never_replaces_a_backup(self):
        text = (ROOT / "local/course/control.sh").read_text()
        body = text[text.index("backup() {"):text.index("storage() {")]
        for answer, works, left in (("echo data", True, ["data\n"]), ("echo half; false", False, []), ("echo half; kill -9 $$", False, ["", "half\n"])):
            with self.subTest(answer), tempfile.TemporaryDirectory() as tmp:
                older = Path(tmp) / "course.dump.older"
                older.write_text("older")
                script = f"""set -euo pipefail; ns=local-course profile=postgres
                    ln() {{ return 1; }}  # some outside drives cannot do this
                    kubectl() {{ if [[ "$*" == *pg_dump* ]]; then {answer}; else cat >/dev/null; fi; }}
                    {body}
                    backup"""
                done = subprocess.run(["bash", "-c", script], env={**os.environ, "BACKUP": tmp}, capture_output=True, text=True)
                self.assertEqual(done.returncode == 0, works, done.stderr)
                self.assertEqual(older.read_text(), "older")
                found = {p.name: p.read_text() for p in Path(tmp).iterdir() if p != older}
                self.assertEqual(sorted(found.values()), left)
                self.assertTrue(all(name.startswith(".part.") for name, text in found.items() if text == "half\n"), found)

    def test_the_site_script_takes_a_new_name_before_it_copies(self):
        """If the name is taken, `mktemp` stops here, and nothing was written over the older backup."""
        text = (ROOT / "local/course/control.sh").read_text()
        body = text[text.index("backup() {"):text.index("storage() {")]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "course.dump.older").write_text("older")
            script = f"""set -euo pipefail; ns=local-course profile=postgres
                mktemp() {{ return 1; }}
                kubectl() {{ echo data; }}
                {body}
                backup"""
            done = subprocess.run(["bash", "-c", script], env={**os.environ, "BACKUP": tmp}, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertEqual([p.read_text() for p in Path(tmp).iterdir()], ["older"])

    def test_the_site_script_copies_the_database_in_use(self):
        text = (ROOT / "local/course/control.sh").read_text()
        body = text[text.index("backup() {"):text.index("storage() {")]
        self.assertRegex(body, re.compile(r"if \[\[ \$profile == shared \]\]; then\s+where=data\s+database=drill_alpha"))
        self.assertIn('kubectl -n "$where" exec deploy/postgres -- pg_dump -U postgres -d "$database"', body)


if __name__ == "__main__":
    unittest.main()
