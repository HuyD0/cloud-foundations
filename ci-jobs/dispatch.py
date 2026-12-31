#!/usr/bin/env python3
"""Start at most one manual Azure worker for an approved private main check."""
import argparse
import fcntl
import json
import os
import re
import runpy
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STATE = Path.home() / "Library/Application Support/foundations-runners/azure"
trusted = runpy.run_path(str(ROOT / "runners/runner.py"))
api = trusted["api"]
SETTINGS = json.loads((ROOT / "settings.json").read_text())
SUFFIX = f"ci-{SETTINGS['environment']}-{SETTINGS['location']}"
NAME = "caj-" + SUFFIX
GROUP = "rg-" + SUFFIX
IMAGE = "ghcr.io/actions/actions-runner@sha256:f27b6b17cac3d21c17d5c04f785d5230fae2f5d728c1aecb2038bbcf2ad3eae7"
MINUTES = 15
# Half the monthly grant, assuming no other CI launcher. No automatic refunds.
LOCAL_LIMIT = 750


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def queued(repo, run_id, sha):
    require(repo.split("/")[0] == SETTINGS["github_owner"], "Expected the configured repository owner.")
    require(trusted["private"](repo) == "main", "Expected a private personal main repository.")
    root = f"repos/{repo}"
    run = api(f"{root}/actions/runs/{run_id}")
    require(trusted["eligible"](run, repo, "pilot.yml") and run["event"] == "workflow_dispatch"
            and run["head_branch"] == "main" and run["head_sha"] == sha
            and api(root + "/branches/main")["commit"]["sha"] == sha,
            "Require an owner dispatch at the exact approved current main.")
    attempt = run["run_attempt"]
    label = f"ci-aca-{run_id}-{attempt}"
    jobs = api(f"{root}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    require(len(jobs["jobs"]) == jobs["total_count"], "Incomplete job list.")
    eligible = [j for j in jobs["jobs"] if j["name"] == "container" and j["status"] == "queued"
                and set(j["labels"]) == {"self-hosted", label}]
    require(len(eligible) == 1 and len(jobs["jobs"]) == 1,
            "Need the single reviewed container job with inline security checks.")
    return label


def az(*args, secret=None):
    # Azure CLI expands @- from stdin. Never put the JIT payload in argv or stdout.
    command = ["az", "containerapp", "job", *args, "-n", NAME, "-g", GROUP,
               "--subscription", SETTINGS["subscription_id"], "--only-show-errors",
               "--output", "none" if secret is not None else "json"]
    result = subprocess.run(command, input=secret, capture_output=True, text=True, timeout=120,
                            env={**os.environ, "AZURE_CORE_COLLECT_TELEMETRY": "no",
                                 "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no"})
    require(result.returncode == 0, "Azure job operation failed. Check the job before retrying.")
    return json.loads(result.stdout) if secret is None else None


def validate(job, executions):
    p = job["properties"]
    c, t = p["configuration"], p["template"]
    expected = (f"/subscriptions/{SETTINGS['subscription_id']}/resourceGroups/{GROUP}"
                f"/providers/Microsoft.App/managedEnvironments/cae-{SUFFIX}")
    require(p["environmentId"].lower() == expected.lower() and p["provisioningState"] == "Succeeded"
            and p["workloadProfileName"] == "Consumption" and (job.get("identity") or {}).get("type") in (None, "None")
            and c["triggerType"] == "Manual" and c["replicaTimeout"] == MINUTES * 60
            and c["replicaRetryLimit"] == 0 and c["manualTriggerConfig"]["parallelism"] == 1
            and c["manualTriggerConfig"]["replicaCompletionCount"] == 1
            and not c.get("registries") and [s["name"] for s in c["secrets"]] == ["jit"]
            and not t.get("volumes") and not t.get("initContainers") and len(t["containers"]) == 1,
            "Worker policy changed. Inspect the Terraform plan.")
    container = t["containers"][0]
    require(container["image"] == IMAGE and container["command"] == ["/bin/bash", "-ec"]
            and container["args"] == [(HERE / "start.sh").read_text()]
            and container["resources"]["cpu"] == 2 and container["resources"]["memory"] == "4Gi"
            and len(container["env"]) == 1 and container["env"][0]["name"] == "CI_JIT"
            and container["env"][0]["secretRef"] == "jit",
            "Unexpected runner, bootstrap or resources.")
    require(isinstance(executions, list) and all(
        e["properties"]["status"] in {"Succeeded", "Failed", "Stopped"} for e in executions),
        "An execution may still be running.")


def reserve(folder, label, available, now):
    require(MINUTES <= available <= 1500, "Verify remaining shared allowance before dispatch.")
    month = now.strftime("%Y-%m")
    path = folder / (month + ".json")
    labels = json.loads(path.read_text()) if path.exists() else []
    require(isinstance(labels, list) and label not in labels and (len(labels) + 1) * MINUTES <= LOCAL_LIMIT,
            "Duplicate attempt or local monthly limit reached.")
    # Write first. A crash, timeout or cancelled job still consumes the reservation.
    with path.open("w") as f:
        json.dump([*labels, label], f)
        f.flush()
        os.fsync(f.fileno())


def cancel_failed_run(repo, run_id, sha, label, runner_id):
    """Only a terminal Azure failure can strand this exact manual attempt."""
    path = f"repos/{repo}/actions/runs/{run_id}"
    info = api(path)
    if info["status"] == "completed":
        return
    attempt = info["run_attempt"]
    require(trusted["eligible"](info, repo, "pilot.yml") and info["event"] == "workflow_dispatch"
            and info["head_branch"] == "main" and info["head_sha"] == sha
            and label == f"ci-aca-{run_id}-{attempt}", "Manual attempt changed. Check GitHub.")
    page = api(f"{path}/attempts/{attempt}/jobs?per_page=100")
    active = [job for job in page["jobs"] if job["status"] != "completed"]
    require(len(page["jobs"]) == page["total_count"] and len(active) == 1
            and active[0]["name"] == "container" and set(active[0]["labels"]) == {"self-hosted", label}
            and (active[0].get("runner_id") == runner_id or
                 (active[0]["status"] == "queued" and not active[0].get("runner_id"))),
            "Could not isolate the failed test. Check GitHub.")
    try:
        api(path + "/cancel", "POST")
    except RuntimeError:
        # Completion can race the request. Never cancel a replacement attempt.
        if api(path)["status"] != "completed":
            raise


def remove_runner(repo, runner_id, label):
    """GitHub can still report a disconnected runner busy for several minutes."""
    base = f"repos/{repo}/actions/runners"
    for poll in range(28):
        if poll:
            time.sleep(15)
        page = api(base + "?per_page=100")
        require(len(page["runners"]) == page["total_count"], "Incomplete runner list.")
        registered = [r for r in page["runners"] if r["id"] == runner_id]
        if not registered:
            return
        runner, = registered
        require(runner["name"] == label, "Runner ownership changed.")
        if runner["status"] != "offline" or runner["busy"] is not False:
            continue
        try:
            api(f"{base}/{runner_id}", "DELETE")
        except RuntimeError as error:
            if "HTTP 422" not in str(error):
                raise
            # Verify ownership and idleness again before retrying a busy response.
    raise RuntimeError("Check the one-use registration in GitHub. Never delete a busy runner.")


def cleanup(repo, run_id, sha, label, runner_id, state):
    # Attempt each independent cleanup even if a service is temporarily unavailable.
    pending = []
    try:
        az("secret", "set", "--secrets", "@-", secret="jit=disabled")
        require(az("secret", "show", "--secret-name", "jit").get("value") == "disabled",
                "Unverified credential reset.")
    except Exception:
        pending.append("credential reset")
    if state in {"Failed", "Stopped"}:
        try:
            cancel_failed_run(repo, run_id, sha, label, runner_id)
        except Exception:
            pending.append("manual cancellation")
    try:
        remove_runner(repo, runner_id, label)
    except Exception:
        pending.append("runner removal")
    if pending:
        raise RuntimeError("Check " + ", ".join(pending) + " before another launch.")


def preflight(stream, repo, sha, label):
    """A trusted local check sends only the binding, never its private inputs."""
    require(not stream.isatty(), "Pipe the application privacy check into this command.")
    try:
        proof = json.loads(stream.read(1025))
    except ValueError:
        raise RuntimeError("Missing local privacy check.") from None
    require(proof == {"repo": repo, "sha": sha, "label": label, "privacy": "passed"},
            "Local check did not match this repository, commit and attempt.")


def launch(repo, run_id, sha, available):
    label = queued(repo, run_id, sha)
    preflight(sys.stdin, repo, sha, label)
    validate(az("show"), az("execution", "list"))
    reserve(STATE, label, available, datetime.now(timezone.utc))
    base = f"repos/{repo}/actions/runners"
    jit = api(base + "/generate-jitconfig", "POST", {
        "name": label, "runner_group_id": 1, "labels": ["self-hosted", label], "work_folder": "_work"})
    runner_id = int(jit["runner"]["id"])
    state = None
    try:
        az("secret", "set", "--secrets", "@-", secret="jit=" + jit["encoded_jit_config"])
        require(queued(repo, run_id, sha) == label, "The approved attempt changed before startup.")
        execution = az("start")
        print("Execution requested. GitHub must report the final test result.", flush=True)
        # Keep the registration through startup. Never start a second copy on a timeout.
        deadline = time.monotonic() + MINUTES * 60 + 180
        while time.monotonic() < deadline:
            time.sleep(15)
            state = az("execution", "show", "--job-execution-name", execution["name"])["properties"]["status"]
            if state in {"Succeeded", "Failed", "Stopped"}:
                require(state == "Succeeded", f"Azure execution {state}. Check the manual test in GitHub.")
                return
        raise RuntimeError("Execution status uncertain. Check Azure and GitHub before any retry.")
    finally:
        failed = sys.exc_info()[0] is not None
        try:
            cleanup(repo, run_id, sha, label, runner_id, state)
        except RuntimeError as error:
            if not failed:
                raise
            # Retain the original error as the cause of this failed comparison.
            print(f"Cleanup incomplete. {error}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", help="owner/private-repository")
    parser.add_argument("run", type=int)
    parser.add_argument("sha", help="reviewed full commit on main")
    parser.add_argument("--remaining-minutes", type=int, default=0)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--approve-one", action="store_true")
    mode.add_argument("--label-only", action="store_true")
    args = parser.parse_args()
    require(not os.getenv("GITHUB_ACTIONS") and not os.getenv("CI"), "Run only on the trusted Mac.")
    require(re.fullmatch(r"[\w-]+/[\w.-]+", args.repo) and args.repo.split("/")[1] not in (".", "..")
            and args.run > 0 and re.fullmatch(r"[a-f0-9]{40}", args.sha), "Check repo, run number and SHA.")
    if not args.approve_one:
        label = queued(args.repo, args.run, args.sha)
        print(label if args.label_only else label + " eligible. No registration or execution requested.")
        return
    require(sys.platform == "darwin", "Start an approved execution only from the trusted Mac.")
    require(MINUTES <= args.remaining_minutes <= 1500, "Check both available grants before starting.")
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "dispatch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        launch(args.repo, args.run, args.sha, args.remaining_minutes)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"Hold: {error}")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        sys.exit("Hold: verify the worker, clear its registration and check both services before retrying.")
