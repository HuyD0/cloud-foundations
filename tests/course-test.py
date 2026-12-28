# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Offline checks. No access to a vault, Docker, the Mac's GitHub account or a cluster."""
import json
from pathlib import Path
import runpy
from unittest.mock import patch

import yaml

here = Path(__file__).resolve().parents[1] / "local/course"


def objects(file):
    return {(v["kind"], v["metadata"]["name"]): v for v in yaml.safe_load_all((here / file).read_text())}


base = objects("foundation.yaml")
web = objects("workload/course.yaml")
login = objects("login.yaml")
all_objects = base | web | login
assert set(web) == {("Service", "course"), ("Deployment", "course")}
assert base["NetworkPolicy", "isolated"]["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
for name, caller, port in [("postgres", "course", 5432), ("course", "login", 8787)]:
    rule = base["NetworkPolicy", name]["spec"]["ingress"]
    assert rule == [{"from": [{"podSelector": {"matchLabels": {"app": caller}}}], "ports": [{"port": port}]}]
for name in ("postgres", "course", "login"):
    assert all_objects["Service", name]["spec"]["type"] == "ClusterIP"
    spec = all_objects["Deployment", name]["spec"]
    assert spec["replicas"] == 1 and spec["strategy"]["type"] == "Recreate"
    pod = spec["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False and pod["securityContext"]["runAsNonRoot"]
    assert not pod.get("hostNetwork") and not any("hostPath" in v for v in pod["volumes"])
    assert pod["containers"][0]["securityContext"]["allowPrivilegeEscalation"] is False
    if name != "course":
        assert "@sha256:" in pod["containers"][0]["image"]
course = web["Deployment", "course"]["spec"]["template"]["spec"]["containers"][0]
assert course["imagePullPolicy"] == "Never"
probe = course["readinessProbe"]["exec"]["command"][-1]
compile(probe, "<readiness>", "exec")
assert "signed_out" in probe and "drill.docs" in probe
env = {e["name"]: e for e in course["env"]}
assert env["DRILL_ACCESS"]["value"] == "approval"
assert env["DRILL_USER_HEADER"]["value"] == "x-forwarded-email"
assert env["DRILL_DATABASE_URL"]["valueFrom"]["secretKeyRef"]["name"] == "course-runtime"
args = login["Deployment", "login"]["spec"]["template"]["spec"]["containers"][0]["args"]
for arg in ["--oidc-email-claim=oid", "--authenticated-emails-file=/etc/access/allowed",
            "--skip-auth-strip-headers=true", "--insecure-oidc-skip-nonce=false", "--code-challenge-method=S256",
            "--redirect-url=http://localhost:18787/oauth2/callback"]:
    assert arg in args
assert not any(a.startswith(("--email-domain", "--skip-auth-route", "--insecure-oidc-skip-issuer")) for a in args)
rules = yaml.safe_load((here / "tunnel.example.yml").read_text())["ingress"]
assert len(rules) == 2 and rules[1] == {"service": "http_status:404"}
assert rules[0]["hostname"] == "course.example.invalid"
assert rules[0]["service"] == "http://127.0.0.1:19443"
project = objects("application.yaml")["AppProject", "local-course"]["spec"]
assert project["clusterResourceWhitelist"] == []
assert {r["kind"] for r in project["namespaceResourceWhitelist"]} == {"Deployment", "Service"}
assert project["destinations"] == [{"namespace": "local-course", "server": "https://kubernetes.default.svc"}]
mod = runpy.run_path(str(here / "provision.py"))
with patch("subprocess.run") as proc:
    proc.return_value.returncode = 0
    mod["install"]("tenant", "client", ["one"], "a" * 64, "mock-login")
    values = {json.loads(c.kwargs["input"])["metadata"]["name"]: json.loads(c.kwargs["input"])["stringData"]
              for c in proc.call_args_list}
    assert all(c.args[0] == ["kubectl", "create", "-f", "-"] for c in proc.call_args_list)
    assert values["course-runtime"]["database"].startswith("postgresql+psycopg://course:")
    assert values["login-allowlist"]["allowed"] == "one\n"
    assert set(values["course-runtime"]) == {"database", "admins"}
    assert set(values["database-bootstrap"]) == {"POSTGRES_PASSWORD", "COURSE_PASSWORD"}
    assert values["login-runtime"]["OAUTH2_PROXY_CLIENT_SECRET"] == "mock-login"
print("ok   course network boundaries, PostgreSQL, login and local secret handling")
