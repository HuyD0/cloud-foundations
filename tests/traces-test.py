#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==2.0.1"]
# ///
"""Offline test of tools/traces.py. A local database file stands in for Databricks."""

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import traces
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local/gateway"))
import receipt

GATEWAY, DRILL = traces.SCHEMAS
SPANS = [(GATEWAY, "a_otel_spans"), (GATEWAY, "b_otel_spans"), (DRILL, "c_otel_spans")]


def source(rows=1):
    db = duckdb.connect()
    db.execute("attach ':memory:' as source")
    for schema, table in SPANS:
        db.execute(f"create schema if not exists source.{schema}")
        db.execute(f"""create table source.{schema}.{table} as select now() as time, 'gateway.call' as name,
          '{{"gw.app":"{table[0]}","gw.outcome":"ok","gw.cost_micros":2500}}'::json::variant as attributes,
          [{{'attributes': '{{"deep":1}}'::json::variant}}] as events from range({rows})""")
    return db


class Traces(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "it's here"
        # The local gateway is discovered under the user's home, separately from the archive.
        self.enterContext(mock.patch.object(Path, "home", return_value=self.home))
        for name, value in {
            "HOME": self.home,
            "COPY": self.home / "traces.duckdb",
            "CHECKED": self.home / "checked",
        }.items():
            patch = mock.patch.object(traces, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        fake = mock.patch.object(traces, "gateway_rows", return_value=())
        fake.start()
        self.addCleanup(fake.stop)
        self.home.mkdir(mode=0o700)
        traces.CHECKED.touch()  # so that a query does not look for news, unless a test wants it

    def query(self, sql):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            traces.query(sql)
        return out.getvalue()

    def test_copy_then_query(self):
        self.assertEqual(traces.copy(source(), SPANS), 3)
        self.assertEqual(oct(traces.COPY.stat().st_mode)[-3:], "600")
        self.assertEqual(oct(self.home.stat().st_mode)[-3:], "700")
        calls = self.query("select app, usd from calls order by app")
        self.assertIn("0.0025", calls)
        # Only the gateway's tables have its notes.
        self.assertIn("2", self.query("select count(*) as n from calls"))
        self.assertNotIn("c", self.query("select app as x from calls where app = 'c'").replace("varchar", ""))
        self.assertIn("1", self.query(f"select events[1].attributes['deep']::int as deep from {DRILL}.c_otel_spans"))
        self.assertIn("c_otel_spans", self.query(""))

    def test_a_report_sent_twice_counts_once(self):
        db = source()
        for _ in range(2):
            db.execute(f"""insert into source.{GATEWAY}.a_otel_spans select now(), 'device.call',
              '{{"gw.source":"on_device","gw.verdict":"kept","gw.request_id":"od_1"}}'::json::variant, []""")
        traces.copy(db, SPANS)
        found = self.query("select 'n' || count(*) as n, source, any_value(verdict) as v from calls group by all")
        self.assertRegex(found, r"n1 +│ on_device │ kept")
        self.assertRegex(found, r"n2 +│ gateway")

    def test_local_and_archive(self):
        db = source()
        db.execute(f"""insert into source.{GATEWAY}.a_otel_spans select now(), 'device.call',
          '{{"gw.source":"on_device","gw.request_id":"same"}}'::json::variant, []""")
        traces.copy(db, SPANS)
        rows = [(1, "device.call", '{"gw.source":"on_device","gw.request_id":"same"}'),
                (2, "gateway.call", '{"gw.route":"credit_estimate","gw.cost_micros":3000}')]
        with mock.patch.object(traces, "gateway_rows", return_value=rows):
            result = self.query("select 'n' || count(*) as n, sum(usd) as usd, max(route) as choice from calls")
            self.assertIn("n4", result)
            self.assertIn("credit_estimate", result)
            self.assertIn("0.008", result)
        self.assertIn("n3", self.query("select 'n' || count(*) as n from calls"))

    def test_provider_span_is_never_a_second_call(self):
        rows = [
            (1, "gateway.call", '{"gw.prompt_cache":"hit","gw.input_tokens":10,"gw.cache_read_tokens":4,'
             '"gw.provider_us":23000,"gw.first_text_ms":21,"gw.first_chunk_us":5000,"gw.cost_micros":3000}'),
            (2, "chat sample", '{"gw.cost_micros":3000}'),
        ]
        db = duckdb.connect()
        with mock.patch.object(traces, "gateway_rows", return_value=rows):
            traces.combined(db)
            self.assertEqual(db.execute("""select prompt_cache, cache_read_tokens, provider_ms,
                             first_text_ms, first_chunk_ms, usd from calls""").fetchall(),
                             [("hit", 4, 23, 21, 5, 0.003)])
        db.close()

    def test_credit_report_is_offline_and_conservative(self):
        db = duckdb.connect()
        db.execute("""create table calls as select 'google' provider, 'gateway' as source,
            0.02 usd, 'real' cost_basis, 'credit_estimate' as route, now() as time""")
        now = traces.datetime.now(traces.UTC)
        item = {"remaining_micros": 50000, "enabled_models": ["example"],
                "checked": now.isoformat(), "expires": (now + traces.timedelta(hours=1)).isoformat()}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            traces.credit_report(db, {"google": item}, now)
            item["included_spend_micros"] = 20000
            traces.credit_report(db, {"google": item}, now)
            item["included_spend_micros"] = 25000
            traces.credit_report(db, {"google": item}, now)
            traces.credit_report(db, {"google": item}, now + traces.timedelta(hours=2))
        self.assertIn("left 0.030000", out.getvalue())
        self.assertIn("credit route 0.020000", out.getvalue())
        self.assertIn("left 0.050000", out.getvalue())
        self.assertIn("remaining unknown", out.getvalue())
        self.assertIn("expired", out.getvalue())
        self.assertIn("no confirmed credit", out.getvalue())

    def test_unassigned_costs_are_visible_and_not_assumed_covered(self):
        db = duckdb.connect()
        traces.combined(db)
        now = traces.datetime.now(traces.UTC)
        item = {"remaining_micros": 100000, "enabled_models": ["example"],
                "checked": now.isoformat(), "expires": (now + traces.timedelta(hours=1)).isoformat()}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            traces.credit_report(db, {"google": item}, now)
        self.assertIn("total tracked 0.000000", out.getvalue())
        db.execute("""insert into local_spans values
            (?, 'gateway.call', '{"gw.cost_micros":12000}'::json::variant),
            (?, 'gateway.call', '{"gw.provider":"google","gw.cost_micros":3000}'::json::variant)
            """, [now.replace(tzinfo=None)] * 2)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            traces.credit_report(db, {"google": item}, now)
        self.assertIn("total tracked 0.015000", out.getvalue())
        self.assertIn("Unassigned provider 0.012000", out.getvalue())
        self.assertIn("remaining unknown", out.getvalue())
        self.assertNotIn("allowance left", out.getvalue())

    def test_delivery_accepts_exactly_one_settled_local_request(self):
        key = "gw_" + "b" * 32
        sql = receipt.statement(key, "test-openai", "openai/example", 300)
        attrs = {"gw.app": "tester", "gw.feature": "test", "gw.provider": "openai",
                 "gw.model": "openai/example", "gw.outcome": "ok", "gw.request_id": key,
                 "gw.logical_model": "test-openai", "gw.stop_reason": "end_turn",
                 "gw.input_tokens": 6, "gw.output_tokens": 1, "gw.cost_basis": "real",
                 "gw.cost_micros": 5, "gw.first_text_ms": 40, "gw.total_ms": 100}
        with duckdb.connect() as db:
            traces.combined(db)

            def insert(values):
                db.execute("insert into local_spans values (now(), 'gateway.call', ?::json::variant)",
                           [json.dumps(values)])

            def result():
                return db.execute(sql).fetchone()[0]

            self.assertEqual(result(), "missing")
            for field, bad in [("request_id", "other"), ("provider", "google"), ("feature", "other"),
                               ("outcome", "error"), ("cost_basis", "reserved"), ("cost_micros", 301),
                               ("logical_model", "other"), ("app", "phone"), ("stop_reason", "limit"),
                               ("first_text_ms", None), ("output_tokens", 0)]:
                insert(attrs | {"gw." + field: bad})
                self.assertEqual(result(), "missing", field)
                db.execute("delete from local_spans")
            insert(attrs)
            self.assertEqual(result(), "delivery_verified")
            insert(attrs)
            self.assertEqual(result(), "missing")
        for value in (None, "unknown", "gw_'", "gw_" + "x" * 32):
            with self.assertRaises(ValueError):
                receipt.statement(value, "test-openai", "openai/example", 300)

    def test_a_query_cannot_change_the_copy(self):
        traces.copy(source(), SPANS)
        with self.assertRaises(traces.Stop):
            self.query(f"drop table {DRILL}.c_otel_spans")

    def test_a_failed_copy_leaves_the_old_one(self):
        traces.copy(source(), SPANS)
        before = traces.COPY.read_bytes()
        with self.assertRaisesRegex(traces.Stop, "gone could not be read"):
            traces.copy(source(5), [*SPANS, (DRILL, "gone")])
        self.assertEqual(traces.COPY.read_bytes(), before)

    def test_a_rebuilt_databricks_does_not_wipe_the_copy(self):
        traces.copy(source(3), SPANS)
        with contextlib.redirect_stderr(io.StringIO()) as said:
            traces.copy(source(1), SPANS)
            traces.copy(source(1), SPANS)
        kept = list(self.home.glob("traces.before-*.duckdb"))
        self.assertEqual([sum(traces.held(path).values()) for path in kept], [9])
        self.assertEqual(said.getvalue().count("fewer rows"), 1)

    def test_only_tables_with_new_rows_are_copied_again(self):
        db = source()
        traces.copy(db, SPANS)
        self.assertEqual(traces.refresh(db, SPANS), "Nothing new in Databricks.")
        db.execute(f"insert into source.{GATEWAY}.a_otel_spans from source.{GATEWAY}.a_otel_spans")
        real = traces.copy
        with mock.patch.object(traces, "copy", side_effect=real) as copied:
            self.assertEqual(traces.refresh(db, SPANS), "Fetched 1 new rows from 1 tables.")
        self.assertEqual(copied.call_args.args[2], [SPANS[0]])
        self.assertEqual(list(traces.held(traces.COPY).values()).count(1), 2)
        self.assertIn("3", self.query("select count(*) as n from calls"))
        # A rebuilt or changed Databricks means a whole new copy.
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("everything", traces.refresh(source(), SPANS))
            self.assertIn("everything", traces.refresh(source(), SPANS[:2]))

    def test_a_query_looks_for_news_at_most_hourly_and_works_without(self):
        traces.copy(source(), SPANS)
        with mock.patch.object(traces, "sync", side_effect=traces.Stop("no network")) as sync:
            self.query("")
            sync.assert_not_called()
            traces.os.utime(traces.CHECKED, (0, 0))
            self.assertIn("2", self.query("select count(*) as n from calls"))
            sync.assert_called_once_with(everything=False)
            with mock.patch.dict(traces.os.environ, {"OFFLINE": "1"}):
                self.query("")
            sync.assert_called_once()

    def test_a_query_works_when_az_is_not_installed(self):
        traces.copy(source(), SPANS)
        traces.os.utime(traces.CHECKED, (0, 0))
        missing = mock.patch.object(traces.subprocess, "run", side_effect=FileNotFoundError("az"))
        with missing, mock.patch.object(traces, "host", return_value=""):
            self.assertIn("2", self.query("select count(*) as n from calls"))
            with self.assertRaisesRegex(traces.Stop, "not installed"):
                traces.sync()

    def test_a_second_sync_waits(self):
        order = []

        def second():
            with traces.alone():
                order.append("second")

        with traces.alone():
            other = threading.Thread(target=second)
            other.start()
            other.join(0.2)
            order.append("first")
        other.join(5)
        self.assertEqual(order, ["first", "second"])

    def test_lists_tables_only_and_reads_every_page(self):
        def ask(address, key, path, **values):
            if path == "metastore_summary":
                return {"external_access_enabled": True}
            if values["page_token"]:
                return {"tables": [{"name": "second", "table_type": "MANAGED"}]}
            shown = [{"name": "first", "table_type": "MANAGED"}, {"name": "v", "table_type": "VIEW"}]
            return {"tables": shown, "next_page_token": "2"}

        with mock.patch.object(traces, "ask", ask):
            self.assertEqual([t for _, t in traces.tables("", "")], ["first", "second"] * 2)
        with mock.patch.object(traces, "ask", lambda *a, **k: {}), self.assertRaisesRegex(traces.Stop, "External"):
            traces.tables("", "")

    def test_local_gateway_without_an_archive(self):
        apps = self.home / "Library/Application Support/Gateway/apps.json"
        apps.parent.mkdir(parents=True)
        apps.write_text("{}")
        rows = [(1, "gateway.call", '{"gw.cost_micros":3000}')]
        with mock.patch.object(traces, "gateway_rows", return_value=rows):
            result = self.query("select origin || ':' || count(*) as total from calls group by origin")
        self.assertIn("local:1", result)
        self.assertFalse(traces.COPY.exists())

    def test_no_copy_and_no_sign_in_are_said_plainly(self):
        with self.assertRaisesRegex(traces.Stop, "make sync"):
            traces.query("")
        failed = mock.Mock(returncode=1, stdout="", stderr="secret details")
        run = mock.patch.object(traces.subprocess, "run", return_value=failed)
        with run, self.assertRaisesRegex(traces.Stop, "az login"):
            traces.token()


if __name__ == "__main__":
    unittest.main()
