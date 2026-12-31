"""Offline checks for a saved identity plan and the storage operations it covers."""

import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from azure.core import MatchConditions
from azure.data.tables import TableTransactionError, UpdateMode
from service.storage import Conflict, TableStore, Write

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "local/gateway"))
import guard
import review_refresh

GROUP = "/subscriptions/example/resourceGroups/test"
TABLE = (
    GROUP
    + "/providers/Microsoft.Storage/storageAccounts/example/tableServices/default/tables/counters"
)
ENTITY = "Microsoft.Storage/storageAccounts/tableServices/tables/entities/"
APP, SP = guard.APP, guard.PRINCIPAL
ROLE, GRANT = guard.ROLE, guard.GRANT


def identity_plan(renew=False):
    # Terraform knows the links before Azure assigns the IDs.
    values = {
        APP: {},
        SP: {},
        ROLE: {
            "name": "example-spending-records",
            "scope": GROUP,
            "assignable_scopes": [GROUP],
            "permissions": [
                {
                    "actions": [],
                    "data_actions": [
                        ENTITY + op for op in ("read", "add/action", "update/action", "write")
                    ],
                }
            ],
        },
        GRANT: {"scope": TABLE, "principal_type": "ServicePrincipal"},
    }
    unknown = {address: {} for address in values}
    expressions = {address: {} for address in values}
    for dst, field, src, key in (
        (GRANT, "role_definition_id", ROLE, "role_definition_resource_id"),
        (GRANT, "principal_id", SP, "object_id"),
        (SP, "client_id", APP, "client_id"),
    ):
        expressions[dst][field] = {"references": [f"{src}.{key}", src]}
        if renew:
            values[dst][field] = values[src][key] = f"example-{key}"
        else:
            unknown[dst][field] = unknown[src][key] = True
    changes = {
        address: {
            "actions": ["no-op" if renew else "create"],
            "after": v,
            "after_unknown": unknown[address],
        }
        for address, v in values.items()
    }
    changes['azuread_application_certificate.gateway["next"]'] = {
        "actions": ["create"],
        "after": {},
    }
    plan = {
        "complete": True,
        "variables": {"spending_table_id": {"value": TABLE}, "name": {"value": "example"}},
        "resource_changes": [{"address": k, "change": v} for k, v in changes.items()],
        "configuration": {
            "root_module": {
                "resources": [{"address": k, "expressions": v} for k, v in expressions.items()]
            }
        },
    }
    return plan, changes, expressions


@pytest.mark.parametrize("renew", [False, True])
def test_one_table_on_create_and_renewal(renew):
    plan, changes, _ = identity_plan(renew)
    assert guard.check(plan, "gateway-identity") == (1 if renew else 5)
    changes[ROLE]["after"]["permissions"][0]["data_actions"].append(ENTITY + "delete")
    with pytest.raises(ValueError):
        guard.check(plan, "gateway-identity")


@pytest.mark.parametrize(
    "case",
    [
        "wildcard",
        "management",
        "extra_block",
        "unknown_rights",
        "missing_right",
        "group",
        "account",
        "other_table",
        "other_role",
        "other_principal",
        "other_app",
        "built_in",
        "unresolved",
        "substitution",
        "missing_definition",
        "update",
        "replace",
    ],
)
def test_reject_unreviewed_access(case):
    plan, changes, expressions = identity_plan(renew=case == "substitution")
    role, grant = changes[ROLE]["after"], changes[GRANT]["after"]
    rights = role["permissions"][0]
    match case:
        case "wildcard":
            rights["data_actions"].append(ENTITY + "*")
        case "management":
            rights["actions"].append(
                "Microsoft.Storage/storageAccounts/tableServices/tables/delete"
            )
        case "extra_block":
            role["permissions"].append({"actions": ["*"]})
        case "unknown_rights":
            changes[ROLE]["after_unknown"]["permissions"] = [{"data_actions": [True]}]
        case "missing_right":
            rights["data_actions"].pop()
        case "group":
            role["assignable_scopes"].append("/subscriptions/example")
        case "account":
            grant["scope"] = TABLE.split("/tableServices/")[0]
        case "other_table":
            grant["scope"] = TABLE + "2"
        case "other_role":
            expressions[GRANT]["role_definition_id"]["references"] = ["var.role"]
        case "other_principal":
            expressions[GRANT]["principal_id"]["references"] = ["var.principal"]
        case "other_app":
            expressions[SP]["client_id"]["references"] = ["var.client"]
        case "built_in":
            grant["role_definition_name"] = "Storage Table Data Contributor"
        case "unresolved":
            changes[ROLE]["after_unknown"].clear()
        case "substitution":
            grant["principal_id"] = "someone-else"
        case "missing_definition":
            plan["resource_changes"] = [r for r in plan["resource_changes"] if r["address"] != ROLE]
        case "update":
            changes[ROLE]["actions"] = ["update"]
        case "replace":
            changes[GRANT]["actions"] = ["delete", "create"]
        case _:
            pytest.fail("Missing negative test setup")
    with pytest.raises(ValueError):
        guard.check(plan, "gateway-identity")


