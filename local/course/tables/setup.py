"""Owner-run first provisioning for isolated web storage. No cluster or learner access."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile

REPO = Path(__file__).resolve().parents[3]


class Target:
    def __init__(self, tier):
        if tier not in ("alpha", "beta"):
            raise ValueError("Unknown storage tier.")
        self.tier = tier
        self.stack = REPO / ("course-tables" if tier == "alpha" else "course-beta-tables")
        self.root = Path.home() / "Library/Application Support" / f"course-{tier}-tables"
        self.key = self.root / "identity.pem"
        self.public = self.root / "public.tfvars.json"
        self.plan = self.root / "create.tfplan"
        self.client = self.root / "client.json"


ALPHA = Target("alpha")
BETA = Target("beta")
ROOT = ALPHA.root
KEY = ROOT / "identity.pem"
CLIENT = ROOT / "client.json"
TABLES = ("docs", "events", "board", "lessons", "summaries")


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def private(path):
    info = path.lstat()
    require(not path.is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "Keep inputs private to the operator.")
    return path


def run(*args):
    result = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL)
    require(result.returncode == 0,
            f"{Path(args[0]).name} failed. Inspect the private state before retrying.")
    return result.stdout


def write_once(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(content)


def keys(target):
    require(not any(p.exists() or p.is_symlink() for p in (target.key, target.public, target.plan, target.client)),
            "Existing setup. Never replace credentials during first setup.")
    with tempfile.TemporaryDirectory(dir=target.root) as tmp:
        key, cert = Path(tmp) / "key", Path(tmp) / "public"
        run("openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-sha256",
            "-days", "365", "-subj", f"/CN=course-{target.tier}", "-keyout", key, "-out", cert)
        expiry = run("openssl", "x509", "-in", cert, "-noout", "-enddate").decode()
        seconds = ssl.cert_time_to_seconds(expiry.strip().split("=", 1)[1])
        end = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
        value = {"pem": cert.read_text(), "expires": end.strftime("%Y-%m-%dT%H:%M:%SZ")}
        write_once(target.key, private(key).read_bytes() + cert.read_bytes())
        write_once(target.public, json.dumps({"certificates": {"first": value}}).encode())
    print("Private storage certificate ready. Only the public part goes to Terraform.")


def expected(settings, target=ALPHA):
    prefix = f"course-{target.tier}-tables-" + settings["environment"] + "-" + settings["location_short"]
    account = ("stca" if target is ALPHA else "stcb") + hashlib.sha256((settings["subscription_id"] + "/" + prefix).encode()).hexdigest()[:20]
    return prefix, account


def audit(plan, settings, public, target=ALPHA):
    require(target in (ALPHA, BETA), "Unknown scope.")
    tier = target.tier
    names = {f"azurerm_resource_group.{tier}", "azapi_resource.account", f"azuread_application.{tier}",
             f"azuread_service_principal.{tier}", 'azuread_application_certificate.role["first"]',
             "azurerm_role_definition.rows"}
    for kind in ("azapi_resource.table", "azurerm_role_assignment.table"):
        names.update(f'{kind}["{t}"]' for t in TABLES)
    changes = plan.get("resource_changes", [])
    require(plan.get("applyable") and not any(plan.get(k) for k in
            ("resource_drift", "errored", "deferred_changes")) and len(changes) == len(names)
            and {r["address"] for r in changes} == names and
            all(r["change"]["actions"] == ["create"] for r in changes),
            "Require only the sixteen new isolated resources.")
    rows = {r["address"]: r["change"]["after"] for r in changes}
    prefix, account = expected(settings, target)
    rg = rows[f"azurerm_resource_group.{tier}"]
    storage = rows["azapi_resource.account"]
    body = storage["body"]
    props = body["properties"]
    app = rows[f"azuread_application.{tier}"]
    cert = rows['azuread_application_certificate.role["first"]']
    require(rg["name"] == "rg-" + prefix and rg["location"] == settings["location"]
            and storage["name"] == account and body["sku"]["name"] == "Standard_LRS"
            and props["allowSharedKeyAccess"] is False and props["allowBlobPublicAccess"] is False
            and props["supportsHttpsTrafficOnly"] and props["minimumTlsVersion"] == "TLS1_2"
            and app["sign_in_audience"] == "AzureADMyOrg" and app["display_name"] == prefix
            and not app.get("required_resource_access") and cert["value"].strip() == public.strip()
            and "PRIVATE KEY" not in json.dumps(plan), "Unexpected account, app or certificate.")
    perms, = rows["azurerm_role_definition.rows"]["permissions"]
    base = "Microsoft.Storage/storageAccounts/tableServices/tables/entities/"
    require(not perms["actions"] and set(perms["data_actions"]) == {
        base + op for op in ("read", "write", "delete", "add/action", "update/action")
    }, "Unexpected permissions.")
    definitions = {r["address"]: r for r in plan["configuration"]["root_module"]["resources"]}
    refs = definitions["azurerm_role_assignment.table"]["expressions"]
    require(set(refs["scope"]["references"]) == {"azapi_resource.table", "each.key"}
            and f"azuread_service_principal.{tier}.object_id" in refs["principal_id"]["references"]
            and "azurerm_role_definition.rows.role_definition_resource_id" in refs["role_definition_id"]["references"],
            "The assignment must target only its own table and matching principal.")
    for table in TABLES:
        require(rows[f'azapi_resource.table["{table}"]']["name"] == "drill" + table,
                "Unexpected table.")
    print(f"16 additions only. Separate {tier} account, five tables, certificate login and row permissions.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["keys", "plan", "apply", "configure"])
    parser.add_argument("--beta", action="store_true", help="Separate Beta state and sign-in")
    args = parser.parse_args()
    action = args.action
    target = BETA if args.beta else ALPHA

    def tf(*arguments):
        return run("terraform", "-chdir=" + str(target.stack), *arguments)

    os.umask(0o077)
    require(not os.getenv("GITHUB_ACTIONS") and not any(k.startswith(
        ("TF_CLI_ARGS", "TF_LOG", "TF_WORKSPACE", "TF_DATA_DIR")) for k in os.environ),
        "Use the trusted operator account without Terraform overrides.")
    target.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(target.root)
    if action == "keys":
        return keys(target)
    settings = json.loads((REPO / "settings.json").read_bytes())
    login = json.loads(run("az", "account", "show", "--only-show-errors", "-o", "json"))
    require(login["tenantId"] == settings["tenant_id"] and login["id"] == settings["subscription_id"],
            "Check the signed-in directory and subscription.")
    run("openssl", "x509", "-in", private(target.key), "-noout", "-checkend", "2592000")
    require(run("openssl", "pkey", "-in", target.key, "-pubout") ==
            run("openssl", "x509", "-in", target.key, "-noout", "-pubkey"), "Key mismatch.")
    pub = run("openssl", "x509", "-in", target.key, "-outform", "PEM").decode()
    if action == "plan":
        require(not target.plan.exists() and not target.plan.is_symlink(), "Review the existing private plan.")
        backend = json.loads((REPO / "backend.json").read_bytes())
        require(backend.get("use_azuread_auth") is True and set(backend) ==
                {"resource_group_name", "storage_account_name", "use_azuread_auth"}, "Unexpected backend.")
        tf("init", "-input=false", "-lockfile=readonly", "-backend-config=../backend.json")
        tf("plan", "-input=false", "-lock-timeout=0s", "-var-file=" + str(private(target.public)),
           "-out=" + str(target.plan))
    if action != "configure":
        audit(json.loads(tf("show", "-json", str(private(target.plan)))), settings, pub, target)
        if action != "apply":
            return
        tf("apply", "-input=false", "-lock-timeout=0s", str(target.plan))
        target.plan.unlink()
    config = json.loads(tf("output", "-json", "client_settings"))
    require(config["account"] == expected(settings, target)[1] and config["tenant"] == settings["tenant_id"],
            "Unexpected storage target.")
    if target.client.exists():
        require(json.loads(private(target.client).read_bytes()) == config, "Different existing settings.")
    else:
        write_once(target.client, json.dumps(config).encode())
    print("Private storage settings prepared. No cluster change.")


if __name__ == "__main__":
    main()
