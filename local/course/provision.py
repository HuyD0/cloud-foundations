"""Seed a new Mac cluster without putting credentials in Terraform, shell arguments or Git."""

import argparse
import base64
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import uuid

HERE = Path(__file__).resolve().parent
NAMESPACE = "local-course"
DB = "course-alpha-postgres"
LOGIN = "course-alpha-login"


def run(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise SystemExit(f"{args[0]} {args[1]} failed. Check the selected account and context.")
    return result.stdout.strip()


def call(host, path, token, method="GET", body=None, optional=False):
    # HTTPS only, no redirects. Never put the request or response in an exception.
    conn = http.client.HTTPSConnection(host, timeout=30)
    try:
        conn.request(method, path, None if body is None else json.dumps(body).encode(),
                     {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        if optional and response.status == 404:
            return None
        if not 200 <= response.status < 300:
            raise SystemExit(f"Setup stopped at {host.split('.')[-2]} ({response.status}). Check permissions.")
        return json.loads(raw or b"{}")
    finally:
        conn.close()


def token(resource, *flags):
    return run("az", "account", "get-access-token", "--resource", resource, *flags,
               "--only-show-errors", "--query", "accessToken", "-o", "tsv")


def create(name, values):
    manifest = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": NAMESPACE},
                "stringData": values}
    p = subprocess.run(["kubectl", "create", "-f", "-"], input=json.dumps(manifest),
                       capture_output=True, text=True, timeout=45)
    if p.returncode:
        raise SystemExit(f"Could not create {name}. No existing value was overwritten.")


def check_cluster():
    if (os.getenv("GITHUB_ACTIONS") or not os.getenv("KUBECONFIG")
            or run("kubectl", "config", "current-context") != "k3d-foundations"
            or run("kubectl", "config", "view", "--minify", "-o",
                   "jsonpath={.clusters[0].cluster.server}") != "https://127.0.0.1:6551"):
        raise SystemExit("Use the local course Make targets.")
    for name in ["database-bootstrap", "course-runtime", "login-runtime", "login-allowlist"]:
        if run("kubectl", "-n", NAMESPACE, "get", "secret", name, "--ignore-not-found", "-o", "name"):
            raise SystemExit("Existing runtime settings. Do not reinitialize a running instance.")


def install(tenant, client, allowed, db, credential):
    if not re.fullmatch("[0-9a-f]{64}", db) or not credential:
        raise SystemExit("Unexpected credential format.")
    create("database-bootstrap", {"POSTGRES_PASSWORD": secrets.token_hex(32), "COURSE_PASSWORD": db})
    create("course-runtime", {"database": "postgresql+psycopg://course:" + db + "@postgres:5432/course",
                              "admins": ",".join(allowed)})
    create("login-allowlist", {"allowed": "\n".join(allowed) + "\n"})
    create("login-runtime", {
        "OAUTH2_PROXY_CLIENT_ID": client, "OAUTH2_PROXY_CLIENT_SECRET": credential,
        "OAUTH2_PROXY_COOKIE_SECRET": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "OAUTH2_PROXY_OIDC_ISSUER_URL": f"https://{tenant}.ciamlogin.com/{tenant}/v2.0",
    })


def main():
    global NAMESPACE, HERE, DB, LOGIN
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["link", "init", "restore"])
    parser.add_argument("--namespace", choices=["local-course", "local-course-beta"], default="local-course")
    args = parser.parse_args()
    beta = args.namespace == "local-course-beta"
    if beta:
        NAMESPACE, HERE = args.namespace, HERE / "beta"
        DB, LOGIN = "course-beta-postgres", "course-beta-login"
    if args.action != "link":
        check_cluster()
    private = json.loads((HERE / "private.json").read_text())
    tenant = str(uuid.UUID(private["directory"]))
    allowed = [str(uuid.UUID(i)) for i in private["owners"]]
    if not allowed or len(set(allowed)) != len(allowed):
        raise SystemExit("Expected distinct owner IDs.")
    if beta:
        hostname = private["hostname"]
        if not re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}", hostname) or len(allowed) != 1:
            raise SystemExit("Expected a single private hostname and owner for beta.")
        if private["vault"] != json.loads((HERE / "vault/terraform.tfvars.json").read_text())["vault"]:
            raise SystemExit("Use the dedicated beta vault.")
    vault = private["vault"]
    if not re.fullmatch("[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]", vault):
        raise SystemExit("Invalid vault name.")
    info = json.loads(run("terraform", "-chdir=" + str(HERE / "login"), "output", "-json", "registration"))
    client = str(uuid.UUID(info["client"]))
    obj = str(uuid.UUID(info["object"]))
    if args.action == "link":
        # Add only this registration. Do not replace the flow or its existing clients.
        if os.getenv("GITHUB_ACTIONS"):
            raise SystemExit("Run from the reviewed Mac checkout.")
        graph = token("https://graph.microsoft.com/", "--tenant", tenant)
        path = "/v1.0/identity/authenticationEventsFlows/" + str(uuid.UUID(private["flow"]))
        flow = call("graph.microsoft.com", path, graph)
        existing = {app["appId"] for app in flow["conditions"]["applications"]["includeApplications"]}
        if client not in existing:
            call("graph.microsoft.com", path + "/conditions/applications/includeApplications", graph,
                 "POST", {"appId": client})
        after = call("graph.microsoft.com", path, graph)
        current = {app["appId"] for app in after["conditions"]["applications"]["includeApplications"]}
        if current != existing | {client}:
            raise SystemExit("Check flow membership before continuing.")
        print("Verified flow membership.")
        return
    host = vault + ".vault.azure.net"
    access = token("https://vault.azure.net")
    paths = ["/secrets/" + key + "?api-version=7.4" for key in (DB, LOGIN)]
    values = [call(host, path, access, optional=True) for path in paths]
    if args.action == "init":
        if any(v is not None for v in values):
            raise SystemExit("Vault entries exist. Do not rotate them during setup.")
        graph = token("https://graph.microsoft.com/", "--tenant", tenant)
        base = "/v1.0/applications/" + obj
        app = call("graph.microsoft.com", base, graph)
        expected = "course-beta-login" if beta else "course-local-login"
        redirect = f"https://{hostname}/oauth2/callback" if beta else "http://localhost:18787/oauth2/callback"
        if (app["appId"] != client or app["displayName"] != expected or app["passwordCredentials"]
                or app["web"]["redirectUris"] != [redirect]):
            raise SystemExit("Expected a fresh, separate local registration.")
        end = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=180)
        created = call("graph.microsoft.com", base + "/addPassword", graph, "POST", {
            "passwordCredential": {"displayName": "beta-oidc" if beta else "alpha-oidc", "endDateTime": end.strftime("%Y-%m-%dT%H:%M:%SZ")}})
        db, credential = secrets.token_hex(32), created["secretText"]
        call(host, paths[1], access, "PUT", {"value": credential, "attributes": {"exp": int(end.timestamp())}})
        call(host, paths[0], access, "PUT", {"value": db})
        print("Rotate the login credential before", end.date())
    else:
        if not all(values):
            raise SystemExit("Expected both vault entries.")
        db, credential = (value["value"] for value in values)
    install(tenant, client, allowed, db, credential)
    print("Created runtime secrets in the local namespace.")


if __name__ == "__main__":
    main()
