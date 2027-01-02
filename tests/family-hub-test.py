"""Offline checks for host routing, credential boundaries and the launch agent."""

import importlib.util
import json
import os
import re
import plistlib
from contextlib import ExitStack
from unittest.mock import MagicMock
import tempfile
import sqlite3
from contextlib import closing
import unittest
from pathlib import Path
from unittest.mock import patch

source = Path(__file__).resolve().parents[1] / "local/family-hub/control.py"
spec = importlib.util.spec_from_file_location("family_control", source)
ctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ctl)
HOST = "family.example.org"


class HomeTunnelTests(unittest.TestCase):
    def test_switch_and_before_open_rollback(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as folder, ExitStack() as scope:
                root = Path(folder)
                agents = root / "agents"
                agents.mkdir()
                old = root / "releases" / ("a" * 40)
                new = old.with_name("b" * 40)
                old.mkdir(mode=0o700, parents=True)
                (new / "family_hub").mkdir(parents=True)
                (new / "family_hub/table_admin.py").touch()
                for key, value in dict(ROOT=root, AGENTS=agents, CONFIG=root / "connector.yml").items():
                    scope.enter_context(patch.object(ctl, key, value))
                pg = MagicMock(BRIDGE="bridge", CONFIG=root / "postgres.json")
                pg.CONFIG.touch(mode=0o600)
                (root / "tables.json").touch(mode=0o600)
                ctl.CONFIG.write_text(json.dumps(ctl.config(HOST, "fixture")))
                ctl.CONFIG.chmod(0o600)
                registered = {ctl.WEB, ctl.TUNNEL, pg.BRIDGE, ctl.PRICES}
                for label in registered:
                    job = ctl.web_job(old) if label == ctl.WEB else ctl.job(label, ["sample"])
                    file = agents / (label + ".plist")
                    file.write_bytes(plistlib.dumps(job))
                    file.chmod(0o600)
                events = []
                def stop(label):
                    registered.discard(label)
                def start(job):
                    registered.add(job["Label"])
                    events.append((job["Label"], ctl.active_store().name))
                def operation(release, action, *args):
                    self.assertEqual(release, new)
                    if action == "prepare":
                        self.assertEqual(registered, {pg.BRIDGE})
                    if action == "compare":
                        self.assertEqual(registered, {ctl.WEB})
                        if fail:
                            raise ValueError("mismatch")
                for key, function in dict(
                    postgres=lambda: pg, stage=lambda: new, check_database=MagicMock(),
                    registered=registered.__contains__, run=lambda *a: "idle", start=start,
                    stop=stop, table_operation=operation, prices=MagicMock(), preflight=MagicMock(),
                ).items():
                    scope.enter_context(patch.object(ctl, key, function))
                if fail:
                    with self.assertRaisesRegex(ValueError, "mismatch"):
                        ctl.switch_tables(HOST, "fixture")
                    self.assertEqual(registered, {ctl.WEB, ctl.TUNNEL, ctl.PRICES, pg.BRIDGE})
                    self.assertIn((ctl.TUNNEL, "postgres.json"), events)
                    self.assertNotIn((ctl.TUNNEL, "tables.json"), events)
                else:
                    ctl.switch_tables(HOST, "fixture")
                    self.assertEqual(ctl.active_store().name, "tables.json")
                    self.assertNotIn(pg.BRIDGE, registered)
                    self.assertEqual(events, [(ctl.WEB, "tables.json"), (ctl.TUNNEL, "tables.json")])
                    ctl.prices.assert_called_once_with(True)
                    (root / "active-store.json").unlink()
                    with self.assertRaises(SystemExit):
                        ctl.active_store()
                self.assertTrue(pg.CONFIG.exists())
                pg.backup.assert_called_once()

    def test_price_job_has_no_service_or_secrets(self):
        job = ctl.price_job(Path("/tmp/example"))
        self.assertTrue(job["RunAtLoad"])
        self.assertEqual(job["StartCalendarInterval"], {"Minute": 0})
        self.assertNotIn("KeepAlive", job)
        self.assertNotIn("EnvironmentVariables", job)
        self.assertEqual(job["Umask"], 0o077)
        self.assertEqual(job["ProgramArguments"][-1], "family_hub.mac_import")

    def test_single_host_private_socket(self):
        config = ctl.config(HOST, "example")
        accepted, fallback = config["ingress"]
        self.assertEqual(fallback, {"service": "http_status:404"})
        self.assertEqual(accepted["hostname"], HOST)
        self.assertEqual(accepted["service"], "unix:" + str(ctl.SOCKET))
        self.assertEqual(config["metrics"], "127.0.0.1:0")
        for p in (
            "/",
            "/sign-in",
            "/sign-out",
            "/shopping",
            "/shopping.js",
            "/shopping.css",
            "/mcp",
            "/oauth/consent",
            "/oauth/google/callback",
            "/register",
            "/token",
            "/authorize",
            "/revoke",
            "/.well-known/oauth-authorization-server",
            "/.well-known/oauth-protected-resource/mcp",
        ):
            self.assertTrue(re.fullmatch(accepted["path"], p))
        for p in (
            "/shopping/other",
            "/shoppingXjs",
            "/shopping.css/data",
            "/api/overview",
            "/mcp/other",
            "/data/household.sqlite3",
            "/oauth/google/callback/..",
            "/data",
            "/debug",
            "/metrics",
        ):
            self.assertIsNone(re.fullmatch(accepted["path"], p))

    def test_bridge_only_uses_private_mac_socket(self):
        pg = ctl.postgres()
        with patch.object(pg.shutil, "which", return_value="/example/tool"):
            bridge = pg.bridge()
        self.assertEqual(bridge["Umask"], 0o077)
        self.assertEqual(bridge["ProgramArguments"][-1], str(ctl.ROOT / "bridge.py"))
        self.assertEqual(set(bridge["EnvironmentVariables"]), {"PATH"})
        self.assertNotIn("password", json.dumps(bridge).lower())

    def test_grant_failure_blocks_migration(self):
        pg = ctl.postgres()
        with patch.object(pg, "sql", return_value="t|f|t|t|t|t|t|t|t|t"):
            with self.assertRaises(SystemExit):
                pg.acl(None)

    def test_backup_restores_only_into_new_database(self):
        pg = ctl.postgres()
        with tempfile.TemporaryDirectory() as temp:
            commands = []

            def execute(args, data=b""):
                commands.append((args, data))
                return b"PGDMPdemo" if args[0] == "pg_dump" else b"1|2|3"

            with patch.object(pg, "ROOT", Path(temp)):
                saved = pg.backup(execute)
                self.assertEqual(saved.read_bytes(), b"PGDMPdemo")
            restores = [a for a, data in commands if a[0] == "pg_restore"]
            self.assertEqual(len(restores), 1)
            scratch = restores[0][-1]
            self.assertRegex(scratch, r"^family_restore_[a-f0-9]{16}$")
            self.assertEqual(commands[-1][1], f"DROP DATABASE {scratch};".encode())

    def test_atomic_save_is_private_even_with_permissive_umask(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            previous = os.umask(0o022)
            try:
                ctl.save(path, b"one")
                self.assertEqual(ctl.private(path).stat().st_mode & 0o777, 0o600)
                ctl.save(path, b"two")
                self.assertEqual(ctl.private(path).read_bytes(), b"two")
                temp = path.with_suffix(".tmp")
                temp.symlink_to(path)
                ctl.save(path, b"three")  # what an older, interrupted try left is neither followed nor in the way
                self.assertTrue(temp.is_symlink())
                self.assertEqual(path.read_bytes(), b"three")
                self.assertEqual(ctl.private(path).stat().st_mode & 0o777, 0o600)
            finally:
                os.umask(previous)

    def test_private_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings"
            path.write_text("{}")
            path.chmod(0o600)
            self.assertEqual(ctl.private(path), path)
            path.chmod(0o644)
            with self.assertRaises(SystemExit):
                ctl.private(path)
            link = path.with_name("link")
            link.symlink_to(path)
            with self.assertRaises(SystemExit):
                ctl.private(link)

    def test_backup_survives_source_change(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "db"
            with closing(sqlite3.connect(source)) as db:
                db.executescript(
                    "CREATE TABLE items(name TEXT); CREATE TABLE offers(price INTEGER); INSERT INTO items VALUES('tea');"
                )
                source.chmod(0o600)
                copy = ctl.backup(source, Path(folder) / "copies")
                db.executescript("DELETE FROM items;")
            with closing(sqlite3.connect(copy)) as restored:
                self.assertEqual(
                    restored.execute("SELECT * FROM items").fetchall(), [("tea",)]
                )

    def test_refuse_open_origin(self):
        with patch.object(ctl, "run", return_value="HTTP/1.1 200 OK"):
            with self.assertRaises(ValueError):
                ctl.probe(HOST)
        with patch.object(
            ctl,
            "run",
            side_effect=[
                "HTTP/2 401\nWWW-Authenticate: Bearer",
                json.dumps({"issuer": "https://unrelated.example.org"}),
                "{}",
            ],
        ):
            with self.assertRaises(ValueError):
                ctl.probe(HOST)

    def test_anonymous_shopping_must_be_denied(self):
        answers = [
            "HTTP/2 401\nWWW-Authenticate: Bearer",
            json.dumps(
                {
                    "issuer": "https://" + HOST,
                    "registration_endpoint": "https://" + HOST + "/register",
                }
            ),
            json.dumps(
                {
                    "resource": "https://" + HOST + "/mcp",
                    "authorization_servers": ["https://" + HOST],
                }
            ),
            '<form action="/sign-in">Continue with Google</form>',
        ]
        with patch.object(ctl, "run", side_effect=answers + ["200"]):
            with self.assertRaises(ValueError):
                ctl.probe(HOST)
        with patch.object(
            ctl, "run", side_effect=answers + ["401", "404", "200", "200"]
        ):
            ctl.probe(HOST)

    def test_tunnel_stays_stopped_on_preflight_failure(self):
        with (
            patch.object(ctl, "stage", return_value=Path("/example")),
            patch.object(ctl, "save"),
            patch.object(ctl, "run"),
            patch.object(ctl, "stop") as stop,
            patch.object(ctl, "start") as start,
            patch.object(ctl.shutil, "which", return_value="/example/cloudflared"),
            patch.object(ctl, "preflight", side_effect=SystemExit("unprotected")),
        ):
            with self.assertRaises(SystemExit):
                ctl.install(HOST, "example")
            stop.assert_called_once_with(ctl.TUNNEL)
            self.assertEqual(start.call_count, 1)
            job = start.call_args.args[0]
            self.assertTrue(job["KeepAlive"])
            self.assertEqual(job["Label"], ctl.WEB)
            self.assertEqual(job["ProgramArguments"][-1], "family_hub.remote")
            self.assertEqual(job["Umask"], 0o077)
            self.assertIn("FAMILY_HUB_DATABASE", job["EnvironmentVariables"])


if __name__ == "__main__":
    unittest.main()
