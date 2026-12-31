"""Install or audit the Mac web release controller from trusted local sources."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile

HOME = Path.home()
BASE = HOME / "Library/Application Support/foundations-web"
LABEL = "local.foundations.course-alpha"
PLIST = HOME / "Library/LaunchAgents" / (LABEL + ".plist")
DOMAIN = "gui/" + str(os.getuid())
SOURCE = Path(__file__).resolve().parents[2]


def require(ok, why):
    if not ok:
        raise SystemExit(why)


def active():
    return subprocess.run(["launchctl", "print", DOMAIN + "/" + LABEL], capture_output=True).returncode == 0


def spec():
    return {"Label": LABEL, "ProcessType": "Background", "StartInterval": 600,
            "ProgramArguments": ["/opt/homebrew/bin/python3", "-IB", str(BASE / "release.py"), "poll"],
            "WorkingDirectory": str(BASE), "Umask": 0o077,
            "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                     "GIT_TERMINAL_PROMPT": "0", "GH_NO_UPDATE_NOTIFIER": "1",
                                     "GH_PROMPT_DISABLED": "1", "CHECKPOINT_DISABLE": "1"}}


def put(path, data, audit, mode=0o600):
    require(not path.is_symlink(), "Unexpected link. Review " + str(path))
    if path.is_file() and path.read_bytes() == data and path.stat().st_mode & 0o777 == mode:
        return
    require(not audit, "Check installed copy " + str(path))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
    os.chmod(out.name, mode)
    os.replace(out.name, path)


def project(path):
    repo = subprocess.check_output(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
                                   cwd=path, text=True, timeout=25).strip()
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo), "Expected a GitHub repository.")
    return repo


def install(args, audit):
    repo = project(args.app)
    foundation = project(SOURCE)
    require((args.app / "deploy/app/check.sh").is_file() and foundation != repo
            and foundation == repo.split("/")[0] + "/cloud-foundations", "Check the two repository origins.")
    mapping = dict(repo=repo, foundation="https://github.com/" + foundation + ".git")
    config = BASE / "config.json"
    require(not config.exists() or json.loads(config.read_text()) == mapping, "Repository mapping changed.")
    # The checks use existing local settings only during an interactive Beta operation.
    # No secrets, cloud credentials or Terraform state are copied into this installation.
    private = args.settings.resolve() / "local/course/beta"
    for item in ("private.json", "login"):
        link = BASE / "local/course/beta" / item
        if not audit and not link.is_symlink() and not link.exists():
            link.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            link.symlink_to(private / item)
        require(link.is_symlink() and link.resolve() == (private / item).resolve(), "Review the Beta settings link.")
    put(config, json.dumps(mapping, sort_keys=True).encode(), audit)
    files = {"release.py": SOURCE / "local/course/release.py", "mac_job.py": args.guard,
             "premerge.py": args.app / "scripts/premerge.py"}
    for name in ["local/cluster.sh", "local/course/control.sh", "local/course/storage.py", "local/course/tables/runtime.py",
                 "local/course/beta/control.sh", "local/course/beta/verify.py", "local/course/beta/origin.py"]:
        files[name] = SOURCE / name
    for name, origin in files.items():
        put(BASE / name, origin.read_bytes(), audit, 0o700 if name.endswith(".sh") else 0o600)
    require(PLIST.exists() or not active(), "Unexpected existing service.")
    put(PLIST, plistlib.dumps(spec()), audit)
    if not audit and not active():
        subprocess.run(["launchctl", "enable", DOMAIN + "/" + LABEL], check=True)
        subprocess.run(["launchctl", "bootstrap", DOMAIN, str(PLIST)], check=True)
    require(active(), "Mac job inactive.")
    print("Verified private installation and ten-minute timer for web Alpha.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "check", "pause", "resume"])
    parser.add_argument("--app", type=Path, help="Trusted Daily Drill checkout")
    parser.add_argument("--settings", type=Path, default=SOURCE, help="Local foundations directory with Beta settings")
    parser.add_argument("--guard", type=Path,
                        default=HOME / ".agents/skills/resource-aware-testing/scripts/mac_job.py")
    args = parser.parse_args()
    require(sys.platform == "darwin" and not os.getenv("GITHUB_ACTIONS") and not os.getenv("CI"),
            "Use a trusted signed-in Mac account.")
    if args.action == "install":
        BASE.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(BASE.is_dir() and not BASE.is_symlink() and BASE.stat().st_uid == os.getuid()
            and not BASE.stat().st_mode & 0o077, "Check the private controller directory.")
    require(not PLIST.is_symlink() and (not PLIST.exists() or plistlib.loads(PLIST.read_bytes()) == spec()),
            "Unexpected timer configuration.")
    with (BASE / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "resume":
            require(PLIST.is_file() and not active() and not json.loads((BASE / "pending.json").read_text()),
                    "Review the paused controller and deployment journal.")
            for name in ("release.py", "control.sh", "tables/runtime.py"):
                path = BASE / name if name == "release.py" else BASE / "local/course" / name
                put(path, (SOURCE / "local/course" / name).read_bytes(), True,
                    0o700 if name.endswith(".sh") else 0o600)
            subprocess.run(["launchctl", "enable", DOMAIN + "/" + LABEL], check=True)
            subprocess.run(["launchctl", "bootstrap", DOMAIN, str(PLIST)], check=True)
            require(active(), "Check launchd.")
            print("Resumed the verified controller without changing the app or Beta settings.")
            return
        if args.action == "pause":
            require(PLIST.is_file(), "No managed timer.")
            subprocess.run(["launchctl", "disable", DOMAIN + "/" + LABEL], check=True)
            if active():
                subprocess.run(["launchctl", "bootout", DOMAIN + "/" + LABEL], check=True)
            require(not active(), "Check launchd.")
            return
        require(args.app and args.app.is_dir(), "Specify --app with a reviewed Daily Drill checkout.")
        install(args, args.action == "check")


if __name__ == "__main__":
    os.umask(0o077)
    main()
