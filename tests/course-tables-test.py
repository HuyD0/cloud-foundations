"""Private app code and credentials are never required by public CI."""
from contextlib import nullcontext, redirect_stdout
import hashlib
import json
import uuid
from copy import deepcopy
import gzip
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local/course/tables"))
import setup as operator
import records
import beta_copy as beta
import restore
import runtime

SETTINGS = dict(subscription_id="example", location_short="test", location="example", environment="test")


def fixture():
    name, account = operator.expected(SETTINGS)
    actions = ["Microsoft.Storage/storageAccounts/tableServices/tables/entities/" + a for a in
               ("read", "write", "delete", "add/action", "update/action")]
    data = {
        "azurerm_resource_group.alpha": dict(name="rg-" + name, location="example"),
        "azapi_resource.account": dict(name=account, body=dict(sku=dict(name="Standard_LRS"),
            properties=dict(allowSharedKeyAccess=False, allowBlobPublicAccess=False,
                            minimumTlsVersion="TLS1_2", supportsHttpsTrafficOnly=True))),
        "azuread_application.alpha": dict(sign_in_audience="AzureADMyOrg", display_name=name),
        "azuread_service_principal.alpha": {},
        'azuread_application_certificate.role["first"]': dict(value="public"),
        "azurerm_role_definition.rows": dict(permissions=[dict(actions=[], data_actions=actions)]),
    }
    for key in operator.TABLES:
        data[f'azapi_resource.table["{key}"]'] = dict(name="drill" + key)
        data[f'azurerm_role_assignment.table["{key}"]'] = dict(principal_type="ServicePrincipal")
    refs = dict(scope=dict(references=["azapi_resource.table", "each.key"]),
                principal_id=dict(references=["azuread_service_principal.alpha.object_id"]),
                role_definition_id=dict(references=["azurerm_role_definition.rows.role_definition_resource_id"]))
    return dict(applyable=True, configuration=dict(root_module=dict(resources=[
        dict(address="azurerm_role_assignment.table", expressions=refs)])),
        resource_changes=[dict(address=k, change=dict(actions=["create"], after=v)) for k, v in data.items()])


class SaveReceipts(unittest.TestCase):
    adapter = SimpleNamespace(
        TABLES={"docs": dict(owner="text", path="text", body="text", updated_at="number"),
                "board": dict(owner="text", name="text", body="text", updated_at="number")},
        key=lambda value: value, _pack=lambda name, text: {name: text})
    doc = dict(owner="local", path="lesson", body="{}", updated_at=1.5)
    item = dict(doc, PartitionKey="local", RowKey="lesson")
    receipts = [uuid.UUID(int=i, version=4).hex for i in range(51)]

    def test_copy_preserves_presence_and_exact_order(self):
        for extra in ({}, {"saves": self.receipts[0]}, {"saves": " ".join(self.receipts[49::-1])}):
            source = dict(self.item, **extra)
            row = runtime.decode_entity(self.adapter, "docs", source)
            self.assertEqual(row, dict(self.doc, **extra))
            self.assertEqual(records.entity(self.adapter, "docs", row), source)
        rows = {name: [] for name in operator.TABLES}
        rows["docs"].append(dict(self.doc, saves=" ".join(self.receipts[:2])))
        for change in ({}, {"saves": self.receipts[0]}, {"saves": " ".join(self.receipts[1::-1])}):
            with self.assertRaisesRegex(SystemExit, "Snapshot mismatch"):
                beta.compare(rows, dict(rows, docs=[dict(self.doc, **change)]), set())

    def test_reject_malformed_or_unexpected_fields(self):
        a, b = self.receipts[10:12]
        for text in (None, [], 1, "", " " + a, a + " ", a + "  " + b, a + "\t" + b, a + " " + a,
                     a.upper(), a[:-1], a.replace("4", "5"), a.replace("8", "f"), " ".join(self.receipts)):
            with self.subTest(value=type(text)), self.assertRaises(ValueError):
                runtime.decode_entity(self.adapter, "docs", dict(self.item, saves=text))
        for change in (dict(RowKey="other"), dict(PartitionKey="other"), dict(other="unknown"),
                       dict(body_z00=b"extra"), dict(updated_at=True), dict(updated_at=float("inf"))):
            with self.assertRaises(ValueError):
                runtime.decode_entity(self.adapter, "docs", dict(self.item, saves=a, **change))
        board = records.sample("example")["board"][0]
        with self.assertRaises(ValueError):
            records.entity(self.adapter, "board", dict(board, saves=a))
        for name, value in [("docs", None), ("board", a)]:
            rows = records.sample("example")
            rows[name][0]["saves"] = value
            with patch.object(restore, "isolated") as scratch, self.assertRaisesRegex(ValueError, "save receipts"):
                restore.recover_snapshot(gzip.compress(json.dumps(rows).encode()), b"unused")
            scratch.assert_not_called()

    def test_recovery_preserves_whole_seconds_and_rejects_changed_data(self):
        rows = {name: [] for name in operator.TABLES}
        rows["docs"] = [dict(self.doc, saves=self.receipts[0], updated_at=2.0), dict(self.doc, path="other")]
        backup = gzip.compress(json.dumps(rows).encode())

        def recover(**change):
            exported = deepcopy(rows)
            exported["docs"][0].update(updated_at=2)
            exported["docs"][0].update(change)
            exported["docs"][1]["saves"] = None
            with patch.object(restore, "isolated", return_value=nullcontext(Mock(return_value=json.dumps(exported)))):
                return restore.recover_snapshot(backup, b"unused")

        self.assertEqual(beta.encoded(recover()), beta.encoded(rows))
        for change in (dict(saves=None), dict(saves=self.receipts[1]), dict(updated_at=3), dict(updated_at=2.1)):
            with self.assertRaisesRegex(SystemExit, "Restored rows differ"):
                recover(**change)


