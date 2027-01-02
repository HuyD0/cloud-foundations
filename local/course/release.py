"""Local Daily Drill web releases. Only the image override on one Argo Application can change."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import time

HOME = Path.home()
BASE = HOME / "Library/Application Support/foundations-web"
HERE = Path(__file__).resolve().parent
ALPHA, BETA = "local-course", "local-course-beta"
NODE = "k3d-foundations-server-0"
IMAGE = "local.invalid/daily-drill:"
OVERRIDE = "local.invalid/course="
SHA = r"[a-f0-9]{40}"
ID = r"sha256:[a-f0-9]{64}"
GH = "/opt/homebrew/bin/gh"
INPUTS = ("deploy/app/Dockerfile", "deploy/app/Dockerfile.dockerignore", "deploy/app/IncludedApps.Dockerfile",
          "deploy/app/check.sh", "deploy/app/include_cached.py", "src", "content-packs",
          ".claude/skills/vet-ai-use-case", "pyproject.toml", "uv.lock")


class Hold(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Hold(reason)


def run(*args, timeout=35, data=None):
    return subprocess.check_output(args, input=data, text=True, stderr=subprocess.DEVNULL,
                                   timeout=timeout, errors="replace").strip()


def save(name, value):
    with tempfile.NamedTemporaryFile(dir=BASE, mode="w", delete=False) as tmp:
        json.dump(value, tmp, sort_keys=True)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, BASE / name)


def read(name):
    path = BASE / name
    if not path.exists():
        return {}
    require(not path.is_symlink() and path.stat().st_uid == os.getuid()
            and path.stat().st_mode & 0o077 == 0, "Check private release records.")
    return json.loads(path.read_text())


def gh(repo, path):
    return json.loads(run(GH, "api", "--hostname", "github.com", "--method", "GET", f"repos/{repo}/{path}"))


def head(repo):
    sha = gh(repo, "branches/main")["commit"]["sha"]
    require(re.fullmatch(SHA, sha), "Invalid main revision.")
    return sha


def files(repo, sha):
    commit = gh(repo, "commits/" + sha)
    require(commit["sha"] == sha and 0 < len(commit["files"]) < 300, "Missing or excessive push diff.")
    return {p for f in commit["files"] for p in (f["filename"], f.get("previous_filename")) if p}


def checked_run(repo, sha, verify, *, image):
    """Run the trusted gate for this push. Only the image producer must always build."""
    requests = {}

    def api(path):
        if path not in requests:
            requests[path] = gh(repo, path)
            if "jobs" in requests[path]:
                require(all("self-hosted" in job["labels"] for job in requests[path]["jobs"]
                            if job.get("conclusion") == "success"), "Unexpected hosted job.")
        return requests[path]

    changed = files(repo, sha)
    if image:
        changed.add("deploy/app/Dockerfile")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            verify(api, sha, None, sha, changed)
    except SystemExit as exc:
        raise Hold(str(exc).removeprefix("HOLD. ")) from None
    runs = [r for value in requests.values() for r in value.get("workflow_runs", [])
            if r["head_sha"] == sha and r["event"] == "push" and r["head_branch"] == "main"]
    images = [r for r in runs if r["path"] == ".github/workflows/app-image.yml"]
    require(image or not images, "A newer web build needs its own verified Alpha.")
    matches = images if image else [r for r in runs if r["path"] == ".github/workflows/test.yml"]
    require(matches, "Missing required main check.")
    latest = max(matches, key=lambda row: row["id"])
    project = latest["repository"]
    require(project["private"] and project["full_name"] == repo
            and latest["actor"]["id"] == latest["triggering_actor"]["id"] == project["owner"]["id"]
            and latest["status"] == "completed" and latest["conclusion"] == "success",
            "Expected the owner's successful private main check.")
    run_id, attempt = int(latest["id"]), int(latest["run_attempt"])
    return api, run_id, attempt


def evidence(repo, sha, verify):
    api, run_id, attempt = checked_run(repo, sha, verify, image=True)
    jobs = api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    job, = [job for job in jobs if job["name"] == "check"]
    require({"self-hosted", "macOS"} <= set(job["labels"]) and job["conclusion"] == "success"
            and job["head_sha"] == sha, "Wrong image runner or revision.")
    return {"commit": sha, "run": run_id, "attempt": attempt, "job": int(job["id"])}


def unrelated(path):
    """Only reviewed paths outside the web build can carry approval forward."""
    return (path in {"AGENTS.md", "CLAUDE.md", "README.md", "releases/drill.json",
                     "scripts/pr_checks.py", "scripts/test_ci.py"}
            or path.startswith("ios/")
            or (path.startswith("docs/") and path.endswith(".md"))
            or (path.startswith("tests/") and path.endswith(".py")))


def web_tree(repo, sha):
    # A top-level Git tree entry covers every nested file, including its mode.
    roots = {"src", "deploy", "content-packs", ".claude", ".github", "pyproject.toml", "uv.lock"}
    tree = gh(repo, "git/trees/" + sha)
    entries = {item["path"]: (item["mode"], item["type"], item["sha"])
               for item in tree["tree"] if item["path"] in roots}
    require(tree["truncated"] is False and entries.keys() == roots
            and all(re.fullmatch(SHA, entry[2]) for entry in entries.values()),
            "Incomplete web source tree.")
    return entries


def same_website(repo, tested, main):
    """Prove ancestry and compare immutable commits, independently of CI path filters."""
    diff = gh(repo, f"compare/{tested}...{main}?per_page=1")
    require(diff["status"] == "ahead" and diff["ahead_by"] > 0 and diff["behind_by"] == 0
            and diff["base_commit"]["sha"] == diff["merge_base_commit"]["sha"] == tested
            and 0 < len(diff["files"]) < 300, "Inspect the full Alpha to main comparison.")
    for item in diff["files"]:
        paths = [item["filename"]]
        if item["status"] == "renamed" or "previous_filename" in item:
            paths.append(item.get("previous_filename", ""))
        require(item["status"] in {"added", "modified", "removed", "renamed"} and all(map(unrelated, paths)),
                "Change outside the reviewed paths. Test a fresh web Alpha.")
    require(web_tree(repo, tested) == web_tree(repo, main), "Website sources differ. Test a fresh web Alpha.")


def main_checks(repo, main, verify):
    _, run_id, attempt = checked_run(repo, main, verify, image=False)
    return run_id, attempt


def image_proof(repo, job):
    # Read privately. Never display, store or execute the log.
    raw = run(GH, "api", "--hostname", "github.com", "--method", "GET", "--allow-escape-sequences",
              f"repos/{repo}/actions/jobs/{job['job']}/logs")
    records = re.findall(r"(?m)^(?:[\dT:.-]+Z )?Verified web image (" + SHA + ") (" + ID + r")\r?$", raw)
    require(len(records) == 1 and records[0][0] == job["commit"], "No unique tested image receipt for this run.")
    return dict(job, digest=records[0][1])


def docker(*args, timeout=35):
    return run("/usr/local/bin/docker", "--context", "desktop-linux", *args, timeout=timeout)


def cluster(*args, timeout=35):
    return docker("exec", NODE, *args, timeout=timeout)


def kube(ns, *args):
    return cluster("kubectl", "--request-timeout=15s", "-n", ns, *args)


def node_image(commit):
    return cluster("crictl", "inspecti", "-o", "go-template", "--template", "{{.status.id}}", IMAGE + commit)


def check_node():
    require(docker("context", "inspect", "desktop-linux", "--format", "{{.Endpoints.docker.Host}}").startswith("unix://")
            and docker("inspect", "--type", "container", "--format",
                       '{{index .Config.Labels "foundation.local/managed"}} {{.State.Running}}', NODE) == "mac true",
            "Start the existing local cluster or inspect its identity.")


HOME_PATH = "local/course/home/workload"
TABLES_PATH = "local/course/tables/workload"
BETA_TABLES_PATH = "local/course/tables/beta"
HOME_PATHS = (HOME_PATH, BETA_TABLES_PATH)
TABLE_PATHS = (TABLES_PATH, BETA_TABLES_PATH)
SHARED_PATH = "local/database/daily-drill"  # the shared PostgreSQL, see local/database/README.md


def alpha_store(spec):
    """Where a privately pinned, deliberate selection keeps Alpha's records. None means its original database."""
    pins = {"alpha-tables.json": TABLES_PATH, "alpha-shared.json": SHARED_PATH}
    chosen = [name for name in pins if (BASE / name).exists() or (BASE / name).is_symlink()]
    if not chosen:
        return None
    require(len(chosen) == 1, "Two Alpha storage selections. Inspect before continuing.")
    path = BASE / chosen[0]
    source = spec["source"]
    choice = read(path.name)
    require(choice == {"revision": source["targetRevision"], "support": choice.get("support")}
            and re.fullmatch(SHA, str(choice.get("support")))
            and set(source) == {"repoURL", "targetRevision", "path", "kustomize"}
            and set(source["kustomize"]) == {"images"}
            and spec["syncPolicy"]["automated"].get("prune") is (pins[path.name] == SHARED_PATH),
            "Check Alpha storage selection, pin and pruning.")
    for component in ("login", "postgres"):
        support = json.loads(kube("argocd", "get", "applications.argoproj.io", ALPHA + "-" + component, "-o", "json"))
        spec_support = support["spec"]
        directory = "proxy" if component == "login" else "postgres"
        require(spec_support["source"] == {"repoURL": source["repoURL"], "targetRevision": choice["support"],
                                          "path": "local/course/" + directory}
                and spec_support["destination"] == spec["destination"]
                and spec_support["project"] == ALPHA + "-" + component
                and not spec_support.get("sources") and not spec_support["syncPolicy"]["automated"].get("prune")
                and spec_support["syncPolicy"]["automated"].get("selfHeal") is True
                and support["status"]["sync"]["revision"] == choice["support"]
                and support["status"]["sync"]["status"] == "Synced"
                and support["status"]["health"]["status"] == "Healthy",
                "Keep the existing Alpha login and recovery volume pinned.")
    return pins[path.name]