@pytest.mark.anyio
async def test_batched_insert_and_versioned_update():
    client = SimpleNamespace(submit_transaction=AsyncMock())
    store = TableStore(client)
    writes = [Write("new", {"status": "ready"}), Write("counter", {"total": "1"}, "v1")]
    await store.commit("app", writes)
    (operations,) = client.submit_transaction.await_args.args
    assert [op[0] for op in operations] == ["create", "update"]
    assert operations[1][2] == {
        "mode": UpdateMode.REPLACE,
        "etag": "v1",
        "match_condition": MatchConditions.IfNotModified,
    }
    stale = TableTransactionError(message="version mismatch")
    stale.status_code = 412
    client.submit_transaction.side_effect = stale
    with pytest.raises(Conflict):
        await store.commit("app", writes)
    assert client.submit_transaction.await_count == 2


def saved_plans():
    normal, changes, _ = identity_plan(renew=True)
    normal.update(
        terraform_version="example",
        complete=True,
        applyable=False,
        errored=False,
        resource_drift=[],
        prior_state={"serial": 1},
    )
    normal["variables"]["certificates"] = {"value": {"next": {}}}
    for address, fields in (
        (APP, ("owners", "identifier_uris", "group_membership_claims")),
        (SP, ("owners", "alternative_names", "notification_email_addresses")),
        (ROLE, ("not_actions", "not_data_actions")),
    ):
        after = changes[address]["after"]
        before = deepcopy(after)
        for obj, empty in ((before, None), (after, [])):
            target = obj["permissions"][0] if address == ROLE else obj
            target.update({k: empty for k in fields})
        normal["resource_drift"].append(
            {
                "address": address,
                "mode": "managed",
                "change": {"actions": ["update"], "before": before, "after": deepcopy(after)},
            }
        )
    for entry in normal["resource_changes"]:
        change = entry["change"]
        entry["mode"] = "managed"
        change.update(actions=["no-op"], before=deepcopy(change["after"]))
    refresh = deepcopy(normal)
    refresh.pop("resource_changes")
    refresh["applyable"] = True
    return normal, refresh


def test_review_empty_lists_keeps_deployment_blocked():
    normal, refresh = saved_plans()
    original = deepcopy(normal)
    review_refresh.review(normal, refresh)
    assert normal == original
    with pytest.raises(ValueError):
        guard.check(normal, "gateway-identity")
    # A subsequent clean plan is still required before a real change.
    assert guard.check(dict(normal, resource_drift=[]), "gateway-identity") == 0


@pytest.mark.parametrize(
    "case",
    [
        "owner_added",
        "owner_removed",
        "unexpected_field",
        "empty_reversed",
        "role_changed",
        "another_table",
        "unknown",
        "replacement",
        "moved",
        "output_change",
        "different_state",
        "different_inputs",
        "different_drift",
        "action",
        "failed_check",
        "deferred",
        "incomplete",
        "ordinary_plan",
    ],
)
def test_stop_unrelated_refresh(case):
    normal, refresh = saved_plans()
    application, principal, role = refresh["resource_drift"]
    match case:
        case "owner_added":
            application["change"]["after"]["owners"] = ["other"]
        case "owner_removed":
            principal["change"]["before"]["owners"] = ["previous"]
        case "unexpected_field":
            application["change"]["before"]["other"] = None
            application["change"]["after"]["other"] = []
        case "empty_reversed":
            principal["change"]["before"]["owners"] = []
            principal["change"]["after"]["owners"] = None
        case "role_changed":
            role["change"]["after"]["permissions"][0]["data_actions"].append(ENTITY + "delete")
        case "another_table":
            grant = next(r["change"] for r in normal["resource_changes"] if r["address"] == GRANT)
            grant["before"]["scope"] = grant["after"]["scope"] = TABLE + "2"
        case "unknown":
            role["change"]["after_unknown"] = {"permissions": [True]}
        case "replacement":
            normal["resource_changes"][-1]["change"]["actions"] = ["delete", "create"]
        case "moved":
            application["previous_address"] = "azuread_application.other"
        case "output_change":
            refresh["output_changes"] = {"name": {"actions": ["update"]}}
        case "different_state":
            refresh["prior_state"]["serial"] += 1
        case "different_inputs":
            refresh["variables"]["name"]["value"] = "other"
        case "different_drift":
            refresh["resource_drift"].pop()
        case "action":
            refresh["action_invocations"] = [{}]
        case "failed_check":
            normal["checks"] = [{"status": "fail"}]
        case "deferred":
            refresh["deferred_changes"] = [{}]
        case "incomplete":
            refresh["complete"] = False
        case "ordinary_plan":
            refresh = deepcopy(normal)
        case _:
            pytest.fail("Missing negative test setup")
    with pytest.raises(ValueError):
        review_refresh.review(normal, refresh)
