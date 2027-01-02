"""Offline checks of Family Hub's move to the shared database. No Docker, cluster, cloud account or saved record.

`make database-family-rehearse` tries the same code for real, with made-up records, in a cluster that is removed afterwards.
"""
from datetime import datetime, timezone
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "local/database"
sys.path.insert(0, str(HERE))
import control
import household
import pg

RELEASE = "a" * 40
SHAPE = {"schema": "CREATE", "tables": {
    "shopping": {"items": {"id": "INTEGER", "list_name": "TEXT", "product": "TEXT", "name": "TEXT", "quantity": "INTEGER", "completed": "INTEGER"},
                 "offers": {"rowid": "INTEGER", "name": "TEXT"}, "shopping_checks": {"item_id": "INTEGER", "checked_at": "INTEGER"},
                 "selected_deals": {"item_id": "INTEGER", "details": "TEXT"}},
    "identity": {"clients": {"id": "TEXT"}, "grants": {"access": "TEXT"}, "browser_sessions": {"fingerprint": "TEXT"}}}}


def made_up(extra=()):
    return {"shopping": {"items": [[1, "shopping", "milk", "Milk", 1, 0], [2, "shopping", "tea", "Tea", 1, 1], [3, "shopping", "jam", "Jam", 1, 1], *extra],
                         "offers": [[5, "Milk"]], "shopping_checks": [[3, 9]], "selected_deals": [], "sequence": 12},
            "identity": {"clients": [["app"]], "grants": [["key"]], "browser_sessions": [["browser"]]}}


class Ops:
    """Family Hub's own commands, without launchd."""
    WEB, TUNNEL, PRICES, SHARED_BRIDGE, SHARED_PORT = "web", "web.tunnel", "web.prices", "web.shared", 56433

    def __init__(self, folder):
        self.ROOT, self.AGENTS = folder / "root", folder / "agents"
        for path in (self.ROOT, self.AGENTS, self.ROOT / "releases" / RELEASE):
            path.mkdir(mode=0o700, parents=True)
        self.on, self.log, self.answers = {}, [], True
        pg.write_private(self.ROOT / "tables.json", b'{"account": "made-up"}')
        pg.write_private(self.ROOT / "postgres.json", b'{"port": 56432}')
        pg.write_private(self.ROOT / "active-store.json", b'{"store": "tables.json"}')
        for name in (self.WEB, self.TUNNEL, self.PRICES):
            self.start({"Label": name, "EnvironmentVariables": {}})
        self.log.clear()

    def settings(self):
        return "hub.made-up.invalid", "tunnel"

    def registered(self, name):
        return name in self.on

    def private(self, path):
        return path

    def save(self, path, content):
        path.write_bytes(content)

    def start(self, plist):
        self.log.append("start " + plist["Label"])
        self.on[plist["Label"]] = plist
        (self.AGENTS / (plist["Label"] + ".plist")).write_bytes(plistlib.dumps(plist))

    def stop(self, name):
        if self.on.pop(name, None):
            self.log.append("stop " + name)

    def active_store(self):
        return self.ROOT / json.loads((self.ROOT / "active-store.json").read_bytes())["store"]

    def installed(self):
        return self.ROOT / "releases" / RELEASE

    def check_database(self, release, path):
        pass

    def preflight(self, host):
        if not self.answers:
            raise SystemExit("no answer")

    def install_shared_bridge(self):
        self.start({"Label": self.SHARED_BRIDGE})