def shared_beta(repo, revision):
    """Opt into one reviewed pair of Argo sources. Never infer permission from the cluster."""
    path = BASE / "shared-home.json"
    if not path.exists() and not path.is_symlink():
        return False
    require(not path.is_symlink() and read(path.name) == {"revision": revision} and re.fullmatch(SHA, revision),
            "Check the approved shared website revision.")
    login = BETA + "-login"
    app = json.loads(kube("argocd", "get", "applications.argoproj.io", login, "-o", "json"))
    spec = app["spec"]
    source = spec["source"]
    sync = app["status"]["sync"]
    auto = spec["syncPolicy"]["automated"]
    require(spec["project"] == login and spec["destination"] == {
                "server": "https://kubernetes.default.svc", "namespace": BETA}
            and source == {"repoURL": repo, "targetRevision": revision, "path": "local/course/home/proxy"}
            and not spec.get("sources") and not app["metadata"].get("deletionTimestamp")
            and auto.get("enabled", True) is True and auto.get("selfHeal") is True and not auto.get("prune")
            and sync["status"] == "Synced" and sync["revision"] == revision
            and sync["comparedTo"]["source"] == source and app["status"]["health"]["status"] == "Healthy",
            "The shared sign-in must be healthy at the same reviewed revision.")
    return True


