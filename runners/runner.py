#!/usr/bin/env python3
"""Match a private job to a one-job Apple VM or a trusted manual Docker build."""

import argparse
import datetime
import fcntl
import contextlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import signal
import subprocess
import sys

IMAGE = "foundations-runner:2.339.1-tools1"
STATE = Path.home() / "Library/Application Support/foundations-runners"
LEASE = STATE / "active.json"
LABEL = "foundations.disposable=true"
# Installed controllers carry a reviewed sibling copy. Never load code from a job checkout.
GUARD_FILE = STATE / "mac_job.py" if Path(__file__).resolve().parent == STATE else (
    Path(__file__).resolve().parents[1] / "tools/mac_job.py"
)
_guard = runpy.run_path(str(GUARD_FILE))
MIN_FREE = _guard["MIN_FREE"]
SLOT_DIR = _guard["directory"]
TIMEOUT = 100 * 60
TARGET = re.compile(r"([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+):([A-Za-z0-9_-]+\.ya?ml):((?:docker[+])?[A-Za-z0-9_-]+(?:=[^:\r\n]+)?)")
VM_NAME = re.compile(r"apple-ci-[0-9a-f]{16}")


def log(message):
    line = f"{datetime.datetime.now().astimezone().isoformat(timespec='seconds')} {message}"
    print(line, flush=True)
    path = STATE / "history"
    lines = path.read_text().splitlines()[-99:] if path.exists() else []
    path.write_text("\n".join(lines + [line]) + "\n")


def api(path, method="GET", body=None):
    # Never pass a host token, JIT configuration or API response on a command line or into logs.
    args = ["gh", "api", "--hostname", "github.com", "--method", method, path]
    if body is not None:
        args += ["--input", "-"]
    result = subprocess.run(args, text=True, capture_output=True, timeout=30,
                            input=json.dumps(body) if body is not None else None)
    if result.returncode:
        if method == "DELETE" and "HTTP 404" in result.stderr:
            return None
        status = re.search(r"HTTP \d{3}", result.stderr)
        raise RuntimeError(f"GitHub {method} failed ({status[0] if status else 'check gh auth status or network'})")
    return json.loads(result.stdout) if result.stdout.strip() else None


def parse(target):
    match = TARGET.fullmatch(target)
    if not match or match[2] in (".", ".."):
        raise ValueError("Use owner/repository:workflow.yml:[docker+]job-id[=display name]")
    return f"{match[1]}/{match[2]}", match[3], match[4]


def private(repo):
    data = api(f"repos/{repo}")
    if not data["private"] or data["full_name"] != repo or data["owner"]["type"] != "User":
        raise RuntimeError("Expected a private personal repository with its current canonical name")
    return data["default_branch"]


def eligible(run, repo, workflow):
    return (
        run["status"] in ("queued", "in_progress")
        and run.get("event") in ("pull_request", "push", "schedule", "workflow_dispatch")
        and run.get("path") == ".github/workflows/" + workflow
        and run["repository"]["private"] is True
        and run["repository"]["full_name"] == repo
        and (run.get("head_repository") or {}).get("full_name") == repo
        and (run.get("actor") or {}).get("login") == repo.split("/")[0]
        and (run.get("triggering_actor") or {}).get("login") == repo.split("/")[0]
    )


def routes(targets):
    by_repo = {}
    for target in targets:
        repo, workflow, job = parse(target)
        by_repo.setdefault(repo, {}).setdefault(workflow, set()).add(job)
    return by_repo


