"""Check a *saved* identity or Google plan. Never log plan contents or apply it."""

import json
import re
import subprocess
import sys

PROVIDER = "google_iam_workload_identity_pool_provider.azure[0]"
MEMBERS = {
    "google_service_account_iam_member.gateway_app[0]": 'google_service_account.azure["ai-gateway"]',
    "google_service_account_iam_member.speech_gateway_app[0]": "google_service_account.speech[0]",
}

ROLE = "azurerm_role_definition.rows"
GRANT = "azurerm_role_assignment.spend"
PRINCIPAL = "azuread_service_principal.gateway"
APP = "azuread_application.gateway"
ROW_ACTIONS = {
    "Microsoft.Storage/storageAccounts/tableServices/tables/entities/" + operation
    for operation in ("read", "add/action", "update/action", "write")
}


def check_spending_access(plan):
    """Check both ends of the grant, including unchanged access during renewal."""
    table = plan["variables"]["spending_table_id"]["value"]
    match = re.fullmatch(
        r"(/subscriptions/[^/]+/resourceGroups/[^/]+)/providers/Microsoft\.Storage/"
        r"storageAccounts/[a-z0-9]+/tableServices/default/tables/[A-Za-z0-9]+",
        table,
        re.IGNORECASE,
    )
    if not match:
        raise ValueError("Expected a single table")
    group = match[1]
    changes = {r["address"]: r["change"] for r in plan["resource_changes"]}
    if not {ROLE, GRANT, PRINCIPAL, APP} <= changes.keys():
        raise ValueError("Incomplete spending grant")
    role = changes[ROLE]["after"]
    grant = changes[GRANT]["after"]
    unknown = changes[ROLE].get("after_unknown", {})
    if (
        not role
        or not grant
        or role["name"] != plan["variables"]["name"]["value"] + "-spending-records"
        or role["scope"] != group
        or role["assignable_scopes"] != [group]
        or len(role["permissions"]) != 1
        or any(
            any_unknown(unknown.get(k))
            for k in ("permissions", "scope", "assignable_scopes", "name")
        )
        or grant["scope"] != table
        or grant["principal_type"] != "ServicePrincipal"
        or grant.get("role_definition_name") not in (None, role["name"])
    ):
        raise ValueError("Unexpected spending scope or role")
    rights = role["permissions"][0]
    if (
        rights.get("actions")
        or rights.get("not_actions")
        or rights.get("not_data_actions")
        or set(rights["data_actions"]) != ROW_ACTIONS
    ):
        raise ValueError("Unexpected spending permissions")

    # Terraform leaves the IDs unknown during creation. Check the references
    # in the saved configuration, then compare actual IDs on later plans.
    resources = plan["configuration"]["root_module"]["resources"]
    expressions = {r["address"]: r.get("expressions", {}) for r in resources}
    if "role_definition_name" in expressions[GRANT]:
        raise ValueError("Role must be bound by ID")
    for dst, field, src, key in (
        (GRANT, "role_definition_id", ROLE, "role_definition_resource_id"),
        (GRANT, "principal_id", PRINCIPAL, "object_id"),
        (PRINCIPAL, "client_id", APP, "client_id"),
    ):
        refs = expressions[dst].get(field, {}).get("references", [])
        if set(refs) != {f"{src}.{key}", src}:
            raise ValueError("Unexpected grant reference")
        target, source = changes[dst], changes[src]
        value = (target["after"] or {}).get(field)
        if target.get("after_unknown", {}).get(field):
            if (
                value is not None
                or source["actions"] != ["create"]
                or not source.get("after_unknown", {}).get(key)
            ):
                raise ValueError("Unexpected unresolved grant")
        elif not value or value != (source["after"] or {}).get(key):
            raise ValueError("Grant does not match its source")


def check(plan, folder):
    if (
        folder not in ("gateway-identity", "gcp")
        or plan.get("errored")
        or not plan.get("complete")
        or plan.get("resource_drift")
        or plan.get("deferred_changes")
        or plan.get("action_invocations")
    ):
        raise ValueError("Incomplete or drifting state")
    if folder == "gateway-identity":
        check_spending_access(plan)
    changes = plan["resource_changes"]
    existing = {r["address"]: r["change"].get("before") for r in changes}
    count = 0
    for r in changes:
        address, change = r["address"], r["change"]
        actions = change["actions"]
        if r.get("previous_address") or change.get("importing"):
            raise ValueError("State move or import")
        if actions == ["no-op"] or (actions == ["read"] and r["mode"] == "data"):
            continue
        count += 1
        before, after = change.get("before"), change.get("after")
        create = actions == ["create"] and before is None
        if folder == "gateway-identity" and create:
            if address in (APP, PRINCIPAL, ROLE, GRANT):
                continue
            if re.fullmatch(
                r'azuread_application_certificate\.gateway\["[a-z0-9-]+"\]', address
            ):
                continue
        if folder == "gcp":
            subject = plan["variables"]["gateway_application"]["value"]["object_id"]
            if not re.fullmatch("[a-f0-9-]{36}", subject):
                raise ValueError("Invalid subject")
            if create and address in MEMBERS:
                pool = existing["google_iam_workload_identity_pool.azure[0]"]["name"]
                if (
                    after["role"] == "roles/iam.workloadIdentityUser"
                    and after["service_account_id"]
                    == existing[MEMBERS[address]]["name"]
                    and after["member"]
                    == f"principal://iam.googleapis.com/{pool}/subject/{subject}"
                ):
                    continue
            if actions == ["update"] and address == PROVIDER:
                original = before["attribute_condition"]
                wanted = original[:-1] + f", '{subject}']"
                if (
                    re.fullmatch(
                        r"assertion.sub in \['[a-f0-9-]+'(, '[a-f0-9-]+')*\]", original
                    )
                    and subject not in original
                    and after == dict(before, attribute_condition=wanted)
                    and not any_unknown(change.get("after_unknown", {}))
                ):
                    continue
        raise ValueError("Outside the approved shape")
    return count


def any_unknown(value):
    if isinstance(value, dict):
        return any(map(any_unknown, value.values()))
    if isinstance(value, list):
        return any(map(any_unknown, value))
    return bool(value)


if __name__ == "__main__":
    try:
        folder, source = sys.argv[1:]
        if folder not in ("gateway-identity", "gcp"):
            raise ValueError
        raw = subprocess.check_output(
            ["terraform", "-chdir=" + folder, "show", "-json", source],
            stderr=subprocess.DEVNULL,
        )
        print(
            check(json.loads(raw), folder),
            "permitted changes. Owner review still required.",
        )
    except Exception:
        sys.exit("STOP. Plan unavailable, incomplete, or outside this migration.")