def selected(ns, config):
    require(ns in (ALPHA, BETA), "Unknown environment.")
    app = json.loads(kube("argocd", "get", "applications.argoproj.io", ns, "-o", "json"))
    spec = app["spec"]
    source = spec["source"]
    repo = config["foundation"]
    directory = "local/course/" + ("beta/" if ns == BETA else "") + "workload"
    if ns == ALPHA:
        directory = alpha_store(spec) or directory
    beta_pin = BASE / "beta-tables.json"
    beta_tables = ns == BETA and (beta_pin.exists() or beta_pin.is_symlink())
    if beta_tables:
        choice = read(beta_pin.name)
        require(choice == {"revision": source["targetRevision"], "support": choice.get("support")}
                and re.fullmatch(SHA, str(choice["support"])) and source["path"] == BETA_TABLES_PATH,
                "Check the private Beta storage pin.")
    if ns == BETA and shared_beta(repo, source["targetRevision"]):
        directory = BETA_TABLES_PATH if beta_tables else HOME_PATH
        require(set(source) == {"path", "repoURL", "targetRevision", "kustomize"}
                and set(source["kustomize"]) == {"images"} and not spec["syncPolicy"]["automated"].get("prune"),
                "Unexpected shared website overrides or automatic pruning.")
    require(spec["project"] == ns and spec["destination"] == {
                "server": "https://kubernetes.default.svc", "namespace": ns}
            and source["repoURL"] == repo and source["path"] == directory
            and re.fullmatch(SHA, source["targetRevision"]) and not spec.get("sources")
            and spec["syncPolicy"]["automated"].get("selfHeal") is True
            and spec["syncPolicy"]["automated"].get("enabled", True)
            and not app["metadata"].get("deletionTimestamp"), "Unexpected Argo target or sync settings.")
    image, = source["kustomize"]["images"]
    sha = image.removeprefix(OVERRIDE + IMAGE)
    require(re.fullmatch(SHA, sha) and image == OVERRIDE + IMAGE + sha, "Unrecognized Argo image override.")
    return app, sha