def waiting(repo, workflows):
    """Fetch active runs per repository, independent of its number of workflows."""
    paused = (STATE / "vm-paused").exists()
    if paused and not any(job.startswith("docker+") for jobs in workflows.values() for job in jobs):
        return None
    path = f"repos/{repo}/actions"
    # Prefer the oldest visible run in each page. Distinct commits can belong to different PRs.
    runs = (run for status in ("queued", "in_progress")
            for run in sorted(api(f"{path}/runs?status={status}&per_page=50")["workflow_runs"],
                              key=lambda item: int(item["id"])))
    for run in runs:
        workflow = (run.get("path") or "").split("/")[-1]
        if workflow not in workflows or not eligible(run, repo, workflow):
            continue
        number, attempt = int(run["id"]), int(run["run_attempt"])
        prefix = f"apple-job-{number}-{attempt}"
        for job in api(f"{path}/runs/{number}/attempts/{attempt}/jobs?per_page=100")["jobs"]:
            if job["status"] != "queued":
                continue
            for spec in workflows[workflow]:
                native = spec.startswith("docker+")
                if not native and (paused or (STATE / "vm-paused").exists()):
                    continue
                key, _, display = spec.removeprefix("docker+").partition("=")
                if job["name"] != (display or key):
                    continue
                # Original single-job workflows use the shorter run label.
                label = prefix if len(workflows[workflow]) == 1 and not native else f"{prefix}-{key}"
                labels = ["self-hosted", "apple-docker" if native else "apple-vm", label]
                if set(job["labels"]) != set(labels):
                    continue
                if native:
                    # Never give a pull request or an old ref access to Docker Desktop.
                    if run["event"] != "workflow_dispatch":
                        continue
                    branch = private(repo)
                    if run.get("head_branch") != branch:
                        continue
                    if api(f"repos/{repo}/branches/{branch}")["commit"]["sha"] != run.get("head_sha"):
                        continue
                return repo, labels
    return None


def dispatch(targets):
    """Called under the controller lock. Advance before startup, even if the VM fails."""
    projects = routes(targets)
    order = list(projects)
    cursor = STATE / "last-project"
    try:
        start = order.index(cursor.read_text().strip()) + 1
    except (FileNotFoundError, ValueError):
        start = 0
    problems = []
    for repo in order[start:] + order[:start]:
        try:
            pending = waiting(repo, projects[repo])
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            log(f"Could not read the queue for {repo}. Retrying next poll.")
            problems.append(str(error))
            continue
        if pending:
            # Advance only on admission. A busy machine costs no project its turn.
            kind = "docker" if "apple-docker" in pending[1] else "vm"
            with contextlib.ExitStack() as stack:
                try:
                    stack.enter_context(_guard["controller_job"](SLOT_DIR(), kind, repo))
                except SystemExit as exc:
                    log(f"{exc} Job left queued.")
                    return
                temp = cursor.with_suffix(".new")
                temp.write_text(repo + "\n")
                temp.replace(cursor)
                serve(*pending)
            return
    if problems:
        raise RuntimeError(problems[0])


def engine():
    if subprocess.run(["container", "system", "status"], timeout=15, capture_output=True).returncode:
        subprocess.run(["container", "system", "start", "--disable-kernel-install"],
                       timeout=60, capture_output=True, check=True)


def image_id():
    result = subprocess.check_output(["container", "image", "inspect", IMAGE], text=True, timeout=20)
    return json.loads(result)[0]["id"]


def guest(name, config):
    # The image runs the firewall first, then irrevocably drops privileges.
    cmd = ["container", "run", "--rm", "--progress", "none", "--name", name, "--label", LABEL,
           "--cpus", "2", "--memory", "5G", "--cap-add", "NET_ADMIN",
           "-i", IMAGE, "listen" if config else "test"]
    env = {key: os.environ[key] for key in ("HOME", "PATH", "USER", "TMPDIR") if key in os.environ}
    result = subprocess.run(cmd, input=config + "\n", text=True, env=env, timeout=TIMEOUT,
                            stdout=subprocess.DEVNULL if config else None,
                            stderr=subprocess.DEVNULL if config else None)
    if result.returncode:
        raise RuntimeError(f"Guest exited with status {result.returncode}. Check Actions and run the local test.")


