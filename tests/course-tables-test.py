"""Private app code and credentials are never required by public CI."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local/course/tables"))
import setup as operator
import records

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
