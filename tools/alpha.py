#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Send a pull request to the alpha app on your iPhone when it has the app's label.

    make alpha-auto APPS="<botlane> <daily drill>"    look every 5 minutes; name the apps' checkouts once
    make alpha-auto KEY=<file>                        sign with an App Store Connect key, also on a locked Mac
    make alpha-auto OFF=1                             stop looking
    make alpha                                        look now
    make alpha AGAIN=1                                look now, and repeat a commit that was tried before

A look costs nothing. For each app that has one open pull request with its label, and a commit that was not
tried yet, this checks the commit out in a folder of its own, runs the app's tests, uploads the alpha app to
TestFlight with the app's own script, and says on the pull request how it went. A commit that failed is not
tried again by itself. Without an App Store Connect key (KEY=<file>) nothing can be signed while the Mac is
locked, so it waits. Details: docs/ALPHA.md.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import plistlib
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class App:
    name: str
    label: str
    script: str  # the app's own upload script, which also says which checkout this app is in
    upload: tuple[str, ...]
    trial: tuple[str, ...]  # the same build, without the upload
    tests: tuple[str, ...]
    settings: str  # ignored by Git, so it is copied into the build folder
    prefix: str  # of the names under which the script looks for an App Store Connect key
    needs: str = ""  # what those settings must hold
    archives: str = ""  # where the script leaves its builds, if it takes no other place


CORE = ("swift", "test", "--parallel", "--package-path", "ios/BotLaneCore")
BOTLANE = ("scripts/testflight-iphone.sh", "ios/Config/Local.xcconfig", "BOTLANE", "BOTLANE_DEV_GATEWAY_HOST")
APPS = (
    App("BotLane Alpha", "alpha", BOTLANE[0], ("--alpha",), ("--alpha", "--no-upload"), CORE, *BOTLANE[1:]),
    App("Play Alpha", "alpha-play", BOTLANE[0], ("--alpha", "--play"), ("--alpha", "--play", "--no-upload"), CORE,
        *BOTLANE[1:]),
    App("Drill Alpha", "alpha", "ios/testflight.sh", ("--alpha", "--upload"), ("--alpha", "--check"),
        ("make", "check"), "ios/Local.xcconfig", "DRILL", archives=".drill/testflight"),
)  # fmt: skip

LABEL = "com.cloud-foundations.alpha"
JOB = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
HOME = Path(os.environ.get("ALPHA_HOME") or Path.home() / ".alpha")
MINUTES = 5
KEEP = 3  # builds of each app; one is a few hundred MB
XCODE = "/Applications/Xcode.app/Contents/Developer"
FIELDS = "number,headRefName,headRefOid,isCrossRepository,state,author,labels,baseRefName,baseRefOid"


class Stop(Exception):
    """Ends the run with one plain line."""


class Failed(Exception):
    """This commit cannot go to alpha as it is. The words go on the pull request, which may be public."""


class Later(Exception):
    """Not now. It passes by itself."""


