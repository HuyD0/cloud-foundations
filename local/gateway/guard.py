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
            if address in (
                "azuread_application.gateway",
                "azuread_service_principal.gateway",
            ):
                continue
            if re.fullmatch(
                r'azuread_application_certificate\.gateway\["[a-z0-9-]+"\]', address
            ):
                continue
            if (
                address == "azurerm_role_assignment.spend"
                and after["scope"] == plan["variables"]["spending_table_id"]["value"]
                and after["role_definition_name"] == "Storage Table Data Contributor"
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
