"""Compare saved gateway plans for a separate state review. Never apply a plan."""

import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard

# Only the observed unset -> empty-list direction is eligible for review.
FIELDS = {
    guard.APP: {"owners", "identifier_uris", "group_membership_claims"},
    guard.PRINCIPAL: {"owners", "alternative_names", "notification_email_addresses"},
    guard.ROLE: {"not_actions", "not_data_actions"},
}


def require(condition):
    if not condition:
        raise ValueError("Unexpected identity plan")


def rows(items, action):
    result = {}
    for item in items:
        address, change = item["address"], item["change"]
        require(
            address not in result
            and item["mode"] == "managed"
            and not item.get("previous_address")
            and not item.get("deposed")
            and not change.get("importing")
            and change["actions"] == [action]
            and not guard.any_unknown(change.get("after_unknown", {}))
        )
        result[address] = change
    return result


def empty_fields(address, before, after):
    """Reconstruct the expected result without changing either plan."""
    require(address in FIELDS)
    if address == guard.ROLE:
        require(len(before["permissions"]) == len(after["permissions"]) == 1)
        require(dict(before, permissions=after["permissions"]) == after)
        before, after = before["permissions"][0], after["permissions"][0]
    expected = before.copy()
    for key in FIELDS[address]:
        if key in before and before[key] is None and after.get(key) == []:
            expected[key] = []
    require(expected != before and expected == after)


def inspect(plan):
    require(
        plan.get("complete") is True
        and plan.get("errored") is False
        and not plan.get("deferred_changes")
        and not plan.get("action_invocations")
        and all(check["status"] == "pass" for check in plan.get("checks", []))
    )
    for output in plan.get("output_changes", {}).values():
        require(
            output["actions"] == ["no-op"]
            and output["before"] == output["after"]
            and not guard.any_unknown(output.get("after_unknown"))
        )
    drift = rows(plan["resource_drift"], "update")
    require(drift)
    for address, change in drift.items():
        empty_fields(address, change["before"], change["after"])
    return drift


def diagnose(normal):
    drift = inspect(normal)
    current = rows(normal["resource_changes"], "no-op")
    require(normal["applyable"] is False)
    require(all(c["before"] == c["after"] for c in current.values()))
    require(all(current[k]["after"] == v["after"] for k, v in drift.items()))
    guard.check_spending_access(normal)
    certs = normal["variables"]["certificates"]["value"]
    require(certs and all(re.fullmatch("[a-z0-9-]+", key) for key in certs))
    expected = {guard.APP, guard.PRINCIPAL, guard.ROLE, guard.GRANT}
    expected.update(f'azuread_application_certificate.gateway["{key}"]' for key in certs)
    require(set(current) == expected)
    return drift


def review(normal, refresh):
    normal_drift = diagnose(normal)
    refresh_drift = inspect(refresh)
    # A refresh-only plan has no planned resource actions. Compare the full
    # refreshed resources, including the unchanged certificate and assignment.
    require(refresh["applyable"] is True and not refresh.get("resource_changes"))
    for key in ("terraform_version", "variables", "configuration", "prior_state"):
        require(normal[key] == refresh[key])
    require(normal_drift == refresh_drift)


def load(path):
    raw = subprocess.check_output(
        ["terraform", "-chdir=gateway-identity", "show", "-json", path],
        stderr=subprocess.DEVNULL,
    )
    return json.loads(raw)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 2:
            diagnose(load(sys.argv[1]))
            print("Only unset fields became empty lists. A separate refresh review is required.")
        elif len(sys.argv) == 3:
            review(load(sys.argv[1]), load(sys.argv[2]))
            print("Empty-list differences match. State update requires separate owner approval.")
        else:
            sys.exit("Usage: review_refresh.py NORMAL_PLAN [REFRESH_PLAN]")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, LookupError, AttributeError):
        sys.exit("STOP. Cannot confirm an empty-list-only difference. No state update approved.")
