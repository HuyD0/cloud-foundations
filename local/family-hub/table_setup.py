"""Provision only the isolated Table Storage stack. No data transfer or service restart."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile

from control import ROOT, private, save

REPO = Path(__file__).resolve().parents[2]
STACK = REPO / "family-tables"
ROLES = ("shopping", "identity")
PARAMS = ROOT / "table-public.tfvars.json"
CONFIG = ROOT / "tables.json"
PLAN = ROOT / "tables.tfplan"


def require(ok, text):
    if not ok:
        raise SystemExit(text)


def run(*argv):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, check=False)
    if p.returncode:
        # No SDK diagnostics, raw paths, tokens, settings or plan text reach the terminal.
        categories = ("already exists", "authorizationfailed", "insufficient privileges",
                      "authentication", "please run", "not authorized", "not registered",
                      "not found", "forbidden", "timeout", "invalid", "unsupported",
                      "permission", "no such file", "state lock", "expired", "conflict")
        err = (p.stderr + p.stdout).decode(errors="replace").lower()
        print("Failed", Path(argv[0]).name, [v for v in categories if v in err], file=sys.stderr)
        raise SystemExit("Check the private setup. Never retry an uncertain apply blindly.")
    return p.stdout


def keys():
    paths = [ROOT / (role + ".pem") for role in ROLES]
    require(not any(p.exists() or p.is_symlink() for p in paths + [PARAMS, CONFIG, PLAN]),
            "Reusing or replacing keys is not part of first setup.")
    certs = {}
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        tmp = Path(folder)
        for role in ROLES:
            key = tmp / (role + ".key")
            crt = tmp / (role + ".crt")
            run("openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes",
                "-sha256", "-days", "365", "-subj", "/CN=hub-" + role,
                "-keyout", key, "-out", crt)
            expiry = run("openssl", "x509", "-enddate", "-noout", "-in", crt)
            seconds = ssl.cert_time_to_seconds(expiry.decode().strip().split("=", 1)[1])
            expires = dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            certs[role] = dict(role=role, pem=crt.read_text(), expires=expires)
            (tmp / (role + ".pem")).write_bytes(private(key).read_bytes() + crt.read_bytes())
        for p in paths:
            os.link(tmp / p.name, p)
        with PARAMS.open("x") as f:
            json.dump({"certificates":certs}, f)
    print("Created two private certificates locally. Terraform receives public certificates only.")


def tf(*args):
    return run("terraform", "-chdir=" + str(STACK), *args)


def audit(doc):
    expected = {"azurerm_resource_group.hub", "azapi_resource.account", "azurerm_role_definition.rows"}
    for role in ROLES:
        expected.update(f'{address}["{role}"]' for address in (
            "azapi_resource.table", "azuread_application.role", "azuread_service_principal.role",
            "azuread_application_certificate.role", "azurerm_role_assignment.table"))
    rows = doc.get("resource_changes", [])
    require(not doc.get("errored") and doc.get("applyable") and not doc.get("resource_drift")
            and {r["address"] for r in rows} == expected and len(rows) == len(expected)
            and all(r["change"]["actions"] == ["create"] for r in rows),
            "Stop. Expected exactly the new resources in the isolated stack.")
    values = {r["address"]:r["change"]["after"] for r in rows}
    account = values["azapi_resource.account"]["body"]
    require(account["sku"]["name"] == "Standard_LRS" and
            account["properties"]["allowSharedKeyAccess"] is False and
            account["properties"]["allowBlobPublicAccess"] is False and
            account["properties"]["supportsHttpsTrafficOnly"] is True, "Unsafe account settings.")
    permissions = values["azurerm_role_definition.rows"]["permissions"]
    prefix = "Microsoft.Storage/storageAccounts/tableServices/tables/entities/"
    require(len(permissions) == 1 and not permissions[0]["actions"] and
            set(permissions[0]["data_actions"]) == {prefix + p for p in
            ("read", "write", "delete", "add/action", "update/action")}, "Unexpected permissions.")
    for role in ROLES:
        require(values[f'azapi_resource.table["{role}"]']["name"] == "hub"+role,
                "Unexpected table name.")
    print(f"Verified {len(rows)} additions, zero changes or deletions. One group and one standard account,"
          " two tables, two Entra apps with principals and certificates, one row role, two assignments.")


def preflight():
    settings = json.loads((REPO / "settings.json").read_text())
    azure = json.loads(run("az", "account", "show", "--only-show-errors", "-o", "json"))
    require(all(settings[x].lower() == azure[y].lower() for x,y in (
        ("tenant_id", "tenantId"), ("subscription_id", "id"))), "Check the Azure CLI subscription.")
    require(not any(k.startswith(("TF_CLI_ARGS","TF_WORKSPACE","TF_DATA_DIR","TF_LOG")) for k in os.environ),
            "Unexpected Terraform overrides.")
    for role in ROLES:
        pem = private(ROOT / (role + ".pem"))
        run("openssl","x509","-in",pem,"-noout","-checkend","2592000")
        require(run("openssl","x509","-in",pem,"-noout","-pubkey")
                == run("openssl","pkey","-in",pem,"-pubout"),"Certificate mismatch.")


def configure():
    result = json.loads(tf("output","-json","client_settings"))
    require(result["identity"] != result["shopping"] and re.fullmatch("[a-z0-9]{3,24}", result["account"]),
            "Unexpected client details.")
    if CONFIG.exists():
        require(json.loads(private(CONFIG).read_text()) == result, "Different existing client configuration.")
    else:
        save(CONFIG,json.dumps(result).encode())
    print("Client configuration ready. The active store was not changed.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("command",choices=["keys","plan","apply","configure"])
    action = parser.parse_args().command
    ROOT.mkdir(mode=0o700,exist_ok=True,parents=True)
    private(ROOT)
    if action == "keys":
        return keys()
    preflight()
    if action == "configure":
        return configure()
    if action == "plan":
        backend = json.loads((REPO / "backend.json").read_text())
        require(backend["use_azuread_auth"] is True and set(backend) ==
                {"use_azuread_auth","storage_account_name","resource_group_name"},"Check backend.")
        tf("init","-input=false","-lockfile=readonly","-no-color",
           *[f"-backend-config={k}={str(v).lower() if isinstance(v,bool) else v}" for k,v in backend.items()])
        require(not PLAN.is_symlink() and not PLAN.exists(), "A private plan already exists.")
        tf("plan","-no-color","-input=false","-lock-timeout=0s","-var-file="+str(private(PARAMS)),
           "-out="+str(PLAN))
    audit(json.loads(tf("show","-json",str(private(PLAN)))))
    if action == "apply":
        tf("apply","-input=false","-no-color","-lock-timeout=0s",str(PLAN))
        PLAN.unlink()
        configure()


if __name__ == "__main__":
    main()
