"""Replay paths through today's selectors in trusted local app checkouts. No build or upload."""
from __future__ import annotations

import argparse
import os
import runpy
import subprocess
from collections import Counter
from pathlib import Path

import alpha


def history(root: Path, count: int):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, timeout=60)

    for sha in git("rev-list", "--first-parent", f"--max-count={count}", "HEAD").decode().splitlines():
        parents = git("rev-list", "--parents", "-n1", sha).split()
        if len(parents) < 2:
            yield b""
            continue
        yield git("diff", "--no-renames", "--ignore-submodules=none", "--name-only", "-z",
                  parents[1].decode(), sha, "--")


def replay(root: Path, apps, count: int):
    # Only today's selector is loaded. No checkout, no past code and no file contents in the report.
    select = runpy.run_path(str(root / alpha.CHECKS))["select"]
    result = {app.name: Counter() for app in apps}
    for paths in history(root, count):
        names = os.fsdecode(paths[:-1]).split("\0") if paths else []
        for app in result:
            if alpha.docs_only(paths):
                group = "docs"
            elif alpha.CHECKS in names:
                group = "full"
            else:
                group = select(app, names)
            result[app][group] += 1
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--botlane", type=Path, required=True)
    parser.add_argument("--drill", type=Path, required=True)
    parser.add_argument("--count", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.count <= 1000:
        parser.error("Choose between 1 and 1000 changes.")
    for root, apps in ((args.botlane, alpha.APPS[:2]), (args.drill, alpha.APPS[2:])):
        for name, counts in replay(root, apps, args.count).items():
            print(name, sum(counts.values()), *[f"{g}={n}" for g, n in sorted(counts.items())])


if __name__ == "__main__":
    main()
