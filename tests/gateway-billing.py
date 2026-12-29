"""Offline protocol, disclosure and accounting checks. No sign-ins or network required."""

import asyncio
import contextlib
import json
import os
import sys
import tempfile
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "local/gateway/billing"))
import accounts
import server
import prepare

NOW = datetime(2030, 2, 1, 10, tzinfo=UTC)
MODEL = "openai/gpt-5.4-mini"


def example(at):
    return {
        "openai": {
            "checked": at.isoformat(),
            "remaining_micros": 8000000,
            "enabled_models": [MODEL],
            "grants": [
                {
                    "kind": kind,
                    "approved": approved,
                    "remaining_micros": value,
                    "expires": (at + timedelta(hours=hours)).isoformat(),
                }
                for hours, value, kind, approved in (
                    (120, 6000000, "purchased", False),
                    (2, 2000000, "promotion", True),
                )
            ],
        }
    }


@contextlib.contextmanager
def home():
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "Library/Application Support/Gateway Billing"
        target.mkdir(mode=0o700, parents=True)
        with patch.object(server, "ROOT", target):
            yield Path(folder)


def write(at):
    path = server.ROOT / "observations.json"
    path.write_text(json.dumps(example(at)))
    path.chmod(0o600)
    return path


class Billing(unittest.TestCase):
    def test_private_observations_and_expiry(self):
        with home():
            self.assertEqual(
                server.grants(NOW)["providers"]["openai"]["status"], "unknown"
            )
            path = write(NOW)
            item = server.grants(NOW)["providers"]["openai"]
            self.assertEqual(item["balance_usd"], "8.000000")
            self.assertTrue(item["grants"][0]["within_30_days"])
            after = server.grants(NOW + timedelta(hours=2))["providers"]["openai"]
            self.assertEqual(after["balance_usd"], "6.000000")
            self.assertTrue(after["grants"][0]["expired"])
            self.assertIsNone(
                server.grants(NOW + timedelta(days=1))["providers"]["openai"][
                    "balance_usd"
                ]
            )
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                server.grants(NOW)
            path.chmod(0o600)
            path.rename(path.with_suffix(".other"))
            path.symlink_to(path.with_suffix(".other"))
            with self.assertRaises(OSError):
                server.grants(NOW)

    def test_no_estimate_from_uncertain_usage(self):
        with home(), patch.object(server, "totals") as totals:
            write(NOW)
            counts = {"openai": (500000, 0, 0), "unassigned": (0, 0, 0)}
            totals.return_value = counts, NOW
            self.assertEqual(
                server.priority(NOW)["choices"][0]["estimated_usd_in_next_grant"],
                "1.500000",
            )
            counts["openai"] = (2000000, 0, 0)
            self.assertFalse(server.priority(NOW)["choices"])
            counts["openai"] = (0, 1, 0)
            self.assertFalse(server.priority(NOW)["choices"])
            counts["openai"] = (0, 0, 0)
            counts["unassigned"] = (1, 0, 0)
            self.assertFalse(server.priority(NOW)["choices"])
            counts["unassigned"] = (0, 0, 0)
            totals.return_value = counts, NOW - timedelta(hours=25)
            self.assertFalse(server.priority(NOW)["choices"])

    def test_only_pinned_read_calls(self):
        sub, tenant = str(uuid.uuid4()), str(uuid.uuid4())
        profile = "/providers/Microsoft.Billing/billingAccounts/sample:one/billingProfiles/demo"
        google = dict(project="project-sample", account="AAAAAA-BBBBBB-CCCCCC")
        pins = {
            "azure": dict(subscription=sub, tenant=tenant, profile=profile),
            "google": google,
        }
        answers = [
            dict(id=sub, tenantId=tenant),
            dict(
                properties=dict(
                    billingAccountAgreementType="MicrosoftCustomerAgreement",
                    billingProfileId=profile,
                )
            ),
            dict(
                properties=dict(
                    balanceSummary=dict(currentBalance=dict(currency="USD", value=0)),
                    isEstimatedBalance=False,
                )
            ),
            dict(
                projectId=google["project"],
                billingAccountName="billingAccounts/" + google["account"],
                billingEnabled=True,
            ),
        ]
        with patch.object(accounts, "command", side_effect=answers) as cli:
            result = accounts.check(pins)
        self.assertEqual(result["azure"]["balance"], "0")
        self.assertIsNone(result["google"]["balance"])
        self.assertTrue(result["google"]["billing_enabled"])
        for marker in (sub, tenant, profile, google["project"], google["account"]):
            self.assertNotIn(marker, json.dumps(result))
        self.assertEqual(cli.call_count, 4)
        for call in cli.call_args_list[1:3]:
            self.assertEqual(call.args[:5], ("az", "rest", "--method", "get", "--url"))
            self.assertTrue(call.args[5].startswith(accounts.ARM + "/"))
        self.assertEqual(
            cli.call_args_list[-1].args[:4],
            ("gcloud", "billing", "projects", "describe"),
        )
        with patch.object(
            accounts,
            "command",
            side_effect=[dict(id="wrong", tenantId=tenant), OSError("private error")],
        ) as cli:
            result = accounts.check(pins)
            self.assertEqual(cli.call_count, 2)
            self.assertNotIn("private error", json.dumps(result))
            self.assertNotIn("balance", result["azure"])
            self.assertNotIn("balance", result["google"])

    def test_separate_private_inputs(self):
        with home() as folder, patch.object(accounts, "check") as checker:
            checker.return_value = {"google": {"status": "read"}}
            data = {"google": {"project": "example", "account": "sample"}}
            prepare.prepare("pin", data)
            with self.assertRaises(ValueError):
                prepare.prepare("pin", data)
            checker.assert_called_once()
            prepare.prepare("observe", example(NOW))
            with self.assertRaises(ValueError):
                prepare.prepare("observe", example(NOW - timedelta(seconds=1)))
            prepare.prepare(
                "observe",
                {
                    "google": {
                        "checked": NOW.isoformat(),
                        "grants": [],
                        "enabled_models": [],
                        "remaining_micros": 0,
                    }
                },
            )
            self.assertEqual(set(server.observations()), {"openai", "google"})
            self.assertFalse((folder / "Library/Application Support/Gateway").exists())
            for item in server.ROOT.iterdir():
                self.assertEqual(item.stat().st_mode & 0o777, 0o600)

    def test_complete_stdio_round_trip(self):
        async def run(directory):
            params = StdioServerParameters(
                command=sys.executable,
                args=["-IB", str(server.HERE / "server.py")],
                env={"HOME": str(directory), "TRACES_HOME": str(directory / "archive")},
            )
            async with (
                stdio_client(params) as (reader, writer),
                ClientSession(reader, writer) as client,
            ):
                await client.initialize()
                tools = (await client.list_tools()).tools
                self.assertEqual(
                    {t.name for t in tools},
                    {
                        "credit_grants",
                        "gateway_spending",
                        "credit_priority",
                        "check_billing_accounts",
                    },
                )
                for t in tools:
                    self.assertTrue(t.annotations.readOnlyHint)
                    self.assertFalse(t.inputSchema.get("properties"))

                async def call(name):
                    r = await client.call_tool(name, {})
                    self.assertFalse(r.isError)
                    self.assertNotIn("hidden", str(r))
                    return r.structuredContent

                self.assertEqual(
                    (await call("credit_grants"))["providers"]["openai"]["balance_usd"],
                    "8.000000",
                )
                totals = await call("gateway_spending")
                self.assertEqual(totals["total_usd"], "0.015000")
                self.assertEqual(
                    totals["providers"]["unassigned"]["tracked_usd"], "0.003000"
                )
                self.assertFalse((await call("credit_priority"))["choices"])
                self.assertEqual(
                    (await call("check_billing_accounts"))["google"]["status"],
                    "not configured",
                )
                self.assertTrue((await client.call_tool("run_sql", {})).isError)

        with home() as directory:
            now = datetime.now(UTC)
            write(now)
            archive = directory / "archive"
            archive.mkdir()
            (archive / "checked").touch()
            with server.traces.duckdb.connect(str(archive / "traces.duckdb")) as db:
                db.execute("create schema ai_gateway_traces")
                db.execute(
                    """create table ai_gateway_traces.example_otel_spans as
                  select ?::timestamp as time, 'gateway.call' as name,
                  '{"gw.provider":"openai","gw.cost_micros":12000,"gw.app":"hidden"}'::json::variant as attributes
                  union all select ?::timestamp, 'gateway.call',
                  '{"gw.provider":"hidden","gw.cost_micros":3000}'::json::variant""",
                    [now.replace(tzinfo=None)] * 2,
                )
            asyncio.run(asyncio.wait_for(run(directory), 30))


if __name__ == "__main__":
    unittest.main()