class Fake:
    """Both stores in memory. Everything else is the real code."""

    def __init__(self, test):
        temp = tempfile.TemporaryDirectory()
        test.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.home, self.backups = self.folder / "home", self.folder / "backups"
        self.ops = Ops(self.folder)
        self.azure, self.writes, self.broken, self.there, self.open_ = made_up(), 0, None, None, False
        self.too_big = lambda half, data: False
        self.cut = None
        self.service = household.Service(self.ops)
        self.service.ask = self.ask
        for where, name, what in ((control, "named", lambda *a: 3 if self.there else 0), (control, "check_apart", lambda *a: None),
                                  (control, "add", self.add), (control, "let_in", lambda *a: setattr(self, "open_", True)),
                                  (control, "shut_out", lambda *a: setattr(self, "open_", False)), (control, "backup_one", self.backup),
                                  (household, "mine", lambda kube: "1 2 3"), (household, "copy", self.copy), (household, "contents", self.contents),
                                  (household, "sweep", self.sweep), (household, "gone", lambda kube: not self.there),
                                  (pg, "talk", MagicMock()), (pg, "fingerprint", lambda t: household.digest(self.there))):
            fake = patch.object(where, name, what)
            fake.start()
            test.addCleanup(fake.stop)

    def add(self, *_):
        self.there = {}
        return {household.SHOP: "one", household.SIGN_IN: "two"}

    def copy(self, kube, shape, data, still, step=None):
        if self.cut == "copy":
            raise pg.Refused("")
        assert still()
        self.there = json.loads(json.dumps(data))

    def sweep(self, kube):
        if not self.there:
            self.there = None
        return not self.there

    def contents(self, kube, shape):
        if self.there is None:
            raise pg.Refused("")
        return json.loads(json.dumps(self.there)), household.digest(self.there)

    def backup(self, kube, db, folder, now, mark):
        return pg.write_private(pg.private_folder(Path(folder) / db) / now.strftime("%Y-%m-%dT%H%M%SZ.dump"), b"copy")

    def ask(self, what, *args, config=None):
        def load(path):
            return json.loads(Path(path).read_bytes())
        if what == "shape":
            return SHAPE
        if what == "save":
            return bool(pg.write_private(args[0], json.dumps(self.azure).encode()))
        if what == "same":
            return self.azure == load(args[0])
        if what == "seen":
            return True
        if what == "fits":
            return {half: not self.too_big(half, data) for half, data in load(args[0]).items()}
        new, known = load(args[0]), load(args[1])
        assert all(self.azure[half] in (new[half], known[half]) for half in new)
        for half in ("identity", "shopping"):
            if self.cut == half:
                raise pg.Stop("cut")
            self.writes += self.azure[half] != new[half]
            self.azure[half] = new[half]
        return True

    def move(self):
        return household.move(self.service, None, self.home, self.backups)

    def open(self):
        household.reopen(self.service, None, self.home, self.backups)

    def undo(self, agreed=None):
        return household.undo(self.service, None, self.home, self.backups, agreed)

    def code(self, test, agreed=None):
        with test.assertRaises(SystemExit) as no:
            self.undo(agreed)
        said = str(no.exception)
        return said, said.rsplit("AGREED=", 1)[-1]


