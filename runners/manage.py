#!/usr/bin/env python3
"""Install a reviewed copy of the controller as a per-user Mac login agent."""

import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess

from runner import STATE, LEASE, routes, private, api, image_id, engine

LABEL = "local.foundations.apple-runner"
DOMAIN = f"gui/{os.getuid()}"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
SCRIPT = STATE / "runner.py"
HISTORY = STATE / "history"


def ctl(*args):
    subprocess.run(["launchctl", *args], check=True)


def loaded():
    return subprocess.run(["launchctl", "print", DOMAIN + "/" + LABEL], capture_output=True).returncode == 0


def stop():
    if LEASE.exists():
        raise SystemExit("A runner has a lease. Let it finish before stopping or reinstalling.")
    if loaded():
        ctl("bootout", DOMAIN + "/" + LABEL)
    PLIST.unlink(missing_ok=True)


def install(targets, mac_tools):
    if not targets:
        raise SystemExit("Provide owner/repo:workflow.yml:job-name for each job.")
    owner = api("user")["login"]
    if any(":docker+" in t for t in targets):
        if not mac_tools or not (mac_tools / "bin/Runner.Listener").is_file():
            raise SystemExit("Provide --mac-tools pointing to a trusted local runner installation.")
        if not (Path.home() / ".docker/cli-plugins/docker-buildx").is_file():
            raise SystemExit("Docker Desktop buildx is required.")
    for repo, workflows in routes(targets).items():
        if repo.split("/")[0] != owner:
            raise SystemExit("Choose your own private repository.")
        private(repo)
        for workflow in workflows:
            api(f"repos/{repo}/actions/workflows/{workflow}")
    engine()
    digest = image_id()
    source = Path(__file__).with_name("runner.py")
    subprocess.run(["/opt/homebrew/bin/python3", "-I", source, "test"], check=True)
    stop()
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    PLIST.parent.mkdir(exist_ok=True, parents=True)
    if mac_tools:
        (STATE / "mac-tools").write_text(str(mac_tools.resolve()))
    (STATE / "targets.json").write_text(json.dumps(targets, indent=2) + "\n")
    shutil.copyfile(source.resolve().parents[1] / "tools/mac_job.py", STATE / "mac_job.py")
    shutil.copyfile(source, SCRIPT)
    (STATE / "image-id").write_text(digest)
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL, "RunAtLoad": True, "StartInterval": 60, "ProcessType": "Background",
        "ProgramArguments": ["/opt/homebrew/bin/python3", "-I", str(SCRIPT), "once", *targets],
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                 "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
    }))
    ctl("bootstrap", DOMAIN, str(PLIST))
    print("Installed. The Mac checks for queued jobs at login and every minute.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets-file", type=Path, help="Reviewed JSON list of private targets")
    parser.add_argument("--mac-tools", type=Path)
    parser.add_argument("action", choices=("install", "status", "stop"))
    parser.add_argument("targets", nargs="*")
    args = parser.parse_args()
    if args.action == "install":
        targets = json.loads(args.targets_file.read_text()) if args.targets_file else []
        if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
            parser.error("Expected a JSON list of private targets")
        install(targets + args.targets, args.mac_tools)
    elif args.action == "stop":
        stop()
        print("Stopped. Disable APPLE_VM in each repository before queuing new jobs.")
    else:
        print("Login agent:", "loaded" if loaded() else "stopped")
        print("Runner record:", "present" if LEASE.exists() else "none")
        if HISTORY.exists():
            print("\n".join(HISTORY.read_text().splitlines()[-6:]))


if __name__ == "__main__":
    main()
