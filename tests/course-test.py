# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Offline checks. No access to a vault, Docker, the Mac's GitHub account or a cluster."""
import json
from copy import deepcopy
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
from unittest.mock import patch

import yaml

here = Path(__file__).resolve().parents[1] / "local/course"


def objects(file):
    return {(v["kind"], v["metadata"]["name"]): v for v in yaml.safe_load_all((here / file).read_text())}


base = objects("foundation.yaml")
web = objects("workload/course.yaml")
login = objects("proxy/login.yaml")
pg = objects("postgres/database.yaml")
all_objects = base | web | login | pg
assert set(pg) == {("Service", "postgres"), ("Deployment", "postgres"), ("ConfigMap", "first-start")}
assert set(login) == {("Service", "login"), ("Deployment", "login")}
assert not any(k in {"PersistentVolumeClaim", "Secret", "PersistentVolume"} for k, n in all_objects)
assert len(all_objects) == sum(map(len, (base, web, login, pg)))
for resource in (login | pg).values():
    assert resource["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == "Prune=false,Delete=false"
    assert resource["metadata"]["namespace"] == "local-course"
volumes = pg["Deployment", "postgres"]["spec"]["template"]["spec"]["volumes"]
assert [v["persistentVolumeClaim"] for v in volumes if "persistentVolumeClaim" in v] == [{"claimName": "course-data"}]
claim = objects("claim.yaml")["PersistentVolumeClaim", "course-data"]
assert claim["spec"]["storageClassName"] == "course-local-retain"
assert objects("storage-class.yaml")["StorageClass", "course-local-retain"]["reclaimPolicy"] == "Retain"
pages = yaml.safe_load((here / "proxy/kustomization.yaml").read_text())
assert pages["resources"] == ["login.yaml"]
assert pages["configMapGenerator"][0]["files"] == ["error.html"]
assert pages["generatorOptions"]["annotations"]["argocd.argoproj.io/sync-options"] == "Prune=false,Delete=false"
page = (here / "proxy/error.html").read_text()
assert "Google" in page and 'href="/oauth2/start?rd=%2F"' in page
assert not any(x in page for x in (".RequestID", ".Message", ".Redirect", "<script", "https://"))
assert set(web) == {("Service", "course"), ("Deployment", "course")}
assert base["NetworkPolicy", "isolated"]["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
for name, caller, port in [("postgres", "course", 5432), ("course", "login", 8787)]:
    rule = base["NetworkPolicy", name]["spec"]["ingress"]
    assert rule == [{"from": [{"podSelector": {"matchLabels": {"app": caller}}}], "ports": [{"port": port}]}]
for name in ("postgres", "course", "login"):
    assert all_objects["Service", name]["spec"]["type"] == "ClusterIP"
    spec = all_objects["Deployment", name]["spec"]
    assert spec["replicas"] == 1 and spec["strategy"]["type"] == ("RollingUpdate" if name == "login" else "Recreate")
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
for arg in ["--prompt=select_account", "--custom-templates-dir=/etc/pages", "--oidc-email-claim=oid", "--authenticated-emails-file=/etc/access/allowed",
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
for name, path in [("postgres", "postgres"), ("login", "proxy")]:
    source = (here / "service-application.yaml").read_text().replace("COMPONENT", name).replace("DIRECTORY", path)
    app_project, app = yaml.safe_load_all(source)
    assert app["metadata"] == {"name": "local-course-" + name, "namespace": "argocd"}
    assert app_project["metadata"] == app["metadata"]
    assert app["spec"]["project"] == app["metadata"]["name"]
    assert app["spec"]["source"] == {"repoURL": "REPO_URL", "targetRevision": "REVISION", "path": "local/course/" + path}
    assert app["spec"]["destination"] == project["destinations"][0]
    assert app_project["spec"]["destinations"] == project["destinations"]
    assert app_project["spec"]["clusterResourceWhitelist"] == []
    assert {r["kind"] for r in app_project["spec"]["namespaceResourceWhitelist"]} == {"Deployment", "Service", "ConfigMap"}
    policy = app["spec"]["syncPolicy"]
    assert policy["automated"] == {"selfHeal": True, "prune": False, "allowEmpty": False}
    assert policy["syncOptions"] == ["FailOnSharedResource=true"]


# Alpha alone tolerates two missed checks. Never change the underlying sign-in or database checks.
assert course["readinessProbe"]["failureThreshold"] == 1
assert course["readinessProbe"]["periodSeconds"] == course["readinessProbe"]["timeoutSeconds"] == 5
assert course["readinessProbe"]["successThreshold"] == 2
application = objects("application.yaml")
key = ("Application", "local-course")
overlay = objects("alpha-readiness.yaml")[key]
patches = overlay["spec"]["source"]["kustomize"]["patches"]
override, = patches
assert override["target"] == {"group": "apps", "version": "v1", "kind": "Deployment", "name": "course"}
container_path = "/spec/template/spec/containers/0"
threshold = container_path + "/readinessProbe/failureThreshold"
assert yaml.safe_load(override["patch"]) == [
    {"op": "test", "path": container_path + "/name", "value": "course"},
    {"op": "test", "path": threshold, "value": 1},
    {"op": "replace", "path": threshold, "value": 3},
]
assert "patches" not in application[key]["spec"]["source"]["kustomize"]

if shutil.which("kubectl"):
    # Use the setup script's actual renderer without running its cluster commands.
    shell = (here / "control.sh").read_text()
    renderer = shell[shell.index("render() {"):shell.index("k() {")]

    def render(namespace, name):
        data = subprocess.check_output(["bash", "-eu", "-c", renderer + '\nns="$1"; render "$2"',
                                        "check", namespace, name], cwd=here.parents[1], text=True)
        return {(v["kind"], v["metadata"]["name"]): v for v in yaml.safe_load_all(data)}

    expected = deepcopy(application)
    expected[key]["spec"]["source"]["kustomize"]["patches"] = patches
    alpha = render("local-course", "application")
    assert alpha == expected
    assert render("local-course", "foundation") == base
    beta = render("local-course-beta", "application")["Application", "local-course-beta"]
    assert beta["spec"]["source"]["kustomize"] == application[key]["spec"]["source"]["kustomize"]

    # Apply the exact Argo override to a copy, then compare every field including the Service.
    with tempfile.TemporaryDirectory() as folder:
        directory = shutil.copytree(here / "workload", Path(folder) / "workload")
        target = directory / "kustomization.yaml"
        config = yaml.safe_load(target.read_text())
        config["patches"] = alpha[key]["spec"]["source"]["kustomize"]["patches"]
        target.write_text(yaml.safe_dump(config))
        data = subprocess.check_output(["kubectl", "kustomize", str(directory)], text=True)
        expected = deepcopy(web)
        pod = expected["Deployment", "course"]["spec"]["template"]["spec"]
        pod["containers"][0]["readinessProbe"]["failureThreshold"] = 3
        assert {(v["kind"], v["metadata"]["name"]): v for v in yaml.safe_load_all(data)} == expected
    print("ok   only Alpha course readiness changes, including the rendered Argo application")

# Exercise the adoption guard without talking to Kubernetes.
storage = runpy.run_path(str(here / "storage.py"))
protect = storage["protect"]
disk = {"metadata": {"name": "disk", "uid": "original", "resourceVersion": "1"},
        "status": {"phase": "Bound"},
        "spec": {"storageClassName": "local-path", "persistentVolumeReclaimPolicy": "Delete",
                 "claimRef": {"uid": "claim", "namespace": "local-course", "name": "course-data"}}}
bound = deepcopy(claim)
bound["metadata"]["uid"] = "claim"
bound["spec"].update(storageClassName="local-path", volumeName="disk")
bound["status"] = {"phase": "Bound"}
pending = deepcopy(claim)
pending["metadata"]["uid"] = "new"
pending["status"] = {"phase": "Pending"}
state = {"pvc": bound, "pv": disk, "storageclass": objects("storage-class.yaml")["StorageClass", "course-local-retain"]}
changes = []


def change(*args, stdin=None):
    changes.append(args[0])
    if args[0] == "patch":
        assert args[1:3] == ("pv", "disk")
        ops = json.loads(args[-1])
        assert [op["value"] for op in ops if op["op"] == "test"] == ["original", "1", "claim"]
        assert ops[-1] == {"op": "replace", "path": "/spec/persistentVolumeReclaimPolicy", "value": "Retain"}
        disk["spec"]["persistentVolumeReclaimPolicy"] = "Retain"
    else:
        assert args == ("create", "-f", "-")
        state["configmap"] = json.loads(stdin)


def refuse(mode):
    before = changes.copy()
    try:
        protect(mode)
    except SystemExit:
        assert changes == before
    else:
        raise AssertionError("unsafe storage accepted")


with patch.dict(protect.__globals__, {"get": lambda kind, name: state.get(kind), "kube": change}):
    refuse("check")
    protect("start")
    protect("bound")
    protect("check")
    assert changes == ["patch", "create"]
    for obj, field in [(disk["spec"]["claimRef"], "uid"), (disk["metadata"], "uid"),
                       (disk["metadata"], "deletionTimestamp"), (bound["metadata"], "deletionTimestamp"),
                       (bound["status"], "phase"), (disk["spec"]["claimRef"], "namespace")]:
        with patch.dict(obj, {field: "changed"}):
            refuse("start")
    for missing in ("pvc", "pv"):
        with patch.dict(state, {missing: None}):
            refuse("start")
    with patch.dict(state, {"pvc": pending}):
        refuse("start")
        state.pop("configmap")
        protect("start")
        refuse("check")
        state["deployment"] = {"metadata": {}}
        refuse("start")
    assert changes == ["patch", "create"]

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
