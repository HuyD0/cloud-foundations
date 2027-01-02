"""Try the command that practises on a real backup, with made-up files only. It must never say a record, and leave nothing behind.

Each try gets a pretend home folder with a pretend backup, so the real one is out of reach. It needs Docker, like the practice run.

    make database-family-practise-test HUB_REPO=… HUB_REVISION=…
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
SECRETS = ("secretfruit", "secret-person", "secret-key", "secret-device")
LATER = int(time.time()) + 10**6
GOOD = {"shopping": {"items": [[1, "shopping", "secretfruit", "Secretfruit", 1, 0], [2, "shopping", "secretfruit two", "Secretfruit two", 2, 1]],
                     "offers": [], "shopping_checks": [[2, 1]], "selected_deals": [], "sequence": 9},
        "identity": {"clients": [["secret-device", 1, "{}"]],
                     "grants": [["secret-key", "secret-key-2", "secret-device", "secret-person@made-up.invalid", "s", LATER, LATER]],
                     "browser_sessions": [["secret-key-3", "secret-person@made-up.invalid", LATER]]}}
NEWEST = "tables-20270101-120000.json"


def docker(*args):
    return subprocess.run(["docker", "--context", "desktop-linux", *args], capture_output=True, text=True, env=ENV).stdout


def boxes():
    return docker("ps", "-aq", "--filter", "label=family-hub-rehearsal").split()


def folders():
    return list(Path("/private/tmp").glob("fh-practice-*"))


def everything(home):
    return {str(path.relative_to(home)): (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else b"") for path in home.rglob("*")}


def attempt(name, files, wanted, approved=True, at=None, strike=None):
    """One run. `strike` happens when the line `at` appears."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        place = home / "Library/Application Support/Family Hub/backups"
        place.mkdir(parents=True, mode=0o700)
        for file, text in files.items():
            (place / file).write_text(text)
            (place / file).chmod(0o600)
        before = everything(home)
        run = subprocess.Popen([shutil.which("uv"), "run", "-q", "--offline", "--script", ROOT / "tests/household-rehearsal.py", *sys.argv[1:3],
                                "--real-backup", "newest", *(["--owner-approved"] if approved else [])],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**ENV, "HOME": str(home)})
        said, struck = [], at is None
        for line in run.stdout:
            said.append(line)
            if not struck and at in line:
                struck = True
                threading.Thread(target=strike, args=(run.pid,)).start()
        code, text = run.wait(120), "".join(said)
        problems = [word for word, bad in {
            "it never got that far": not struck, "it said a record": any(secret in text.lower() for secret in SECRETS),
            "it said a path or a host": tmp in text or "/fh-" in text or "made-up.invalid" in text,
            "a folder is left": folders(), "a container is left": boxes(), "the pretend home changed": everything(home) != before,
            "the ending is wrong": wanted not in text, "the result is wrong": (code == 0) != (wanted == "Passed.")}.items() if bad]
        print(("ok     " if not problems else "WRONG  ") + name + ("" if not problems else ": " + ", ".join(problems) + "\n" + text), flush=True)
        return not problems


def python_under(pid):
    """The program itself. uv only starts it."""
    return int(subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()[0])


def main():
    good = json.dumps(GOOD)
    twice = json.loads(good)
    twice["shopping"]["items"].append([1, "shopping", "secretfruit", "Secretfruit again", 1, 0])
    results = [
        attempt("nothing is read without the owner's yes", {NEWEST: good}, "Ask the owner", approved=False),
        attempt("no backup", {"other.json": good}, "no backup to practise on"),
        attempt("a whole backup, and it takes the newest", {"tables-20260101-120000.json": "Secretfruit, not even JSON", NEWEST: good}, "Passed."),
        attempt("a broken file", {NEWEST: good[:-40]}, "Failed."),
        attempt("records that do not fit together", {NEWEST: json.dumps(twice)}, "Failed."),
        attempt("the server stops half way", {NEWEST: good}, "Failed.", at="Moved and compared", strike=lambda pid: docker("kill", *boxes())),
        attempt("stopped with Control+C", {NEWEST: good}, "Failed.", at="backup is whole", strike=lambda pid: os.kill(python_under(pid), signal.SIGINT)),
        attempt("asked to end", {NEWEST: good}, "Failed.", at="Moved and compared", strike=lambda pid: os.kill(python_under(pid), signal.SIGTERM)),
    ]
    print("Passed." if all(results) else "Failed.")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    os.umask(0o077)
    HOME = Path.home()
    ENV = {"DOCKER_CONFIG": str(HOME / ".docker"), "UV_CACHE_DIR": str(HOME / ".cache/uv"), "UV_PYTHON_INSTALL_DIR": str(HOME / ".local/share/uv/python"), **os.environ}
    main()