def docker_job(name, config):
    """Trusted owner dispatch only. A clean home is hygiene, not VM isolation."""
    root = STATE / name
    root.mkdir(mode=0o700)
    home = root / "home"
    home.mkdir()
    source = Path((STATE / "mac-tools").read_text().strip())
    # Clone binaries only. Never inherit an existing registration, .env or work directory.
    for folder in ("bin", "externals"):
        subprocess.run(["/bin/cp", "-cR", str(source / folder), str(root)], check=True)
    (home / ".docker").mkdir()
    plugin = home / ".docker/cli-plugins"
    plugin.mkdir()
    (plugin / "docker-buildx").symlink_to(Path.home() / ".docker/cli-plugins/docker-buildx")
    env = {"HOME": str(home), "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
           "LANG": "en_US.UTF-8", "ACTIONS_RUNNER_INPUT_JITCONFIG": config,
           "DOCKER_HOST": "unix://" + str(Path.home() / ".docker/run/docker.sock"),
           "AZURE_CONFIG_DIR": str(home / ".azure")}
    command = "run" if config else "--version"
    with subprocess.Popen([str(root / "bin/Runner.Listener"), command], cwd=root, env=env,
                          start_new_session=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            if _guard["wait_for_tests"](proc, timeout=TIMEOUT):
                raise RuntimeError("Local Docker listener failed. Check Actions.")
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            raise


def containers():
    return subprocess.check_output(
        ["container", "list", "--all", "--quiet", "--label", LABEL],
        timeout=20, text=True).splitlines()


def cleanup():
    if not LEASE.exists():
        return
    info = json.loads(LEASE.read_text())
    name, repo = info["name"], info["repo"]
    if not VM_NAME.fullmatch(name) or parse(repo + ":check.yml:check")[0] != repo:
        raise ValueError("Invalid runner record")
    # Only touch our random name, even after an interrupted run.
    engine()
    if name in containers():
        subprocess.run(["container", "delete", "--force", name], check=True, timeout=60)
    if (STATE / name).exists():
        shutil.rmtree(STATE / name)
    path = f"repos/{repo}/actions/runners"
    for runner in api(f"{path}?per_page=100")["runners"]:
        if runner["name"] == name:
            api(f"{path}/{int(runner['id'])}", "DELETE")
    LEASE.unlink()
    log(f"Retired {name}")


def serve(repo, labels):
    private(repo)
    if shutil.disk_usage(STATE).free < MIN_FREE:
        raise RuntimeError("Less than 20 GiB free. Leave the job queued.")
    engine()
    if image_id() != (STATE / "image-id").read_text().strip():
        raise RuntimeError("Runner image changed. Check and reinstall the service.")
    # A pause may have arrived during the checks above. Do not register a new VM.
    if "apple-vm" in labels and (STATE / "vm-paused").exists():
        return
    name = "apple-ci-" + secrets.token_hex(8)
    with LEASE.open("x") as record:
        json.dump({"repo": repo, "name": name}, record)
    try:
        data = api(f"repos/{repo}/actions/runners/generate-jitconfig", "POST",
                   {"name": name, "runner_group_id": 1, "work_folder": "_work", "labels": labels})
        if data["runner"]["name"] != name:
            raise RuntimeError("Unexpected runner name")
        log(f"Starting {name} for {repo} {labels[-1]}")
        listener = docker_job if "apple-docker" in labels else guest
        listener(name, data["encoded_jit_config"])
        log(f"Listener exited for {name}. See GitHub Actions for the job result.")
    finally:
        cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("once", "cleanup", "test"))
    parser.add_argument("targets", nargs="*")
    args = parser.parse_args()
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another check or job is active.")
            return
        cleanup()
        if args.action == "cleanup":
            return
        if args.action == "test":
            with _guard["slot"](SLOT_DIR(), seconds=0, nested=True):
                engine()
                return guest("apple-test-" + secrets.token_hex(8), "")
        if not args.targets:
            parser.error("Provide at least one private repository target")
        dispatch(args.targets)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        # No stdout from GitHub or from the guest is copied to persistent logs.
        log(str(exc) if isinstance(exc, RuntimeError) else f"Runner interrupted ({type(exc).__name__})")
        sys.exit(1)
