# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Check the protected beta and its rollback offline. Never read private settings."""
import ast
import hashlib
import json
import shutil
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import uuid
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
assert "location / { include /etc/gateway/upstream.conf; }" in nginx
nginx += (root / "proxy/upstream.conf").read_text()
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

# The shared homepage is a separate, opt-in rendering. No new identity, disk or tunnel.
home = base / "home"
settings = runpy.run_path(str(home / "settings.py"))["configuration"]
config = settings(site, "example.invalid")
assert config["immutable"] and config["metadata"] == {"name": "course-home", "namespace": beta}
assert config["data"] == {"origin": "https://example.invalid", "home.conf": "set $home https://example.invalid;\n"}
for host, parent in [(site, "evil.invalid"), ("x." + site, "example.invalid"), (site, "example.invalid:443"),
                     (site, "*.invalid"), (site, "example.invalid; return 200"), ("site", ""), (site, None)]:
    try:
        settings(host, parent)
    except ValueError:
        continue
    raise AssertionError("Unsafe homepage accepted")
routes = (home / "proxy/home-routes.conf").read_text()
assert "location = /.auth/login/aad" in routes and "location = /.auth/logout" in routes
assert "return 302 /oauth2/start?rd=%2Fapp-home%2Freturn;" in routes
assert 'return 302 "$home/#signed-out";' in routes and "location ^~ /.auth/ { return 404; }" in routes
assert "error_page 401 = @signed_out" in routes and "Access-Control-Allow-Origin $home always" in routes
assert "include /etc/gateway/upstream.conf;" in routes and "proxy_pass" not in routes
assert not any("$arg" in line or "$request" in line or "$http" in line
               for line in routes.splitlines() if "return 302" in line)
for name in ("X-Forwarded-User", "X-Forwarded-Email", "X-MS-CLIENT-PRINCIPAL-ID",
             "X-MS-CLIENT-PRINCIPAL", "X-MS-CLIENT-PRINCIPAL-NAME", "Authorization"):
    assert f'proxy_set_header {name} "";' in nginx
if shutil.which("kubectl"):
    for role in ("workload", "proxy"):
        def rendered(directory):
            return list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(directory / role)], text=True)))
        original, candidate = rendered(root), rendered(home)
        assert "course-home" not in str(original) and "home-routes.conf" not in str(original)
        assert all(obj["metadata"]["namespace"] == beta and obj["kind"] in ("Deployment", "ConfigMap", "Service")
                   for obj in candidate)
        def spec(objects):
            return next(obj["spec"]["template"]["spec"] for obj in objects if obj["kind"] == "Deployment")
        pods = {c["name"]: c for c in spec(candidate)["containers"]}
        main = pods["login" if role == "proxy" else "course"]
        env = {e["name"]: e for e in main["env"]}
        for old in spec(original)["containers"]:
            current = pods[old["name"]]
            for field in ("image", "args", "securityContext", "envFrom", "command", "ports"):
                assert current.get(field) == old.get(field)
            for item in old.get("env", []):
                if role == "workload" and item["name"] == "DRILL_ADMINS":
                    assert item == {"name": "DRILL_ADMINS", "valueFrom": {
                        "secretKeyRef": {"name": "course-runtime", "key": "admins"}}}
                    assert env[item["name"]] == {"name": "DRILL_ADMINS", "valueFrom": {
                        "secretKeyRef": {"name": "course-home-access", "key": "admins"}}}
                else:
                    assert item in current.get("env", [])
            assert len({e["name"] for e in current.get("env", [])}) == len(current.get("env", []))
        if role == "workload":
            for deployment in (spec(original), spec(candidate)):
                course, = deployment["containers"]
                assert course["name"] == "course" and course["readinessProbe"]["failureThreshold"] == 1
            assert env["DRILL_ADMINS"]["valueFrom"]["secretKeyRef"]["name"] == "course-home-access"
            assert env["DRILL_DATABASE_URL"]["valueFrom"]["secretKeyRef"] == {"name": "course-runtime", "key": "database"}
            assert "DRILL_ADMIN_ROLE" not in env
            assert env["DRILL_IDENTITY"]["value"] == "drill.server.identity:entra_proxy"
            assert env["DRILL_HOME_ORIGIN"]["valueFrom"]["configMapKeyRef"] == {"name": "course-home", "key": "origin"}
            assert env["DRILL_ACCESS"]["value"] == "approval" and env["DRILL_USER_HEADER"]["value"] == "x-forwarded-email"
        else:
            assert env["OAUTH2_PROXY_API_ROUTES"]["value"] == "^/api/app-home(/|$)"
            old_allowed, = (v for v in spec(original)["volumes"] if v["name"] == "allowed")
            assert old_allowed["secret"]["secretName"] == "login-allowlist"
            allowed, = (v for v in spec(candidate)["volumes"] if v["name"] == "allowed")
            assert allowed["secret"] == {"secretName": "course-home-access", "items": [{"key": "allowed", "path": "allowed"}]}
            assert {"name": "allowed", "mountPath": "/etc/access", "readOnly": True} in main["volumeMounts"]
            mounts = {}
            for m in pods["gateway"]["volumeMounts"]:
                if m["name"] == "tmp":
                    assert m["mountPath"] == "/tmp"
                    continue
                assert m["readOnly"] is True
                mounts[m["name"]] = m["mountPath"]
            assert mounts["home"] == "/etc/home" and mounts["home-routes"] == "/etc/home-routing"
            cm = next(o for o in candidate if "home-routes.conf" in o.get("data", {}))
            assert cm["data"]["home-routes.conf"] == routes
            assert any(v.get("configMap", {}).get("name") == cm["metadata"]["name"] for v in spec(candidate)["volumes"])
