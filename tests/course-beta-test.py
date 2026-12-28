# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Check the protected beta and its rollback offline. Never read private settings."""
import ast
import json
import shutil
from pathlib import Path
import runpy
import subprocess
from unittest.mock import patch

import yaml

base = Path(__file__).resolve().parents[1] / "local/course"
root = base / "beta"
beta = "local-course-beta"
tunnel = "local-course-tunnel"
for file in root.glob("*.py"):
    ast.parse(file.read_text())
origin = runpy.run_path(str(root / "origin.py"))
site = "course.example.invalid"
rules = origin["configuration"](site)
assert list(rules) == ["ingress"]
route, fallback = rules["ingress"]
assert fallback == {"service": "http_status:404"}
assert route["hostname"] == site and route["service"] == "https://login.local-course-beta.svc.cluster.local:8443"
assert route["originRequest"] == {"originServerName": site, "httpHostHeader": site,
                                  "noTLSVerify": False, "caPool": "/etc/cloudflared/ca.pem", "connectTimeout": "10s"}
for invalid in ["*.example.invalid", "foo/bar", "site.invalid:443", "host.invalid; proxy_pass", "local", "a.b\n"]:
    with patch.object(Path, "read_text", return_value=json.dumps({"hostname": invalid})):
        try:
            origin["hostname"]()
        except SystemExit:
            continue
    raise AssertionError("accepted unsafe host")
for ns, other, sel, target, direction, edge, typ in [
    (beta, tunnel, "login", "connector", "ingress", "from", "Ingress"),
    (tunnel, beta, "connector", "login", "egress", "to", "Egress"),
]:
    pol, = (p for p in yaml.safe_load_all((root / "allow-connector.yaml").read_text()) if p["metadata"]["namespace"] == ns)
    assert pol["spec"] == {"podSelector": {"matchLabels": {"app": sel}}, "policyTypes": [typ], direction: [{
        edge: [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": other}},
                "podSelector": {"matchLabels": {"app": target}}}], "ports": [{"port": 8443, "protocol": "TCP"}]}]}
for role in ("postgres", "workload", "proxy"):
    config = yaml.safe_load((root / role / "kustomization.yaml").read_text())
    assert config["namespace"] == beta and config["resources"] == ["../../" + role]
patches = yaml.safe_load((root / "proxy/login.yaml").read_text())
containers = {c["name"]: c for c in patches["spec"]["template"]["spec"]["containers"]}
login = containers["login"]
assert "--http-address=127.0.0.1:4180" in login["args"]
for arg in ["--cookie-secure=true", "--cookie-name=__Host-course-beta", "--cookie-expire=15m",
            "--cookie-httponly=true", "--cookie-samesite=lax", "--skip-auth-strip-headers=true",
            "--redirect-url=https://$(BETA_HOST)/oauth2/callback", "--oidc-email-claim=oid",
            "--authenticated-emails-file=/etc/access/allowed", "--code-challenge-method=S256",
            "--insecure-oidc-skip-nonce=false", "--pass-basic-auth=false"]:
    assert arg in login["args"]
assert not any(a.startswith(("--email-domain", "--trusted-ip", "--skip-auth-route")) for a in login["args"])
gateway = containers["gateway"]
assert "@sha256:" in gateway["image"] and gateway["securityContext"]["readOnlyRootFilesystem"]
assert gateway["securityContext"]["allowPrivilegeEscalation"] is False
nginx = (root / "proxy/nginx.conf").read_text()
for rule in ("listen 8443 ssl", "ssl_protocols TLSv1.2 TLSv1.3", "access_log off",
             "if ($http_host != $site) { return 421; }", "proxy_pass http://127.0.0.1:4180",
             'proxy_set_header X-Forwarded-Email ""', 'proxy_set_header Authorization ""'):
    assert rule in nginx
assert "http://localhost" not in (root / "login/main.tf").read_text()
assert "purge_protection_enabled   = true" in (root / "vault/main.tf").read_text()
assert "cloudflare_dns" not in (root / "origin.py").read_text()
assert "beta-origin" in (root / "tunnel/kustomization.yaml").read_text()
assert "http_status:404" in (base / "tunnel/connector/config.yaml").read_text()
# When available, render the actual overlays with a local client, without a cluster.
if shutil.which("kubectl"):
    for role in ("postgres", "workload", "proxy", "tunnel"):
        spec = subprocess.check_output(["kubectl", "kustomize", str(root / role)], text=True)
        objects = list(yaml.safe_load_all(spec))
        assert all(item["metadata"]["namespace"] == (tunnel if role == "tunnel" else beta) for item in objects)
        assert all(item["kind"] in {"Deployment", "ConfigMap", "Service"} for item in objects)
        if role == "proxy":
            service, = (item for item in objects if item["kind"] == "Service")
            assert service["spec"]["ports"] == [{"port": 8443, "targetPort": 8443}]
        if role == "tunnel":
            deployment, = (item for item in objects if item["kind"] == "Deployment")
            assert deployment["spec"]["template"]["spec"]["volumes"][0]["configMap"]["name"] == "beta-origin"
print("ok   private beta namespace, pinned TLS, sign-in rules and connector isolation")
