"""Prepare private inputs without importing Azure credentials or writing cloud resources."""

import json
import re
import subprocess
import uuid

from authority import issue, pair, private, save
from origin import hostname

ENV_KEYS = frozenset(
    """
ANTHROPIC_WIF_AUDIENCE ANTHROPIC_FEDERATION_RULE_ID ANTHROPIC_ORGANIZATION_ID
ANTHROPIC_SERVICE_ACCOUNT_ID ANTHROPIC_WORKSPACE_ID ANTHROPIC_MODEL
OPENAI_WIF_AUDIENCE OPENAI_IDENTITY_PROVIDER_ID OPENAI_SERVICE_ACCOUNT_ID OPENAI_MODEL
SPEND_STORAGE_ACCOUNT SPEND_TABLE GATEWAY_APPS INSTALL_DAY_USD INSTALL_MONTH_USD
APP_DAY_USD PROVIDER_MONTH_USD NEW_INSTALLS_PER_DAY GATEWAY_TESTER GATEWAY_MODELS
GOOGLE_PROJECT_ID GOOGLE_WIF_AUDIENCE GOOGLE_WIF_PROVIDER GOOGLE_SERVICE_ACCOUNT
DRILL_SPEECH_APP DRILL_SPEECH_LIMIT DRILL_SPEECH_PROJECT DRILL_SPEECH_ACCOUNT
DRILL_SPEECH_PROVIDER DRILL_SPEECH_AUDIENCE MAX_BODY_BYTES MAX_OUTPUT_TOKENS
""".split()
)


def capture(*args):
    return json.loads(
        subprocess.check_output(args, timeout=60, stderr=subprocess.DEVNULL)
    )


def prepare(root, repo, host):
    # Bootstrap once. Rebuilds use the saved profile, even after the container goes away.
    hostname(host)
    settings = json.loads((repo / "settings.json").read_text())
    account = capture("az", "account", "show", "-o", "json")
    if (account["id"], account["tenantId"]) != (
        settings["subscription_id"],
        settings["tenant_id"],
    ):
        raise ValueError("Check the Azure subscription")
    suffix = "ai-gateway-" + settings["environment"] + "-" + settings["location"]
    group = f"/subscriptions/{account['id']}/resourceGroups/rg-{suffix}"
    url = (
        "https://management.azure.com"
        + group
        + "/providers/Microsoft.App/containerApps/ca-"
    )
    app = capture(
        "az",
        "rest",
        "--method",
        "get",
        "--url",
        url + suffix + "?api-version=2026-07-01",
    )
    containers = app["properties"]["template"]["containers"]
    (container,) = [item for item in containers if item["name"] == "gateway"]
    env = {
        item["name"]: item["value"]
        for item in container["env"]
        if item["name"] in ENV_KEYS
    }
    if any(x["name"] == "FOUNDRY_ENDPOINT" for x in container["env"]):
        raise ValueError(
            "Foundry enabled since review. Revisit its scoped permissions first."
        )
    apps = json.loads(env["GATEWAY_APPS"])
    for entry in apps.values():
        entry.pop("trace_experiment", None)
    env["GATEWAY_APPS"] = json.dumps(apps)
    table = env["SPEND_TABLE"]
    if not re.fullmatch("[A-Za-z][A-Za-z0-9]+", table):
        raise ValueError("Expected one table")
    scope = (
        group
        + "/providers/Microsoft.Storage/storageAccounts/"
        + env["SPEND_STORAGE_ACCOUNT"]
    )
    data = dict(
        name=suffix + "-local",
        spending_table_id=scope + "/tableServices/default/tables/" + table,
    )
    save(
        root / "profile.json",
        json.dumps(dict(host=host, tenant=account["tenantId"], env=env)).encode(),
    )
    save(root / "identity.tfvars.json", json.dumps(data).encode())
    renew(root)


def chosen(text):
    """The models in ai-gateway/models.auto.tfvars, which is plain enough to read without Terraform.

    Anything it cannot read stops it. A line passed over here would still count in Azure.
    """
    text = "\n".join(re.sub("(#|//).*", "", line) for line in text.splitlines())
    name = r'"[a-z0-9][a-z0-9./-]*"'
    feature = rf'(?:"[a-z0-9-]+"|[a-z][a-z0-9-]*)\s*[=:]\s*{name}'
    whole = re.fullmatch(
        rf"""\s*models\s*=\s*\{{
        \s*default\s*=\s*({name})\s*
        choices\s*=\s*\[((?:\s*{name}\s*,?)*)\s*\]\s*
        by_feature\s*=\s*\{{((?:\s*{feature}\s*,?)*)\s*\}}\s*\}}\s*""",
        text,
        re.VERBOSE,
    )
    if not whole:
        raise ValueError("models.auto.tfvars is not in the form this reads")
    default, choices, features = whole.groups()
    return dict(
        default=default.strip('"'),
        choices=re.findall(r'"([^"]+)"', choices),
        by_feature=dict(re.findall(r'"?([a-z0-9-]+)"?\s*[=:]\s*"([^"]+)"', features)),
    )


def renew(root):
    path = root / "identity.tfvars.json"
    data = json.loads(private(path).read_bytes())
    name = str(uuid.uuid4())
    folder = root / "certificates" / name
    issue(folder)
    certificate, _ = pair(folder)
    data.setdefault("certificates", {})[name] = {
        "pem": (folder / "public.pem").read_text(),
        "expires": certificate.not_valid_after_utc.isoformat().replace("+00:00", "Z"),
    }
    save(path, json.dumps(data).encode(), replace=True)
    save(root / "candidate", name.encode(), replace=True)


def bind(root, repo):
    # Run after reviewing and applying the identity-only plan. Old keys remain available.
    data = json.loads(private(root / "identity.tfvars.json").read_bytes())
    state = capture(
        "terraform", "-chdir=" + str(repo / "gateway-identity"), "output", "-json"
    )
    client = str(uuid.UUID(state["client_id"]["value"]))
    obj = str(uuid.UUID(state["object_id"]["value"]))
    profile = json.loads(private(root / "profile.json").read_bytes())
    if profile.get("client", client) != client:
        raise ValueError("Identity changed")
    key = str(uuid.UUID(private(root / "candidate").read_text()))
    pair(root / "certificates" / key, margin=30)
    if key not in state["certificate_names"]["value"]:
        raise ValueError("Apply the reviewed public certificate first")
    if "active" in profile and profile["active"] != key:
        profile["previous"] = profile["active"]
    profile.update(client=client, active=key)
    save(root / "profile.json", json.dumps(profile).encode(), replace=True)
    save(
        root / "google.tfvars.json",
        json.dumps(
            {"gateway_application": dict(name=data["name"], object_id=obj)}
        ).encode(),
        replace=True,
    )


def revert_certificate(root):
    path = root / "profile.json"
    profile = json.loads(private(path).read_bytes())
    pair(root / "certificates" / str(uuid.UUID(profile["previous"])))
    profile["active"], profile["previous"] = profile["previous"], profile["active"]
    save(path, json.dumps(profile).encode(), replace=True)