class Move(unittest.TestCase):
    def setUp(self):
        self.it = Fake(self)
        self.before = made_up()

    def running(self):
        return sorted(self.it.ops.on)

    def test_a_move_stays_closed_and_never_writes_to_azure(self):
        self.it.move()
        self.assertEqual(self.it.ops.log, ["stop web.prices", "stop web.tunnel", "stop web", "start web.shared", "start web"])
        self.assertEqual(self.running(), ["web", "web.shared"])
        self.assertEqual(self.it.ops.on["web"]["EnvironmentVariables"]["FAMILY_HUB_DATABASE"], str(self.it.ops.ROOT / "postgres.json"))
        self.assertEqual(json.loads((self.it.ops.ROOT / "postgres-course.json").read_bytes()), {"port": 56432})
        self.assertFalse((self.it.ops.AGENTS / "web.tunnel.plist").exists(), "A restart of the Mac would open the list.")
        self.assertTrue((self.it.home / "closed").exists())
        self.assertEqual((self.it.writes, self.it.azure), (0, self.before))
        with self.assertRaisesRegex(SystemExit, "started before"):
            self.it.move()

    def test_open_starts_the_tunnel_and_then_the_price_check(self):
        self.it.move()
        self.it.ops.log.clear()
        self.it.open()
        self.assertEqual(self.it.ops.log, ["start web.tunnel", "start web.prices"])
        self.assertFalse((self.it.home / "closed").exists())
        self.it.open()  # safe to repeat
        self.assertEqual(self.it.writes, 0)

    def test_a_price_check_that_was_off_stays_off(self):
        self.it.ops.stop("web.prices")
        (self.it.ops.AGENTS / "web.prices.plist").unlink()
        self.it.move()
        self.it.open()
        self.assertNotIn("web.prices", self.running())

    def test_open_refuses_what_was_not_tested(self):
        self.it.move()
        self.it.there["shopping"]["items"].append([4, "shopping", "x", "X", 1, 0])
        with self.assertRaisesRegex(SystemExit, "changed since they were tested"):
            self.it.open()
        self.it.there = made_up()
        self.it.azure["shopping"]["sequence"] = 13
        with self.assertRaisesRegex(SystemExit, "Azure changed"):
            self.it.open()
        self.it.azure = made_up()
        later = datetime(2099, 1, 1, tzinfo=timezone.utc)
        with patch.object(household, "now", lambda: later), self.assertRaisesRegex(SystemExit, "26 hours"):
            self.it.open()
        self.assertNotIn("web.tunnel", self.running())

    def test_undo_before_open_leaves_azure_alone(self):
        self.it.move()
        self.assertEqual(self.it.undo(), "before")
        self.assertEqual(self.running(), ["web", "web.prices", "web.tunnel"])
        self.assertEqual((self.it.writes, self.it.ops.active_store().name), (0, "tables.json"))
        self.assertEqual(json.loads((self.it.ops.ROOT / "postgres.json").read_bytes()), {"port": 56432})
        self.assertFalse(self.it.open_)

    def test_a_phone_signed_out_before_open_stays_out(self):
        self.it.move()
        self.it.there["identity"]["browser_sessions"] = []  # Family Hub's own sign-out of a lost phone
        with self.assertRaisesRegex(SystemExit, "changed since they were tested"):
            self.it.open()
        self.assertEqual(self.it.undo(), "all")
        self.assertEqual(self.it.azure["identity"]["browser_sessions"], [])
        self.assertIn("web.tunnel", self.running())

    def test_a_server_lost_before_open_asks_too(self):
        self.it.move()
        self.it.there = None
        said, code = self.it.code(self)
        self.assertIn("is lost", said)
        self.assertEqual(self.it.undo(code), "lost")

    def test_a_sign_out_before_open_survives_an_undo_that_is_cut_off(self):
        for half in ("identity", "shopping"):
            with self.subTest(half):
                self.it = Fake(self)
                self.it.move()
                self.it.there["identity"]["browser_sessions"], self.it.there["shopping"]["sequence"] = [], 13
                self.it.cut = half
                with self.assertRaises(SystemExit):
                    self.it.undo()
                self.it.cut = None
                self.assertEqual(self.it.undo(), "all")
                self.assertEqual(self.it.azure["identity"]["browser_sessions"], [])

    def test_a_phone_signed_out_in_azure_between_two_undos_stays_out(self):
        for cut in ("use_azure", "website"):
            with self.subTest(cut):
                self.it = Fake(self)
                self.it.move()
                self.it.open()
                self.it.there["identity"]["grants"].append(["new phone"])
                real = getattr(self.it.service, cut)

                def stop(*args):
                    if cut == "use_azure":
                        real(*args)
                    raise pg.Stop("cut")
                with patch.object(self.it.service, cut, stop), self.assertRaises(SystemExit):
                    self.it.undo()
                self.assertEqual(self.it.azure["identity"]["grants"], [["key"], ["new phone"]])
                self.it.azure["identity"]["grants"].pop()  # Family Hub's own sign-out of a lost phone, now in Azure
                writes = self.it.writes
                self.assertEqual(self.it.undo(), "all")
                self.assertEqual((self.it.azure["identity"]["grants"], self.it.writes), ([["key"]], writes))
                self.assertIn("web.tunnel", self.running())

    def test_a_server_that_answers_again_after_the_shut_failed_is_not_read(self):
        self.it.move()
        self.it.open()
        self.it.there["identity"]["grants"].append(["new phone"])
        real, asked = household.own, []

        def own(*args):
            asked.append(1)
            if len(asked) == 2:  # the question right before the database is shut
                raise pg.Refused("")
            return real(*args)
        with patch.object(household, "own", own):
            said, _ = self.it.code(self)
        self.assertIn("is lost", said)
        self.assertEqual((self.it.writes, list((self.it.home / "now").glob("newest-*"))), (0, []))
        self.assertEqual(self.it.undo(), "all")  # it answers now, so it is shut first and nothing is missing
        self.assertFalse(self.it.open_)
        self.assertIn(["new phone"], self.it.azure["identity"]["grants"])

    def test_a_restore_cut_off_at_its_end_keeps_the_first_backup(self):
        for name in ("restored", "restoring", "unfinished", "restore-from"):
            with self.subTest(name):
                self.it = Fake(self)
                self.it.move()
                self.it.open()
                good, = (self.it.backups / household.DB).glob("*.dump")
                now_, first = self.it.home / "now", control.taken(good).isoformat()
                self.it.there = None
                kube, back = SimpleNamespace(run=lambda *a, **k: setattr(self.it, "there", made_up())), {"at": first}
                later = iter(datetime(2099, 1, 1, 0, 0, second, tzinfo=timezone.utc) for second in range(60))
                real = Path.unlink

                def unlink(path, *args, **more):
                    if path.name == name and back.pop("cut", None):
                        raise OSError
                    return real(path, *args, **more)

                def restore():
                    return household.restore(self.it.service, kube, self.it.home, self.it.backups)["made"]
                with patch.object(household, "now", lambda: next(later)), patch.object(household, "read", lambda t, shape: household.everyone_out(made_up(), 7)), \
                        patch.object(household, "check_rights", lambda t: None), patch.object(household.time, "time", lambda: 7e-6), \
                        patch.object(pg, "sql", lambda kube, text, *a: setattr(self.it, "there", None) if text.startswith("DROP DATABASE") else ""), \
                        patch.object(Path, "unlink", unlink):
                    if name == "restored":
                        with patch.object(household, "prove", side_effect=OSError), self.assertRaises(OSError):
                            restore()
                    else:
                        back["cut"] = True
                        with self.assertRaises(OSError):
                            restore()
                    self.assertTrue((now_ / "restore-from").exists())
                    if (now_ / "restoring").exists():
                        self.assertEqual(restore(), first)
                    self.it.open()
                self.assertFalse((now_ / "restore-from").exists() or control.unfinished(self.it.backups, household.DB).exists())

    def test_open_refuses_once_an_undo_has_started(self):
        for opened in (False, True):
            with self.subTest(opened):
                self.it = Fake(self)
                self.it.move()
                if opened:
                    self.it.open()
                with patch.object(self.it.service, "use_azure", side_effect=pg.Stop("the bridge did not stop")), self.assertRaises(SystemExit):
                    self.it.undo()
                writes = self.it.writes
                with self.assertRaisesRegex(SystemExit, "Finish that with undo"):
                    self.it.open()
                self.assertNotIn("web.tunnel", self.running())
                self.assertEqual(self.it.undo(), "all" if opened else "before")
                self.assertEqual((self.it.ops.active_store().name, self.it.writes), ("tables.json", writes))

    def test_undo_before_open_shuts_the_database_before_it_compares(self):
        self.it.move()
        real, seen = household.contents, []

        def look(*args):
            seen.append((self.it.open_, "web" in self.running()))
            return real(*args)
        with patch.object(household, "contents", look):
            self.assertEqual(self.it.undo(), "before")
        self.assertEqual(seen[0], (False, False))

    def test_a_repeat_tells_what_the_first_try_did(self):
        self.it.move()
        self.it.open()
        with patch.object(household, "doors_open", side_effect=pg.Stop("cut")), self.assertRaises(SystemExit):
            self.it.undo()
        self.assertEqual(self.it.undo(), "all")

    def test_every_try_to_restore_uses_the_same_backup(self):
        self.it.move()
        self.it.open()
        good, = (self.it.backups / household.DB).glob("*.dump")
        self.it.there, sent = None, []
        kube = SimpleNamespace(run=MagicMock(side_effect=lambda *a, data=None, **k: sent.append(data) or (_ for _ in ()).throw(OSError())))
        with patch.object(pg, "sql", lambda *a: "0"), self.assertRaises(OSError):
            household.restore(self.it.service, kube, self.it.home, self.it.backups)
        self.assertTrue(control.unfinished(self.it.backups, household.DB).exists())
        pg.write_private(good.with_name("2098-01-01T000000Z.dump"), b"half restored")
        with patch.object(household, "gone", lambda kube: True), patch.object(pg, "sql", lambda *a: "0"), self.assertRaises(OSError):
            household.restore(self.it.service, kube, self.it.home, self.it.backups)
        self.assertEqual(sent, [b"copy", b"copy"])
        with self.assertRaisesRegex(SystemExit, "did not finish"):
            self.it.open()

    def test_open_is_only_said_when_the_public_address_answers(self):
        self.it.ops.reachable = lambda host: False
        with self.assertRaisesRegex(SystemExit, "does not answer yet"):
            household.told_open(self.it.service, "Azure")
        self.it.ops.reachable = lambda host: True
        household.told_open(self.it.service, "Azure")

    def test_a_cut_off_move_can_be_undone_and_started_again(self):
        self.it.cut = "copy"
        with self.assertRaises(pg.Refused):
            self.it.move()
        self.assertEqual(self.running(), [])
        with self.assertRaisesRegex(SystemExit, "did not finish"):
            self.it.open()
        self.it.undo()
        self.assertIsNone(self.it.there, "An empty database would stop the next move.")
        self.it.cut = None
        self.it.move()
        self.it.open()

    def test_undo_after_open_takes_everything_back(self):
        self.it.move()
        self.it.open()
        self.it.there["shopping"]["items"].append([13, "shopping", "bread", "Bread", 1, 0])
        self.it.there["shopping"]["sequence"] = 13
        self.it.there["identity"]["grants"] = []  # a phone signed out
        self.assertEqual(self.it.undo(), "all")
        self.assertEqual(self.it.azure, self.it.there)
        kept, = (next(self.it.home.glob("undone-*"))).glob("azure-was-*.json")
        self.assertEqual(json.loads(kept.read_bytes()), self.before)

    def test_undo_repeated_after_each_cut_off(self):
        for half in ("identity", "shopping"):
            with self.subTest(half):
                self.it = Fake(self)
                self.it.move()
                self.it.open()
                self.it.there["identity"]["grants"] = []
                self.it.there["shopping"]["sequence"] = 40
                self.it.cut = half
                with self.assertRaises(SystemExit):
                    self.it.undo()
                self.assertNotIn("web.tunnel", self.running())
                with self.assertRaisesRegex(SystemExit, "Finish that with undo"):
                    self.it.open()
                self.it.cut = None
                self.assertEqual(self.it.undo(), "all")
                self.assertEqual(self.it.azure, self.it.there)

    def test_once_people_are_back_on_azure_it_is_never_written_again(self):
        self.it.move()
        self.it.open()
        self.it.there["identity"]["grants"] = []
        with patch.object(household, "doors_open", side_effect=pg.Stop("cut")), self.assertRaises(SystemExit):
            self.it.undo()
        self.it.azure["shopping"]["sequence"], writes = 99, self.it.writes  # somebody saved there
        self.it.undo()
        self.assertEqual((self.it.writes, self.it.azure["shopping"]["sequence"]), (writes, 99))

    def test_a_server_lost_after_the_last_read_loses_nothing(self):
        self.it.move()
        self.it.open()
        self.it.there["shopping"]["sequence"] = 40
        self.it.cut = "shopping"
        with self.assertRaises(SystemExit):
            self.it.undo()
        self.it.cut, self.it.there = None, None
        self.assertEqual(self.it.undo(), "all")
        self.assertEqual(self.it.azure["shopping"]["sequence"], 40)

    def test_a_half_finished_restore_never_signs_a_phone_in_again(self):
        self.it.move()
        self.it.open()
        (self.it.home / "now/restoring").touch()  # its records are the backup's, with every old sign-in still there
        said, code = self.it.code(self, "look")
        self.assertIn("is lost", said)
        with self.assertRaises(SystemExit):
            self.it.open()
        self.assertEqual(self.it.undo(code), "lost")
        self.assertEqual(self.it.azure["identity"]["grants"], [])

    def test_a_repeat_with_the_server_lost_still_asks_about_azure(self):
        self.it.move()
        self.it.open()
        self.it.there["shopping"]["sequence"] = 40
        self.it.cut = "shopping"
        with self.assertRaises(SystemExit):
            self.it.undo()
        self.it.cut, self.it.there = None, None
        self.it.azure["shopping"]["sequence"] = 77  # somebody saved there between the tries
        said, code = self.it.code(self)
        self.assertIn("Azure after the move", said)
        self.assertEqual(self.it.undo(code), "signed out")
        self.assertEqual(self.it.azure["identity"]["grants"], [])

    def test_a_repeat_says_when_the_older_copy_was_used(self):
        self.it.move()
        self.it.open()
        self.it.there = None
        code = self.it.code(self, "look")[1]
        self.it.cut = "shopping"
        with self.assertRaises(SystemExit):
            self.it.undo(code)
        self.it.cut = None
        self.assertEqual(self.it.undo(), "lost")

    def test_undo_works_without_a_cluster_and_nothing_else_does(self):
        with patch.dict(os.environ), patch.object(sys, "platform", "darwin"), patch.object(pg, "this_mac", side_effect=pg.Stop("gone")):
            for name in ("GITHUB_ACTIONS", "CI", "DOCKER_HOST", "DOCKER_CONTEXT"):
                os.environ.pop(name, None)
            with household.reach("undo") as kube, self.assertRaises((OSError, subprocess.SubprocessError)):
                kube.run("get", "pods")
            for action in ("move", "open", "restore", "clear"):
                with self.assertRaisesRegex(SystemExit, "Start it first"), household.reach(action):
                    pass

    def test_a_lost_server_needs_a_person_and_signs_everyone_out(self):
        self.it.move()
        self.it.open()
        self.it.there = None
        said, _ = self.it.code(self)
        self.assertIn("still open", said)
        self.assertIn("web.tunnel", self.running())
        said, code = self.it.code(self, "look")
        self.assertNotIn("web.tunnel", self.running())
        self.assertEqual(self.it.writes, 0)
        self.assertEqual(self.it.code(self, "look")[1], code, "The same state gives the same code.")
        self.assertEqual(self.it.undo(code), "lost")
        self.assertEqual(self.it.azure["identity"], {"clients": [["app"]], "grants": [], "browser_sessions": []})
        self.assertGreater(self.it.azure["shopping"]["sequence"], 10**15)
        self.assertEqual(self.it.azure["shopping"]["items"], self.before["shopping"]["items"])

    def test_a_save_in_azure_after_the_move_signs_everyone_out(self):
        self.it.move()
        self.it.open()
        self.it.azure["identity"]["grants"] = []
        _, code = self.it.code(self, "look")
        self.assertEqual(self.it.undo(code), "signed out")
        self.assertEqual(self.it.azure["identity"]["grants"], [])

    def test_too_big_for_azure_is_never_a_dead_end(self):
        self.it.move()
        self.it.open()
        self.it.too_big = lambda half, data: bool(data["offers"] or len(data["items"]) > 2) if half == "shopping" else bool(data["clients"])
        said, code = self.it.code(self, "look")
        self.assertIn("flyer prices", said)
        self.it.undo(code)
        self.assertEqual([row[0] for row in self.it.azure["shopping"]["items"]], [1, 3], "Only the old purchase is left out.")
        self.assertEqual(self.it.azure["identity"], {"clients": [], "grants": [], "browser_sessions": []})

    def test_nobody_else_can_run_at_the_same_time(self):
        for name in ("operator.lock", "mac-flyer.lock"):
            with self.subTest(name), (self.it.ops.ROOT / name).open("a") as other:
                fcntl.flock(other, fcntl.LOCK_EX)
                with self.assertRaisesRegex(SystemExit, "is running"):
                    self.it.move()
                self.assertEqual(self.running(), ["web", "web.prices", "web.tunnel"])

    def test_another_azure_store_or_release_is_refused(self):
        self.it.move()
        (self.it.ops.ROOT / "tables.json").write_bytes(b'{"account": "another"}')
        for action in (self.it.open, self.it.undo):
            with self.assertRaisesRegex(SystemExit, "not the Azure store"):
                action()

    def test_a_website_that_does_not_answer_keeps_the_list_closed(self):
        self.it.move()
        self.it.ops.stop("web")
        self.it.ops.answers = False
        with self.assertRaises(SystemExit):
            self.it.open()
        self.assertNotIn("web.tunnel", self.running())