def say(text: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M')}  {text}", flush=True)


def out(*command: str, cwd: Path | None = None) -> str:
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=900)
    if done.returncode:
        raise Stop(f"{' '.join(command[:3])} failed: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def locked() -> bool:
    return "CGSSessionScreenIsLocked" in out("ioreg", "-n", "Root", "-d1", "-a")


def signing(file: str) -> dict[str, str]:
    """The App Store Connect key named in this file: its ID, its issuer and where it is."""
    if not file:
        return {}
    try:
        words = shlex.split(Path(file).read_text(), comments=True)
    except (OSError, ValueError):
        raise Stop(f"{file} cannot be read as a key file.") from None
    found = {}
    for word in words:
        if match := re.fullmatch(r"[A-Z_]*ASC_(KEY_ID|ISSUER_ID|KEY_PATH)=(.+)", word):
            found[match[1]] = match[2]
    # Names only: the values stay out of the log.
    if missing := {"KEY_ID", "ISSUER_ID", "KEY_PATH"} - found.keys():
        raise Stop(f"{file} has no {' and no '.join(sorted(missing))}.")
    # The job and the apps' scripts run in other folders, so the path has to be whole.
    place = os.path.expanduser(os.path.expandvars(found["KEY_PATH"]))
    found["KEY_PATH"] = str((Path(file).parent / place).resolve())
    if not Path(found["KEY_PATH"]).is_file():
        raise Stop(f"The key that {file} points to is not there.")
    if not all(re.fullmatch(r"[A-Za-z0-9-]+", found[name]) for name in ("KEY_ID", "ISSUER_ID")):
        raise Stop(f"The key ID or the issuer ID in {file} has a character that does not belong there.")
    return found


def folder(app: App) -> Path:
    """The logs and builds of one app."""
    return HOME / app.name.lower().replace(" ", "-")


# --- What to build ---


def owned(pull: dict, repo: str) -> bool:
    author = pull.get("author") or {}
    return (pull.get("state") == "OPEN" and pull.get("isCrossRepository") is False
            and not author.get("is_bot") and author.get("login", "").lower() == repo.split("/")[0].lower())


def choose(pulls: list[dict], tried: dict[str, str], repo: str, again: bool = False) -> tuple[dict | None, str]:
    """The pull request to build, or None and why not."""
    # Building runs the branch's code on this Mac, so a branch in somebody else's copy is never built.
    ours = [p for p in pulls if owned(p, repo)]
    if not ours:
        return None, "no pull request has its label"
    if len(ours) > 1:
        numbers = ", ".join(str(p["number"]) for p in ours)
        return None, f"more than one has its label ({numbers}). There is one such app, so leave the label on one"
    before = tried.get(ours[0]["headRefOid"])
    if before and not again:
        return None, f"{ours[0]['number']} at {ours[0]['headRefOid'][:7]} was handled: {before}"
    return ours[0], ""


# --- Building it ---


def step(command: tuple[str, ...], log: Path, minutes: int, env: dict[str, str], cwd: Path,
         *, paths: bytes | None = None, tests: bool = False) -> bool:
    """One long step. Its output stays in a file on this Mac: it can name people and hosts."""
    with log.open("w") as file:
        # A Mac that dims its screen locks it, and then nothing can be signed.
        whole = ("caffeinate", "-di", *command)
        try:
            if tests:
                # Older checkouts can lack their own guard. Watch only the test step.
                with tempfile.TemporaryFile() as inputs:
                    inputs.write(paths or b"")
                    inputs.seek(0)
                    with subprocess.Popen(whole, cwd=cwd, env=env, stdin=inputs, stdout=file,
                                          stderr=subprocess.STDOUT) as child:
                        try:
                            return _guard["wait_for_tests"](child, timeout=minutes * 60) == 0
                        except subprocess.TimeoutExpired:
                            child.kill()
                            raise
            return subprocess.run(whole, cwd=cwd, env=env, input=paths or b"", stdout=file,
                                  stderr=subprocess.STDOUT, timeout=minutes * 60).returncode == 0  # fmt: skip
        except subprocess.TimeoutExpired:
            file.write(f"\nStopped after {minutes} minutes.\n")
            return False


def check_out(app: App, repo: str, source: str, pull: dict) -> Path:
    checkout = HOME / "checkouts" / repo.split("/")[1]
    if not (checkout / ".git").exists():
        out("git", "-C", source, "worktree", "prune")
        out("git", "-C", source, "worktree", "add", "--detach", str(checkout), "origin/main")
    out("git", "fetch", "--quiet", "origin", f"refs/pull/{pull['number']}/head", cwd=checkout)
    # Exactly the commit that was looked at. A newer one gets its turn at the next look.
    out("git", "checkout", "--quiet", "--force", "--detach", pull["headRefOid"], cwd=checkout)
    # Twice "force", or a whole repository the last branch had inside it (BotLane's play/) stays and is tested too.
    out("git", "clean", "-ffdq", cwd=checkout)
    out("git", "submodule", "update", "--init", "--force", cwd=checkout)
    out("git", "submodule", "foreach", "--quiet", "git clean -ffdq", cwd=checkout)
    shutil.copyfile(folder(app) / "settings", checkout / app.settings)
    return checkout


CHECKS = "scripts/alpha_checks.py"


def changed_paths(checkout: Path, pull: dict) -> bytes | None:
    """Use the complete local diff. Never infer a narrow scope from a partial GitHub file list."""
    base, head = pull.get("baseRefOid", ""), pull["headRefOid"]
    if pull.get("baseRefName") != "main" or not re.fullmatch("[0-9a-f]{40}", base):
        return None
    if out("git", "rev-parse", "HEAD", cwd=checkout) != head:
        raise Stop("Alpha checkout moved before testing.")
    try:
        out("git", "fetch", "--quiet", "origin", base, cwd=checkout)
        out("git", "merge-base", "--is-ancestor", base, head, cwd=checkout)
        # Untracked work or a local edit is not described by the two revisions.
        if out("git", "status", "--porcelain", "--untracked-files=all", cwd=checkout):
            return None
        diff = subprocess.run(
            ("git", "diff", "--no-renames", "--ignore-submodules=none", "--name-only", "-z", base, head, "--"),
            cwd=checkout, capture_output=True, timeout=90,
        )
        if not diff.returncode and diff.stdout.endswith(b"\0"):
            return diff.stdout
    except (Stop, OSError, subprocess.TimeoutExpired):
        pass
    return None


def docs_only(paths: bytes | None) -> bool:
    return bool(paths and paths.endswith(b"\0")) and all(
        p in (b"README.md", b"ios/README.md", b"AGENTS.md", b"CLAUDE.md", b"GEMINI.md") or (p.startswith(b"docs/") and p.endswith(b".md"))
        for p in paths[:-1].split(b"\0")
    )


def test_command(app: App, checkout: Path, paths: bytes | None) -> tuple[str, ...]:
    # Old branches have no selector. Never let a PR narrow its own checks by editing it.
    selector = checkout / CHECKS
    if not paths or CHECKS.encode() in paths.split(b"\0") or not selector.is_file() or selector.is_symlink():
        return app.tests
    try:
        out("git", "ls-files", "--error-unmatch", "--", CHECKS, cwd=checkout)
    except Stop:
        return app.tests
    return ("python3", "-I", CHECKS, app.name)


def recheck(app: App, repo: str, pull: dict, checkout: Path) -> None:
    """Re-read after the tests. Do not sign a substituted upload script."""
    if out("git", "rev-parse", "HEAD", cwd=checkout) != pull["headRefOid"]:
        raise Stop("Alpha checkout moved during tests.")
    main = out("gh", "api", f"repos/{repo}/branches/main", "--jq", ".commit.sha")
    if pull.get("baseRefName") == "main" and pull.get("baseRefOid") != main:
        raise Later("main changed while testing")
    out("git", "fetch", "--quiet", "origin", main, cwd=checkout)
    out("git", "diff", "--quiet", main, "--", app.script, cwd=checkout)
    out("git", "diff", "--quiet", "HEAD", "--", cwd=checkout)
    current = json.loads(out("gh", "pr", "list", "-R", repo, "--label", app.label,
                             "--state", "open", "--json", FIELDS))
    selected, _ = choose(current, {}, repo)
    if (not selected or selected["number"] != pull["number"]
            or selected["headRefOid"] != pull["headRefOid"]
            or selected.get("baseRefOid") != pull.get("baseRefOid")
            or selected.get("baseRefName") != pull.get("baseRefName")
            or app.label not in {label["name"] for label in selected["labels"]}):
        raise Later("approval changed while testing")


_guard = runpy.run_path(str(Path(__file__).with_name("mac_job.py")))
SLOT_DIR = _guard["directory"]


@contextlib.contextmanager
def heavy_slot(project="alpha"):
    """Leave deferred commits eligible for the next poll."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(_guard["controller_job"](SLOT_DIR(), "alpha", project))
        except SystemExit as exc:
            raise Later(str(exc)) from None
        yield


def build(app: App, checkout: Path, upload: bool, key: dict[str, str], before_sign,
          paths: bytes | None = None, tested_sha: str = "") -> str:
    """Tests, builds and uploads what is checked out. Returns words for the build."""
    mine = folder(app)
    # Only the key that was chosen here, whatever the shell has set.
    clean = {name: value for name, value in os.environ.items() if "ASC_" not in name and name != "ALPHA_TESTED_SHA"}
    env = {**clean, "LOCAL_CI_GUARDED": "1", "BOTLANE_ARCHIVE_DIR": str(mine / "builds")}
    if Path(XCODE).is_dir():
        env.setdefault("DEVELOPER_DIR", XCODE)
    named = {f"{app.prefix}_ASC_{name}": value for name, value in key.items()}  # the script drops only its own names
    script = checkout / app.script
    if not script.exists() or "--alpha" not in script.read_text():
        raise Failed("This branch is from before the alpha app existed. Merge `main` into it.")
    command = test_command(app, checkout, paths)
    start = time.monotonic()
    if not step(command, mine / "tests.txt", 30, env, checkout,
                paths=paths if command != app.tests else None, tests=True):
        raise Failed("The tests failed, so nothing was uploaded.")
    say(f"{app.name}: tests passed in {time.monotonic() - start:.1f}s "
        f"({'full' if command == app.tests else 'see tests.txt for selection'})")
    if upload and not key and locked():
        raise Later("the Mac was locked before the build could be signed")
    if upload:
        before_sign()
    # The upload script can reuse these tests only for this exact alpha revision.
    env["ALPHA_TESTED_SHA"] = tested_sha
    done = step((str(script), *(app.upload if upload else app.trial)), mine / "build.txt", 60, env | named, checkout)
    tidy(checkout / app.archives if app.archives else mine / "builds")  # one that stopped halfway leaves files too
    if not done:
        if not key and locked():
            raise Later("the Mac was locked while it was building")
        raise Failed("The tests passed, but the build or the upload failed.")
    found = re.search(r"(?:Uploaded|Exported) build ([0-9.]+[0-9])", (mine / "build.txt").read_text())
    return f"build {found[1]}" if found else "a new build"


def tidy(builds: Path) -> None:
    """Keeps the newest builds. Only this job writes to these folders."""
    for old in sorted((p for p in builds.glob("*") if p.is_dir()), key=lambda p: p.stat().st_mtime)[:-KEEP]:
        shutil.rmtree(old)


# --- Saying how it went ---


def comment(state: dict, name: str, repo: str, number: int, text: str) -> None:
    """One comment for each app and pull request, changed in place."""
    body = ("-f", f"body={text}")
    if known := state["comments"].get(name):
        where = f"repos/{repo}/issues/comments/{known}"
        if subprocess.run(["gh", "api", "-X", "PATCH", where, *body], capture_output=True, timeout=60).returncode == 0:
            return
    made = out("gh", "api", f"repos/{repo}/issues/{number}/comments", *body, "--jq", ".id")
    state["comments"][name] = int(made)


def report(state: dict) -> None:
    """Sends what was not sent yet. If GitHub does not answer, the next look sends it."""
    for name, (repo, number, text) in list(state.get("unsent", {}).items()):
        try:
            comment(state, name, repo, number, text)
        except (Stop, subprocess.TimeoutExpired) as problem:
            say(f"The comment on {number} was not sent: {problem}")
            continue
        del state["unsent"][name]
        save(state)


def load() -> dict:
    try:
        return json.loads((HOME / "state.json").read_text())
    except FileNotFoundError:
        raise Stop('Name the apps\' checkouts first: make alpha-auto APPS="<folder> <folder>"') from None


def save(state: dict) -> None:
    fresh = HOME / "state.new"
    fresh.write_text(json.dumps(state, indent=1))
    fresh.replace(HOME / "state.json")


# --- The commands ---


def look(app: App, state: dict, again: bool, trial: int | None) -> None:
    repo, source = state["apps"][app.name]
    tried = state["tried"].setdefault(app.name, {})
    if trial:
        pull = json.loads(out("gh", "pr", "view", str(trial), "-R", repo, "--json", FIELDS))
        if not owned(pull, repo):
            raise Stop("Use an open pull request from the owner in this repository.")
    else:
        search = ("--label", app.label, "--state", "open", "--json", FIELDS)
        pull, why = choose(json.loads(out("gh", "pr", "list", "-R", repo, *search)), tried, repo, again)
        if pull is None:
            say(f"{app.name}: {why}.")
            return
    key = signing(state.get("key", ""))
    if not key and not trial and locked():
        say(f"{app.name}: {pull['number']} waits, because the Mac is locked and nothing can be signed.")
        return

    commit = pull["headRefOid"][:7]
    say(f"{app.name}: building {pull['number']} ({pull['headRefName']}) at {commit}")
    try:
        with heavy_slot(app.name):
            checkout = check_out(app, repo, source, pull)
            paths = None if again or trial else changed_paths(checkout, pull)
            if docs_only(paths):
                if not step(("git", "diff", "--check", pull["baseRefOid"], pull["headRefOid"], "--"),
                            folder(app) / "tests.txt", 2,
                            {k: v for k, v in os.environ.items() if "ASC_" not in k}, checkout):
                    raise Failed("Documentation checks failed. Nothing was uploaded.")
                result = "documentation checked, no app build or upload"
                text = f"**{app.name}:** {commit} only changes documentation. No build was sent."
            else:
                result = build(app, checkout, upload=not trial, key=key, paths=paths, tested_sha=pull["headRefOid"],
                               before_sign=lambda: recheck(app, repo, pull, checkout))
                text = f"**{app.name} has this change:** {result}, from {commit}. TestFlight offers it in 5 to 15 minutes."
    except Later as reason:
        say(f"{app.name}: {pull['number']} at {commit} will be tried again, because {reason}.")
        return
    except Failed as problem:
        result = f"failed. {problem}"
        text = f"**Not on {app.name}:** {commit}. {problem} The details are in a log on the Mac. Push a fix to try again."
    say(f"{app.name}: {pull['number']} at {commit}: {result}")
    if trial:
        return
    # Before the comment: if GitHub does not answer, the same commit must not be uploaded twice.
    tried[pull["headRefOid"]] = result
    state.setdefault("unsent", {})[f"{app.name} {pull['number']}"] = [repo, pull["number"], text]
    save(state)
    report(state)


@contextlib.contextmanager
def alone() -> Iterator[None]:
    """Only one at a time. What is loaded and saved inside cannot be overwritten by another."""
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (HOME / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("A build is running already. Try again when it is done.") from None
        yield


def run(again: bool = False, only: str = "", trial: int | None = None) -> None:
    with alone():
        state = load()
        report(state)
        for app in APPS:
            if app.name not in state["apps"] or (only and app.name != only):
                continue
            try:
                look(app, state, again, trial)
            except (Stop, subprocess.TimeoutExpired) as problem:
                say(f"{app.name}: {problem}")  # the other apps still get their turn


def on(checkouts: list[Path], key: str = "") -> None:
    with alone():
        prepare(checkouts, key)
        off(quiet=True)
    start()  # it looks at once, so not before the lock is free


def prepare(checkouts: list[Path], key: str) -> None:
    (HOME / "checkouts").mkdir(exist_ok=True)
    try:
        state = load()
    except Stop:
        state = {"apps": {}, "tried": {}, "comments": {}}
    for checkout in checkouts:
        found = [app for app in APPS if (checkout / app.script).exists()]
        if not found:
            raise Stop(f"{checkout} has none of the apps' upload scripts. Is it up to date with main?")
        # owner/name, however the address is written
        repo = re.sub(r"^.*[:/]([^/:]+/[^/]+?)(\.git)?$", r"\1", out("git", "remote", "get-url", "origin", cwd=checkout))
        repo = out("gh", "repo", "view", repo, "--json", "nameWithOwner", "--jq", ".nameWithOwner")  # it may have moved
        # The main checkout, which stays when a worktree is removed.
        main = Path(out("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=checkout)).parent
        for app in found:
            settings = checkout / app.settings
            if not settings.exists() or app.needs not in settings.read_text():
                raise Stop(f"{settings} is missing{f' or has no {app.needs}' if app.needs else ''}. See the app's ios/README.md.")
            (folder(app) / "builds").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(settings, folder(app) / "settings")
            out("gh", "label", "create", app.label, "-R", repo, "--force", "--color", "6FD3C1",
                "--description", f"Goes to {app.name} on the owner's iPhone")  # fmt: skip
            state["apps"][app.name] = [repo, str(main)]
            print(f"{app.name}: label {app.label} in {repo}")
    if not state["apps"]:
        raise Stop('Name the apps\' checkouts: make alpha-auto APPS="<folder> <folder>"')
    if key:
        state["key"] = "" if key == "off" else str(Path(key).expanduser().resolve())
    signing(state.get("key", ""))  # stops here if the file is gone or not complete
    print("Signs with the App Store Connect key." if state.get("key") else "Signs with Xcode's account, while the Mac is unlocked.")
    save(state)
    # A copy, so that switching branches here does not change the job.
    shutil.copyfile(Path(__file__).with_name("mac_job.py"), HOME / "mac_job.py")
    shutil.copyfile(__file__, HOME / "alpha.py")


def start() -> None:
    log = str(HOME / "log.txt")
    JOB.parent.mkdir(parents=True, exist_ok=True)
    JOB.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(Path(sys.executable).resolve()), str(HOME / "alpha.py"), "run"],
        "StartInterval": MINUTES * 60,  # never two at once; a sleeping Mac looks when it wakes
        "RunAtLoad": True,
        "Nice": 5,
        "EnvironmentVariables": {"PATH": os.environ["PATH"], "ALPHA_HOME": str(HOME)},  # gh, git, node and uv, as you have them
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }))  # fmt: skip
    done = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(JOB)], capture_output=True, text=True)
    if done.returncode:
        raise Stop(f"macOS refused the job: {done.stderr.strip()}")
    print(f"Looks every {MINUTES} minutes. What it did: {log}")


def off(quiet: bool = False) -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    JOB.unlink(missing_ok=True)
    if not quiet:
        print(f"Off. The builds and logs stay in {HOME}.")


def main(words: list[str]) -> None:
    match words:
        case ["run"]:
            run()
        case ["run", "again"]:
            run(again=True)
        case ["trial", name, number] if number.isdigit() and name in {app.name for app in APPS}:
            run(only=name, trial=int(number))  # builds one pull request; no label, upload or comment
        case ["auto", "off"]:
            off()
        case ["auto", *folders]:
            on([Path(name).expanduser().resolve() for name in folders], os.environ.get("KEY", "").strip())
        case _:
            raise Stop("Use make alpha or make alpha-auto.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Stop as stop:
        print(f"Error: {stop}", file=sys.stderr)
        sys.exit(1)