print("ok   optional shared homepage, restricted redirects and separate access settings")

# Exercise the private-file interface as an operator would, without a live directory or database.
access_path = home / "access.py"
owner, admin, learner, visitor, removed, other, directory = (str(uuid.UUID(int=i)) for i in range(1, 8))
existing = dict(directory=directory, owners=[owner], hostname=site)
policy = dict(directory=directory, hostname=site, admins=[admin, owner])


def person(key, state):
    short = hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:16]
    return ["/people/" + short, key, state]


rows = [person(learner, "approved"), person(visitor, "waiting"), person(removed, "removed"),
        person(owner, "waiting")]
with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    private, source, original, restored, output = (folder / part for part in ("beta", "policy", "one", "two", "out"))

    def put(path, data):
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def check(*args, success=False):
        run = subprocess.run([sys.executable, "-IB", str(access_path), "--beta", str(private), "--policy", str(source),
                              *map(str, args)], capture_output=True, text=True, timeout=10)
        assert (run.returncode == 0) == success
        assert not any(value in run.stdout + run.stderr for value in (owner, learner, admin, directory, site, visitor))
        if not success:
            assert "Access preparation stopped" in run.stderr and "Traceback" not in run.stderr

    put(private, existing)
    put(source, policy)
    put(original, rows)
    put(restored, rows[::-1])
    inputs = ["--source", original, "--restored", restored, "--write", output]
    check(success=True)
    check("--write", output)
    check("--source", original, "--restored", original, "--write", output)
    check(*inputs[:-2], success=True)
    check(*inputs[:-1], Path.cwd() / "never-write-access-here")
    put(source, policy)
    original_link = folder / "alias"
    original_link.symlink_to(original)
    check("--source", original_link, "--restored", restored, "--write", output)
    assert not output.exists()
    check(*inputs, success=True)
    result = json.loads(output.read_text())
    assert output.stat().st_mode & 0o777 == 0o600 and result["kind"] == "Secret" and result["immutable"]
    assert result["metadata"] == {"namespace": beta, "name": "course-home-access"}
    assert result["stringData"] == {"admins": f"{owner},{admin}", "allowed": f"{owner}\n{admin}\n{learner}\n{visitor}\n"}
    check(*inputs)
    assert json.loads(output.read_text()) == result
    output.unlink()
    for bad in [dict(policy, directory=other), dict(policy, hostname="wrong.example.invalid"),
                dict(policy, admins=[admin, other]), dict(policy, admins=[owner]), dict(policy, admins=[owner, owner]),
                dict(policy, admins=[owner, admin, learner]), dict(policy, admins=[owner, "*"]), dict(policy, admins=[owner, "not-an-id"]), dict(policy, everyone=True)]:
        put(source, bad)
        check(*inputs)
    put(source, policy)
    source.chmod(0o644)
    check(*inputs)
    put(source, policy)
    for changed in (rows[1:], rows + [person(other, "approved")], [person(learner, "waiting"), *rows[1:]]):
        put(restored, changed)
        check(*inputs)
    for malformed in ([], rows + rows, [person(learner, "admin")], [person(admin, "removed")],
                      [person("*", "approved")], [[rows[0][0], visitor, "approved"]]):
        put(original, malformed)
        put(restored, malformed)
        check(*inputs)
    assert not output.exists()
print("ok   both admins retained, learners separate, changed copies refused, private output never overwritten")