class Rules(unittest.TestCase):
    def test_every_change_needs_the_owner(self):
        for action in ("move", "open", "undo", "restore", "clear"):
            with patch.object(sys, "argv", ["household.py", action]), patch.object(pg, "this_mac") as mac, self.assertRaisesRegex(SystemExit, "Ask the owner"):
                household.main()
            mac.assert_not_called()

    def test_each_login_has_only_its_own_tables(self):
        self.assertEqual({who for name, (who, _) in household.RIGHTS.items() if name in SHAPE["tables"]["shopping"]}, {"family_shop"})
        self.assertEqual({who for name, (who, _) in household.RIGHTS.items() if name in SHAPE["tables"]["identity"]}, {"family_identity"})
        text = (ROOT / "local/family-hub/postgres.py").read_text()
        self.assertIn("GRANT SELECT, INSERT, UPDATE ON items", text, "The old rights changed. Look at RIGHTS too.")
        unknown = {**SHAPE, "tables": {**SHAPE["tables"], "extra": {"recipes": {"id": "INTEGER"}}}}
        with self.assertRaisesRegex(SystemExit, "does not know"):
            household.setup(unknown)

    def test_numbers_never_go_back(self):
        found = household.everyone_out(made_up(), 5)
        self.assertEqual(found["shopping"]["sequence"], 12)
        self.assertEqual(household.everyone_out(made_up(), 50)["shopping"]["sequence"], 50)


