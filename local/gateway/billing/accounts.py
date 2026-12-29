"""Optional, owner-pinned billing metadata. Never expose CLI output or IDs to the client."""

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

ARM = "https://management.azure.com"


def command(*args):
    env = {
        key: os.environ[key]
        for key in ("HOME", "PATH", "LANG", "TMPDIR")
        if key in os.environ
    }
    env.update(
        AZURE_CORE_COLLECT_TELEMETRY="no",
        AZURE_EXTENSION_USE_DYNAMIC_INSTALL="no",
        CLOUDSDK_CORE_DISABLE_PROMPTS="1",
        CLOUDSDK_CORE_DISABLE_USAGE_REPORTING="true",
    )
    proc = subprocess.run(
        args,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout, parse_float=Decimal)


def azure(config):
    sub, tenant = str(UUID(config["subscription"])), str(UUID(config["tenant"]))
    current = command("az", "account", "show", "--only-show-errors", "-o", "json")
    if (current["id"], current["tenantId"]) != (sub, tenant):
        raise ValueError

    def get(path):
        return command(
            "az",
            "rest",
            "--method",
            "get",
            "--url",
            ARM + path,
            "--only-show-errors",
            "-o",
            "json",
        )["properties"]

    props = get(
        f"/subscriptions/{sub}/providers/Microsoft.Billing/billingProperty/default?api-version=2024-04-01"
    )
    profile = props["billingProfileId"]
    if (
        props["billingAccountAgreementType"] != "MicrosoftCustomerAgreement"
        or profile != config["profile"]
        or not re.fullmatch(
            r"/providers/Microsoft\.Billing/billingAccounts/[A-Za-z0-9:_.-]+/billingProfiles/[A-Za-z0-9_-]+",
            profile,
            re.I,
        )
    ):
        raise ValueError
    result = get(
        profile
        + "/providers/Microsoft.Consumption/credits/balanceSummary?api-version=2026-06-01"
    )
    balance = result["balanceSummary"]["currentBalance"]
    value = balance["value"]
    if (
        type(value) not in (Decimal, int)
        or not Decimal(value).is_finite()
        or not re.fullmatch("[A-Z]{3}", balance["currency"])
        or type(result["isEstimatedBalance"]) is not bool
    ):
        raise ValueError
    return {
        "status": "read",
        "currency": balance["currency"],
        "balance": str(value),
        "estimated": result["isEstimatedBalance"],
        "source": "Azure billing profile",
        "model_eligibility": "unknown",
        "expires": None,
    }


def google(config):
    project, account = config["project"], config["account"]
    if not re.fullmatch("[a-z][a-z0-9-]{4,28}[a-z0-9]", project) or not re.fullmatch(
        "[0-9A-Z]{6}-[0-9A-Z]{6}-[0-9A-Z]{6}", account
    ):
        raise ValueError
    data = command(
        "gcloud", "billing", "projects", "describe", project, "--format=json", "--quiet"
    )
    if (
        data["billingAccountName"] != "billingAccounts/" + account
        or data["projectId"] != project
        or type(data["billingEnabled"]) is not bool
    ):
        raise ValueError
    return {
        "status": "read",
        "billing_enabled": data["billingEnabled"],
        "balance": None,
        "source": "Google project billing link",
        "credits": "check dashboard grants",
    }


def check(config):
    result = {}
    for name, reader in (("azure", azure), ("google", google)):
        if name not in config:
            result[name] = {"status": "not configured"}
            continue
        try:
            result[name] = reader(config[name])
        except (
            OSError,
            TypeError,
            ValueError,
            KeyError,
            AttributeError,
            subprocess.SubprocessError,
        ):
            result[name] = {"status": "unavailable; check sign-in, scope and access"}
    result["checked_utc"] = datetime.now(UTC).isoformat()
    return result