# Check the selected pod, not a mutable image tag. Return no filenames, data or settings.
HOME_CHECK = """
from drill.server.identity import entra_proxy
from drill.server.included_apps import SHOP, bundle
root = bundle()
if root is None or not callable(entra_proxy):
    raise SystemExit(1)
engine = ("three.core", "three.module", "GLTFLoader", "RoundedBoxGeometry", "Reflector", "BufferGeometryUtils")
for folder, paths in [(root, ("shopping.png", "play.png", "play/index.html", "play/drills.json")),
                      (root / "play", tuple(name + ".js" for name in engine)),
                      (SHOP, ("index.html", "list.css", "list.js"))]:
    for path in paths:
        item = folder / path
        if not item.is_file() or item.stat().st_size == 0:
            raise SystemExit(1)
print("ready")
"""


def live(ns, config, *, require_home=False):
    app, sha = selected(ns, config)
    sync = app["status"]["sync"]
    require(sync["status"] == "Synced" and app["status"]["health"]["status"] == "Healthy"
            and sync["revision"] == app["spec"]["source"]["targetRevision"]
            and sync["comparedTo"]["source"] == app["spec"]["source"], "Argo has not verified this selection.")
    pods = json.loads(kube(ns, "get", "pods", "-l", "app=course", "-o", "json"))["items"]
    require(len(pods) == 1, "Expected one live course pod.")
    pod = pods[0]
    status, = [c for c in pod["status"]["containerStatuses"] if c["name"] == "course"]
    digest = status["imageID"]
    require(not pod["metadata"].get("deletionTimestamp") and pod["status"]["phase"] == "Running"
            and status["ready"] and status["image"] == IMAGE + sha and re.fullmatch(ID, digest)
            and node_image(sha) == digest and kube(ns, "exec", pod["metadata"]["name"], "-c", "course",
                                                "--", "cat", ".drill-version") == sha,
            "Course readiness, embedded version or image ID does not match.")
    if require_home or app["spec"]["source"]["path"] in HOME_PATHS:
        try:
            result = kube(ns, "exec", pod["metadata"]["name"], "-c", "course", "--", "python", "-B", "-c", HOME_CHECK)
        except subprocess.SubprocessError:
            result = ""
        require(result == "ready", "Verify the shared sign-in code and private app bundle before promotion.")
    return {"commit": sha, "digest": digest, "config": app["spec"]["source"]["targetRevision"],
            "uid": app["metadata"]["uid"],
            **({"tables": True} if app["spec"]["source"]["path"] in TABLE_PATHS else {}),
            **({"shared_database": True} if app["spec"]["source"]["path"] == SHARED_PATH else {}),
            **({"shared_home": True} if app["spec"]["source"]["path"] in HOME_PATHS else {})}


def changed(repo, old, sha):
    if old == sha:
        return False
    data = gh(repo, f"compare/{old}...{sha}?per_page=1")
    require(data["status"] == "ahead" and data["behind_by"] == 0 and len(data["files"]) < 300,
            "Inspect the web change range before rolling out.")
    return any(p == root or p.startswith(root + "/") for file in data["files"]
               for p in (file["filename"], file.get("previous_filename", "")) for root in INPUTS)