class Isolation(unittest.TestCase):
    def audit(self, plan):
        with redirect_stdout(io.StringIO()):
            operator.audit(plan, SETTINGS, "public")

    def test_only_new_isolated_resources(self):
        plan = fixture()
        self.audit(plan)
        for actions in (["delete"], ["update"], ["no-op"], ["delete", "create"]):
            changed = deepcopy(plan)
            changed["resource_changes"][0]["change"]["actions"] = actions
            with self.assertRaises(SystemExit):
                self.audit(changed)
        for key in ("resource_drift", "deferred_changes", "errored"):
            with self.assertRaises(SystemExit):
                self.audit({**plan, key: True})

    def test_public_or_wider_access_stops_plan(self):
        plan = fixture()
        plan["configuration"]["root_module"]["resources"][0]["expressions"]["scope"]["references"] = [
            "azapi_resource.account"]
        with self.assertRaises(SystemExit):
            self.audit(plan)
        for key in ("allowSharedKeyAccess", "allowBlobPublicAccess"):
            plan = fixture()
            plan["resource_changes"][1]["change"]["after"]["body"]["properties"][key] = True
            with self.assertRaises(SystemExit):
                self.audit(plan)
        plan = fixture()
        plan["resource_changes"][5]["change"]["after"]["permissions"][0]["data_actions"].append("*")
        with self.assertRaises(SystemExit):
            self.audit(plan)

    def test_identity_keys_and_complete_input(self):
        data = records.sample("example")
        self.assertEqual(len(records.ordered(data)), 5)
        with self.assertRaises(SystemExit):
            records.ordered({**data, "events": data["events"] * 2})
        del data["summaries"]
        with self.assertRaises(SystemExit):
            records.ordered(data)

    def test_beta_has_separate_identity_and_state(self):
        old = operator.ALPHA
        new = operator.BETA
        self.assertNotEqual(old.root, new.root)
        self.assertNotEqual(old.stack, new.stack)
        for file in ("main.tf", "versions.tf", "tests/access.tftest.hcl"):
            alpha = (old.stack / file).read_text()
            expected = alpha.replace("alpha", "beta").replace("Alpha", "Beta").replace("stca", "stcb")
            expected = expected.replace("state from Beta", "state from Alpha")
            self.assertEqual((new.stack / file).read_text(), expected)
        name, account = operator.expected(SETTINGS, new)
        self.assertTrue(account.startswith("stcb"))
        base = json.dumps(fixture()).replace("alpha", "beta")
        plan = json.loads(base.replace(operator.expected(SETTINGS)[1], account))
        with redirect_stdout(io.StringIO()):
            operator.audit(plan, SETTINGS, "public", new)
        with self.assertRaises(SystemExit):
            operator.audit(fixture(), SETTINGS, "public", new)
        with self.assertRaises(SystemExit):
            self.audit(plan)
        plan["resource_changes"][5]["change"]["actions"] = ["update"]
        with self.assertRaises(SystemExit):
            operator.audit(plan, SETTINGS, "public", new)

    def test_beta_source_is_the_sibling_public_site_only(self):
        policy = dict(hostname="course.example.invalid", admins=["one", "two"])
        endpoint = "https://source.table.core.windows.net"
        env = dict(DRILL_HOME_ORIGIN="https://example.invalid", DRILL_DATABASE_URL=endpoint,
                   DRILL_USER_HEADER="x-ms-client-principal-id", DRILL_ACCESS="approval",
                   DRILL_ADMINS="two,one", DRILL_COURSE_DEFAULT="lessons")

        def check(values):
            app = dict(hosts=[policy["hostname"]], env=[dict(name=k, value=v) for k, v in values.items()])
            return beta.source_info([app], policy, SETTINGS)

        self.assertEqual(check(env)[:2], (endpoint, "drill"))
        for tier in (operator.ALPHA, operator.BETA):
            account = operator.expected(SETTINGS, tier)[1]
            with self.assertRaises(SystemExit):
                check(dict(env, DRILL_DATABASE_URL=f"https://{account}.table.core.windows.net"))
        for key in env:
            with self.assertRaises(SystemExit):
                check({**env, key: "different"})

    def test_full_beta_access_comparison(self):
        one, two, visitor, waiting, removed, learner = [str(uuid.UUID(int=i)) for i in range(1, 7)]
        admins = {one, two}
        data = {name: [] for name in operator.TABLES}
        for who, fields in ((visitor, {}), (waiting, {"out": 1}), (removed, {"state": "removed"}),
                            (learner, {"state": "approved", "ai": 7})):
            short = hashlib.sha1(who.encode(), usedforsecurity=False).hexdigest()[:16]
            data["docs"].append(dict(owner="local", path="/people/" + short,
                                     body=json.dumps(dict(key=who, **fields)), updated_at=1.0))
        data["docs"].append(dict(owner=learner, path="progress", body='{"step":2}', updated_at=2.0))
        original = deepcopy(data)
        after = deepcopy(data)
        after["docs"].reverse()
        result = beta.compare(data, after, admins)["stringData"]
        self.assertEqual(set(result["admins"].split(",")), admins)
        self.assertEqual(set(result["allowed"].splitlines()), admins | {visitor, waiting, learner})
        self.assertEqual([x[2] for x in beta.roster(data, admins)], ["approved", "waiting", "removed", "approved"])
        self.assertEqual(data, original)
        for index, change in [(3, {"ai": 8}), (2, {"state": "approved"}), (4, {"step": 1})]:
            changed = deepcopy(data)
            row = changed["docs"][index]
            row["body"] = json.dumps({**json.loads(row["body"]), **change})
            with self.assertRaises(SystemExit):
                beta.compare(data, changed, admins)
        data["docs"].pop(3)
        with self.assertRaises(SystemExit):
            beta.roster(data, admins)

    def test_private_output_refuses_replacement(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "example"
            operator.write_once(path, b"sample")
            self.assertEqual(operator.private(path).stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                operator.write_once(path, b"replacement")
            path.chmod(0o644)
            with self.assertRaises(SystemExit):
                operator.private(path)
            link = Path(temp) / "link"
            link.symlink_to(path)
            with self.assertRaises(SystemExit):
                operator.private(link)


if __name__ == "__main__":
    unittest.main()
