# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Offline tests for an isolated connector. No Cloudflare, Kubernetes or GitHub calls."""
import base64
import ipaddress
import json
from pathlib import Path
import runpy
import tempfile
from uuid import uuid4

import yaml

root = Path(__file__).resolve().parents[1] / "local/course/tunnel"
ns = "local-course-tunnel"
foundation = list(yaml.safe_load_all((root / "foundation.yaml").read_text()))
assert [r["kind"] for r in foundation] == ["Namespace", "ResourceQuota", "NetworkPolicy"]
assert foundation[0]["metadata"]["name"] == ns
assert foundation[0]["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
assert all(v["metadata"]["namespace"] == ns for v in foundation[1:])
assert foundation[1]["spec"]["hard"]["services"] == "0"
rules = foundation[2]["spec"]
assert rules["podSelector"] == {} and rules["ingress"] == []
assert set(rules["policyTypes"]) == {"Ingress", "Egress"}
dns, edge = rules["egress"]
assert dns["to"] == [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                      "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}]
assert dns["ports"] == [{"port": 53, "protocol": p} for p in ("UDP", "TCP")]
assert edge["ports"] == [{"port": 7844, "protocol": p} for p in ("UDP", "TCP")]
for dest in edge["to"]:
    net = ipaddress.ip_network(dest["ipBlock"]["cidr"])
    assert net.prefixlen == 32 and any(net.subnet_of(ipaddress.ip_network(f"198.41.{n}.0/24")) for n in (192, 200))
assert len(edge["to"]) == 20

project, app = yaml.safe_load_all((root / "application.yaml").read_text())
assert project["spec"]["sourceRepos"] == ["REPO_URL"]
assert project["spec"]["destinations"] == [{"namespace": ns, "server": "https://kubernetes.default.svc"}]
assert project["spec"]["clusterResourceWhitelist"] == []
assert {r["kind"] for r in project["spec"]["namespaceResourceWhitelist"]} == {"Deployment", "ConfigMap"}
assert app["spec"]["project"] == project["metadata"]["name"] == ns
assert app["spec"]["destination"] == project["spec"]["destinations"][0]
assert app["spec"]["source"] == {"repoURL": "REPO_URL", "targetRevision": "REVISION", "path": "local/course/tunnel/connector"}
assert "FailOnSharedResource=true" in app["spec"]["syncPolicy"]["syncOptions"]

src = root / "connector"
assert yaml.safe_load((src / "config.yaml").read_text()) == {"ingress": [{"service": "http_status:404"}]}
kust = yaml.safe_load((src / "kustomization.yaml").read_text())
assert kust["namespace"] == ns and kust["resources"] == ["deployment.yaml"]
assert kust["configMapGenerator"] == [{"name": "tunnel-rules", "files": ["config.yaml"]}]
assert "secretGenerator" not in kust
workload = yaml.safe_load((src / "deployment.yaml").read_text())
assert workload["kind"] == "Deployment"
pod = workload["spec"]["template"]["spec"]
assert not pod["automountServiceAccountToken"] and not pod.get("hostNetwork")
assert pod["securityContext"]["runAsNonRoot"]
container, = pod["containers"]
assert "@sha256:" in container["image"] and container["securityContext"]["readOnlyRootFilesystem"]
assert not container["securityContext"]["allowPrivilegeEscalation"]
assert container["readinessProbe"]["httpGet"]["path"] == "/ready"
assert not set(container["args"]) & {"--url", "--token", "--hostname", "--origincert"}
assert container["args"][-1] == "$(TUNNEL_ID)"
assert all(m["readOnly"] for m in container["volumeMounts"])
assert [v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v] == ["connector-identity"]
assert not any("hostPath" in v for v in pod["volumes"])
tf = (root / "account/main.tf").read_text()
assert "prevent_destroy = true" in tf and "import {" in tf and tf.count('resource "') == 1
assert 'resource "cloudflare_zero_trust_tunnel_cloudflared"' in tf
assert all(name not in tf for name in ("cloudflare_dns_record", "api_token", "tunnel_secret ="))

# A tunnel file is private, never an account certificate, and is sent via stdin only.
read = runpy.run_path(str(root / "identity.py"))["read_credential"]
with tempfile.TemporaryDirectory() as tmp:
    file = Path(tmp) / "test.json"
    values = {"AccountTag": uuid4().hex, "TunnelID": str(uuid4()),
              "TunnelSecret": base64.b64encode(uuid4().bytes + uuid4().bytes).decode()}
    file.write_text(json.dumps({**values, "unexpected": "omit-me"}))
    file.chmod(0o600)
    assert read(str(file)) == values
    for mode, contents in [(0o644, json.dumps(values)), (0o600, "wrong file"), (0o600, "{}")]:
        file.write_text(contents)
        file.chmod(mode)
        try:
            read(str(file))
        except SystemExit:
            continue
        raise AssertionError("accepted invalid or shared credentials")
print("ok   isolated tunnel, deny-all ingress, credential handling and separate DNS ownership")