def stage(candidate):
    """Local Docker to k3d, with no build, pull or registry write."""
    digest, sha = candidate["digest"], candidate["commit"]
    checked = "local.invalid/daily-drill-tested:{}-{}-{}".format(
        candidate["run"], candidate["attempt"], digest.split(":")[1])
    target = IMAGE + sha
    require(docker("image", "inspect", "-f", "{{.Id}}", checked) == digest, "Tested image ID changed.")
    existing = docker("image", "ls", "--no-trunc", "--format", "{{.ID}}", "--filter", "reference=" + target)
    require(existing in ("", digest), "Local release tag already refers to different content.")
    refs = json.loads(cluster("crictl", "images", "-o", "json"))["images"]
    imported = [row["id"] for row in refs if target in (row.get("repoTags") or [])]
    require(imported in ([], [digest]), "The cluster already knows a different image for this revision.")
    if not existing:
        docker("tag", digest, target)
    if not imported:
        run("/opt/homebrew/bin/k3d", "image", "import", target, "--cluster", "foundations", timeout=240)
    require(node_image(sha) == digest, "Imported image differs from the CI receipt.")


def health(ns):
    command = "course-check" if ns == ALPHA else "course-beta-verify"
    run(str(BASE / "local/cluster.sh"), command, timeout=540)


def backup(ns):
    path = BASE / "backups" / ns
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink() and not path.stat().st_mode & 0o077, "Check backup permissions.")
    archives = list(path.iterdir())  # a copy that was cut off is no backup, but it does take space
    require(sum(not x.name.startswith(".part.") for x in archives) < 12 and sum(x.stat().st_size for x in archives) < 2 * 1024**3,
            "Review local database backups before another rollout.")
    output = run("/usr/bin/env", "BACKUP=" + str(path), str(BASE / "local/cluster.sh"),
                 "course-backup" if ns == ALPHA else "course-beta-backup", timeout=240)
    target = Path(output.split("Backup written to ")[-1].strip())
    require(target.parent == path and target.stat().st_size > 0 and not target.stat().st_mode & 0o077,
            "Check the database backup.")
    return target.name