class Backups(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "backups"
        pg.private_folder(self.folder)
        self.kube = SimpleNamespace(run=lambda *a, **k: b"head\n/data 1 1 99999999 1% /data\n")

    def test_a_half_restored_database_is_not_copied_and_the_others_are(self):
        pg.private_folder(self.folder / "family_hub")
        control.unfinished(self.folder, "family_hub").touch()
        made = MagicMock(side_effect=lambda kube, db, folder, now: pg.private_folder(folder / db) / "x")
        with patch.object(control, "databases", lambda k: ["drill_alpha", "family_hub"]), patch.object(control, "backup_one", made), \
                patch.object(control, "needed", lambda f: set()):
            good, failed = control.backup(self.kube, self.folder)
        self.assertEqual((len(good), failed, [call.args[1] for call in made.call_args_list]), (1, ["family_hub"], ["drill_alpha"]))

    def test_a_trial_that_was_cut_off_does_not_stop_the_next_copy(self):
        said = []

        def sql(kube, text, *_):
            said.append(text)
            return "drill_alpha_trial_0123abcd" if "datname ~" in text else ""
        t = MagicMock()
        t.__enter__.return_value.run.return_value = ""
        with patch.object(control, "sql", sql), patch.object(control, "talk", lambda *a: t), patch.object(pg, "fingerprint", lambda t: "same"):
            control.backup_one(SimpleNamespace(run=lambda *a, **k: b"copy"), "drill_alpha", self.folder, datetime(2027, 1, 2, tzinfo=timezone.utc))
        drops = [line for line in said if line.startswith("DROP")]
        self.assertEqual(drops[0], "DROP DATABASE drill_alpha_trial_0123abcd WITH (FORCE)")
        self.assertTrue(all("_trial_" in line for line in drops))


class FamilyCommands(unittest.TestCase):
    """Family Hub's own commands, once the shared database is a choice."""

    def setUp(self):
        self.ops = household.family()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        old = SimpleNamespace(BRIDGE="web.postgres", CONFIG=self.root / "postgres.json")  # this test already has another `control`
        for name, value in (("ROOT", self.root), ("CLOSED", self.root / "closed"), ("postgres", lambda: old)):
            fake = patch.object(self.ops, name, value)
            fake.start()
            self.addCleanup(fake.stop)

    def choose(self, store, port):
        for name, value in (("active-store.json", {"store": store}), ("postgres.json", {"port": port})):
            (self.root / name).unlink(missing_ok=True)
            pg.write_private(self.root / name, json.dumps(value).encode())

    def test_the_old_copy_can_never_be_chosen(self):
        self.choose("postgres.json", 56432)
        with self.assertRaisesRegex(SystemExit, "out of date"):
            self.ops.active_store()
        self.choose("postgres.json", 56433)
        self.assertEqual(self.ops.active_store().name, "postgres.json")
        self.assertEqual(self.ops.bridge_name(), self.ops.SHARED_BRIDGE)
        self.choose("tables.json", 56432)
        self.assertNotEqual(self.ops.bridge_name(), self.ops.SHARED_BRIDGE)

    def test_a_move_under_way_stops_the_other_commands(self):
        (self.root / "closed").touch()
        for action in ("install", "backup", "prices", "tables-switch"):
            with self.subTest(action), patch.object(sys, "argv", ["control.py", action]), patch.object(self.ops, "act", MagicMock()) as act:
                with self.assertRaisesRegex(SystemExit, "keeps the list closed"):
                    self.ops.main()
                act.assert_not_called()

    def test_a_file_cut_off_while_it_was_written_never_stops_the_next_try(self):
        path = self.root / "agent.plist"
        path.with_suffix(".tmp").write_bytes(b"half")
        self.ops.save(path, b"old")
        with patch.object(self.ops.os, "fsync", side_effect=OSError), self.assertRaises(OSError):
            self.ops.save(path, b"new")
        self.assertEqual(path.read_bytes(), b"old")
        self.ops.save(path, b"new")
        self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777), (b"new", 0o600))

    def test_the_bridge_knows_two_places_only(self):
        code = ROOT / "local/family-hub/bridge.py"
        for words in (["data", "56432"], ["kube-system", "56433"], ["data"]):
            done = subprocess.run([sys.executable, "-IB", code, *words], env={"HOME": str(self.root), "PATH": "/usr/bin:/bin"}, capture_output=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn(b"KeyError", done.stderr)


class InStep(unittest.TestCase):
    def test_only_a_kept_door_list_may_be_extra(self):
        old = {"kind": "ConfigMap", "name": "door-list-old", "status": "OutOfSync", "requiresPruning": True}
        good = {"sync": {"status": "OutOfSync", "revision": "new"}, "health": {"status": "Healthy"}, "resources": [old, {"kind": "Service", "name": "postgres", "status": "Synced"}]}
        self.assertTrue(control.in_step(good, "new"))
        self.assertTrue(control.in_step({**good, "sync": {"status": "Synced", "revision": "new"}, "resources": []}, "new"))
        for bad in ({**good, "sync": {"status": "OutOfSync", "revision": "old"}}, {**good, "sync": {"status": "Unknown", "revision": "new"}}, {**good, "health": {"status": "Degraded"}}, {**good, "resources": []},
                    {**good, "resources": [old, {"kind": "Deployment", "name": "postgres", "status": "OutOfSync"}]}, {}):
            self.assertFalse(control.in_step(bad, "new"))


class Upgrade(unittest.TestCase):
    """The installed server gets the new door list, or the old one comes back."""

    def setUp(self):
        self.pins = []
        self.kube = SimpleNamespace()
        for name, what in (("wait_ready", lambda *a: None), ("keep_disk", lambda *a: None), ("doors", lambda *a: ["old"]), ("check_apart", lambda *a: None), ("keep_lists", lambda *a: None),
                           ("databases", lambda *a: ["drill_alpha"]), ("aim", lambda kube, repo, pin: self.pins.append(pin) or "old-pin")):
            fake = patch.object(control, name, what)
            fake.start()
            self.addCleanup(fake.stop)
        fake = patch.object(pg, "oid", lambda *a: "7")
        fake.start()
        self.addCleanup(fake.stop)

    def test_no_good_backup_no_change(self):
        with patch.object(control, "backup", lambda *a: ([], ["drill_alpha"])), self.assertRaisesRegex(SystemExit, "backups must work"):
            control.upgrade(self.kube, "repo", "new", "folder")
        self.assertEqual(self.pins, [])

    def test_a_server_that_does_not_start_is_put_back(self):
        waits = iter([pg.Stop("did not start"), 3.0])

        def settled(*_):
            found = next(waits)
            if isinstance(found, BaseException):
                raise found
            return found
        with patch.object(control, "backup", lambda *a: (["x"], [])), patch.object(control, "settled", settled), self.assertRaisesRegex(SystemExit, "did not start"):
            control.upgrade(self.kube, "repo", "new", "folder")
        self.assertEqual(self.pins, ["new", "old-pin"])

    def test_the_time_away_is_told(self):
        with patch.object(control, "backup", lambda *a: (["x"], [])), patch.object(control, "settled", lambda *a: 9.0):
            self.assertEqual(control.upgrade(self.kube, "repo", "new", "folder"), 9.0)


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