def replace(ns, config, old, new):
    """Compare the current Argo resource and change a single array element atomically."""
    app, sha = selected(ns, config)
    meta = app["metadata"]
    require(sha == old["commit"] and meta["uid"] == old["uid"]
            and app["spec"]["source"]["targetRevision"] == old["config"]
            and (app["spec"]["source"].get("path") in HOME_PATHS) == old.get("shared_home", False)
            and (app["spec"]["source"].get("path") in TABLE_PATHS) == old.get("tables", False)
            and (app["spec"]["source"].get("path") == SHARED_PATH) == old.get("shared_database", False)
            and node_image(new["commit"]) == new["digest"], "Deployment changed. Inspect before continuing.")
    path = "/spec/source/kustomize/images/0"
    ops = [{"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
           {"op": "test", "path": "/metadata/uid", "value": old["uid"]},
           {"op": "test", "path": path, "value": OVERRIDE + IMAGE + sha},
           {"op": "replace", "path": path, "value": OVERRIDE + IMAGE + new["commit"]}]
    kube("argocd", "patch", "applications.argoproj.io", ns, "--type=json", "-p", json.dumps(ops))


def wait_for(ns, config, expected):
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            ready = live(ns, config) == expected
        except (Hold, KeyError, ValueError, subprocess.SubprocessError):
            ready = False
        if ready:
            health(ns)
            require(live(ns, config) == expected, "Pod changed during verification.")
            return
        time.sleep(5)
    raise Hold("Rollout failed verification.")


def transition(ns, config, before, candidate, recheck):
    health(ns)
    name = backup(ns)
    require(live(ns, config) == before, "Previous selection moved.")
    after = dict(before, commit=candidate["commit"], digest=candidate["digest"])
    recheck()
    journal = dict(environment=ns, before=before, after=after, backup=name, candidate=candidate)
    save("pending.json", journal)
    try:
        replace(ns, config, before, after)
        wait_for(ns, config, after)
    except Exception as exc:
        # Restore only our own selection. Never touch storage or undo another operator's edit.
        try:
            _, current = selected(ns, config)
            if current == after["commit"]:
                replace(ns, config, after, before)
            wait_for(ns, config, before)
        except Exception:
            raise Hold("Rollout uncertain. Inspect pending.json and Argo before recovery.") from exc
        save("failed.json", journal)
        save("pending.json", {})
        raise Hold("Rollout failed. Previous image verified. Inspect before retrying.") from exc
    save(ns + ".json", journal)
    save("pending.json", {})
    return after


def check_source(config, job, *, newer=None):
    repo = config["repo"]
    expected = newer[0] if newer else job["commit"]
    require(head(repo) == expected, "Main advanced. Wait for its checks.")
    verify = runpy.run_path(str(BASE / "premerge.py"))["verify"]
    require(evidence(repo, job["commit"], verify) == {k: job[k] for k in ("commit", "run", "attempt", "job")},
            "CI was rerun. Recheck the image.")
    if newer:
        require(main_checks(repo, expected, verify) == newer[1], "Main checks were rerun. Check again.")
    require(head(repo) == expected, "Main advanced during verification.")


@contextlib.contextmanager
def queued_slot(label):
    # The controller lock covers the wait. A second timer cannot queue the same build.
    guard = runpy.run_path(str(BASE / "mac_job.py"))
    folder = guard["directory"]()
    stats = guard["RunStats"](folder, [], "docker", "course")
    message(label + " eligible. Waiting for the shared Mac slot.")
    try:
        fd = stats.acquire(folder, seconds=guard["WAIT"], nested=False)
    except SystemExit as exc:
        raise Hold("Mac queue timed out or resources are low. No rollout started.") from exc
    outcome = "controller_error"
    try:
        yield
        outcome = "controller_finished"
    finally:
        os.close(fd)
        stats.finish(outcome)


@contextlib.contextmanager
def slot():
    guard = runpy.run_path(str(BASE / "mac_job.py"))
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(guard["controller_job"](guard["directory"](), "docker", "course"))
        except SystemExit as exc:
            raise Hold("Mac busy or short of resources. Waiting for a later check.") from exc
        yield


def promote(config, main, current, record, approval):
    repo, tested = config["repo"], current["commit"]
    require(approval == (tested, current["digest"]) and current == record.get("after"),
            "Approval does not match the verified Alpha.")
    verify = runpy.run_path(str(BASE / "premerge.py"))["verify"]
    candidate = image_proof(repo, evidence(repo, tested, verify))
    require(record.get("candidate") == candidate and candidate["digest"] == current["digest"]
            and candidate["commit"] == tested, "Alpha receipt or image check changed.")
    require(read("failed.json").get("candidate") != candidate, "This rollout failed. Inspect and rerun CI.")
    newer = None
    if main != tested:
        same_website(repo, tested, main)
        newer = (main, main_checks(repo, main, verify))
    require(head(repo) == main, "Main advanced during verification.")
    target = live(BETA, config)
    if (target["commit"], target["digest"]) == approval:
        return "Beta already runs the approved image."

    def recheck():
        check_source(config, candidate, newer=newer)
        require(not read("pending.json") and read("failed.json").get("candidate") != candidate
                and read(ALPHA + ".json") == record, "Release records changed during promotion.")
        require(live(ALPHA, config, require_home=target.get("shared_home", False)) == current,
                "Alpha changed during promotion.")

    with queued_slot("Beta"):
        recheck()
        require(live(BETA, config) == target, "Beta moved while waiting for the Mac.")
        health(ALPHA)
        transition(BETA, config, target, candidate, recheck)
    return "Beta verified. " + tested + " " + candidate["digest"]


def process(config, action, approval=None):
    require(not read("pending.json"), "Unfinished deployment. Inspect the recorded target and restore it first.")
    check_node()
    repo = config["repo"]
    sha = head(repo)
    current = live(ALPHA, config)
    record = read(ALPHA + ".json")
    if action == "promote":
        return promote(config, sha, current, record, approval)
    if current["commit"] == sha:
        if record.get("after") == current:
            if read(BETA + ".json").get("candidate") == record.get("candidate"):
                return "Alpha and Beta confirmed at " + sha + "." if live(BETA, config)["digest"] == current["digest"] else "HOLD. Beta changed."
            return "Alpha verified. Awaiting owner approval. " + sha + " " + current["digest"]
        return "Existing Alpha matches main without a promotion receipt. No change."
    if not changed(repo, current["commit"], sha):
        return "No web build inputs changed since " + current["commit"] + "."
    verify = runpy.run_path(str(BASE / "premerge.py"))["verify"]
    job = evidence(repo, sha, verify)
    candidate = image_proof(repo, job)
    require(head(repo) == sha, "Main advanced. Waiting for a new image.")
    require(read("failed.json").get("candidate") != candidate, "This rollout failed. Inspect and rerun CI.")
    if action == "plan":
        return "Eligible for Alpha. " + sha + " " + candidate["digest"]
    require(action == "poll", "Unexpected release mode.")
    with queued_slot("Alpha"):
        # A newer push, a rerun or another operator may have changed the target during the wait.
        check_source(config, candidate)
        require(live(ALPHA, config) == current, "Alpha moved while waiting for the Mac.")
        stage(candidate)
        transition(ALPHA, config, current, candidate, lambda: check_source(config, candidate))
    return "Alpha verified. Awaiting owner approval. " + sha + " " + candidate["digest"]


def restore(config):
    """Operator recovery after an interrupted patch. Never finish a promotion implicitly."""
    pending = read("pending.json")
    require(pending, "No interrupted rollout.")
    ns, before, after = pending["environment"], pending["before"], pending["after"]
    require(ns in (ALPHA, BETA), "Unknown environment.")
    with slot():
        check_node()
        app, sha = selected(ns, config)
        require(app["metadata"]["uid"] == before["uid"] and sha in (before["commit"], after["commit"]),
                "Selection moved. Inspect Argo manually.")
        if sha == after["commit"]:
            replace(ns, config, after, before)
        wait_for(ns, config, before)
        save("failed.json", pending)
        save("pending.json", {})
    return "Previous web image verified. No data restored."


def message(result):
    prior = read("status.json")
    save("status.json", {"checked": datetime.now(timezone.utc).isoformat(), "result": result})
    if prior.get("result") != result:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            run("/usr/bin/osascript", "-e",
                'display notification "Check the local web release status." with title "Daily Drill web status changed"',
                timeout=8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for command in ("plan", "poll", "status"):
        sub.add_parser(command)
    promote = sub.add_parser("promote")
    promote.add_argument("commit")
    promote.add_argument("digest")
    promote.add_argument("--owner-approved", action="store_true", required=True)
    sub.add_parser("restore").add_argument("--owner-approved", action="store_true", required=True)
    args = parser.parse_args()
    require(sys.platform == "darwin" and not os.getenv("GITHUB_ACTIONS") and not os.getenv("CI")
            and not os.getenv("DOCKER_HOST") and not os.getenv("DOCKER_CONTEXT")
            and HERE == BASE and BASE.stat().st_uid == os.getuid() and not BASE.stat().st_mode & 0o077,
            "Run the installed controller locally on this Mac.")
    if args.action == "status":
        for name in ("status", ALPHA, BETA, "pending", "failed"):
            row = read(name + ".json")
            if row:
                print(name, row.get("checked", ""), row.get("result", row.get("candidate")))
        return
    if args.action in ("promote", "restore"):
        require(sys.stdin.isatty() and args.owner_approved, "Explicit owner approval and a local terminal required.")
    with (BASE / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = read("config.json")
        require(re.fullmatch(r"[\w.-]+/[\w.-]+", config["repo"]), "Invalid repository mapping.")
        try:
            if args.action == "restore":
                result = restore(config)
            else:
                approval = (args.commit, args.digest) if args.action == "promote" else None
                result = process(config, args.action, approval)
        except (Hold, OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            result = "HOLD. " + (str(exc) if isinstance(exc, Hold) else
                                 "Cannot verify GitHub, the local cluster or the deployment. Check local state.")
            if args.action in ("poll", "promote"):
                message(result)
            if args.action == "poll":
                print(result)
                return
            raise Hold(result) from None
        if args.action != "plan":
            message(result)
        print(result)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Hold as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        sys.exit("Controller unavailable or busy. Inspect local status.")
