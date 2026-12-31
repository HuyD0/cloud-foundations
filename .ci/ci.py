"""Offline CI review. Treat the target as data, never import or run it."""
import argparse
from collections import Counter, defaultdict
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys

HERE = Path(__file__).resolve().parent
selection = runpy.run_path(str(HERE / "selection.py"))


def workflow_hints(text):
    """Heuristic only. Text is data. Don't echo shell commands, secrets or job names."""
    found = defaultdict(list)
    lines = [(n, s.strip()) for n, s in enumerate(text.splitlines(), 1)
             if s.strip() and not s.lstrip().startswith("#")]
    installs = defaultdict(list)
    for n, line in lines:
        for step in ("actions/setup-python@", "astral-sh/setup-uv@", "uv sync", "npm ci", "pip install"):
            if step in line:
                installs[step].append(n)
        if re.search(r"continue-on-error:\s*true|\|\|\s*(true|echo)\b", line):
            found["verify failure propagation and advisory steps"].append(n)
        if re.search(r"\b(terraform|tofu)\s+(init|test|validate|plan)\b|make validate\b", line):
            found["verify infrastructure scope and local pre-merge rules"].append(n)
        if re.search(r"\b(xcodebuild|xcrun|simctl)\b", line):
            found["check which work needs Apple tools"].append(n)
    for step, numbers in installs.items():
        if len(numbers) > 1:
            found["compare repeated setup and trust boundaries for " + step] = numbers
    return dict(found)


CONFIG = ".ci-review.json"
MAX_DATA = 4 * 1024 * 1024
MAX_ENTRIES = 60000
EXCLUDE = {".git", ".hg", ".svn", ".build", ".swiftpm", "Pods", "DerivedData", "build", "dist",
           ".terraform", ".venv", "venv", ".tox", "__pycache__", "node_modules", "vendor",
           ".gradle", ".cache", "target", ".next", "coverage", "out", ".pytest_cache",
           ".worktrees", ".idea", ".kotlin", ".mypy_cache", ".ruff_cache",
           ".databricks", ".ipynb_checkpoints", "mlruns", "mlartifacts"}
PROVIDERS = {".gitlab-ci.yml": "GitLab", ".gitlab-ci.yaml": "GitLab", "Jenkinsfile": "Jenkins",
             ".circleci/config.yml": "CircleCI", ".circleci/config.yaml": "CircleCI",
             "azure-pipelines.yml": "Azure Pipelines", "azure-pipelines.yaml": "Azure Pipelines",
             ".travis.yml": "Travis", "bitbucket-pipelines.yml": "Bitbucket",
             ".buildkite/pipeline.yml": "Buildkite", "cloudbuild.yaml": "Cloud Build"}
STACKS = {"pyproject.toml": "Python", "requirements.txt": "Python", "pytest.ini": "Python",
          "package.json": "Node", "Package.swift": "Swift", "project.pbxproj": "Xcode",
          "go.mod": "Go", "Cargo.toml": "Rust", "pom.xml": "JVM", "build.gradle": "JVM",
          "build.gradle.kts": "JVM", "Gemfile": "Ruby", "composer.json": "PHP",
          "pubspec.yaml": "Dart", "Makefile": "Make"}
TEST_FILE = re.compile(r"^(?:test_.+\.py|.+(?:_test|_spec|\.test|\.spec)\.\w+|.*Tests?\.(?:swift|java|kt|cs|php))$")


def relative(name):
    return (isinstance(name, str) and bool(name.strip()) and not any(c in name for c in "\\:\0*?[]")
            and not set(name.split("/")) & {"", ".", "..", ".git"})


def regular(path, limit=MAX_DATA):
    if not stat.S_ISREG(path.lstat().st_mode) or path.resolve() != path.absolute():
        raise ValueError
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def inventory(root):
    """Count signals, avoiding dependency trees and links. Bound both work and bytes read."""
    providers, stacks, hints, inputs = Counter(), Counter(), Counter(), {}
    pending = [root]
    tests = visited = links = worktrees = 0
    partial = False
    budget = 4 * MAX_DATA
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for item in entries:
                    visited += 1
                    if visited > MAX_ENTRIES:
                        partial = True
                        pending.clear()
                        break
                    if item.name in EXCLUDE:
                        continue
                    path = Path(item.path)
                    key = path.relative_to(root).as_posix()
                    provider = PROVIDERS.get(key)
                    if path.parent == root / ".github/workflows" and path.suffix in (".yml", ".yaml"):
                        provider = "GitHub Actions"
                    if item.is_symlink() or getattr(path, "is_junction", lambda: False)():
                        links += 1
                        if provider or key in (".github", ".github/workflows", ".circleci", ".buildkite"):
                            partial = True
                        continue
                    if item.is_dir(follow_symlinks=False):
                        if key in {".claude/worktrees", ".codex/worktrees"} or (path / ".git").is_file():
                            worktrees += 1
                        elif key.count("/") >= 24:
                            partial = True
                        else:
                            pending.append(path)
                        continue
                    if not item.is_file(follow_symlinks=False):
                        if provider:
                            partial = True
                        continue
                    if item.name in STACKS:
                        stacks[STACKS[item.name]] += 1
                    elif path.suffix in (".tf", ".csproj"):
                        stacks[{".tf": "Terraform", ".csproj": ".NET"}[path.suffix]] += 1
                    if TEST_FILE.match(item.name):
                        tests += 1
                        inputs[key] = "test-name"
                    if not provider:
                        continue
                    providers[provider] += 1
                    if sum(providers.values()) > 200 or budget <= 0:
                        partial = True
                        continue
                    try:
                        data = regular(path, min(1024 * 1024, budget))
                        budget -= len(data)
                        inputs[key] = hashlib.sha256(data).hexdigest()
                        source = data.decode("utf-8")
                        if not source.strip():
                            partial = True
                        for hint, lines in workflow_hints(source).items():
                            hints[hint] += len(lines)
                        if provider == "GitHub Actions" and "timeout-minutes:" not in source:
                            hints["check job time limits including called workflows"] += 1
                    except (ValueError, OSError, RuntimeError):
                        partial = True
        except OSError:
            partial = True
    if any(name.endswith(".py") for name in inputs):
        stacks.setdefault("Python", 1)
    return dict(workflows=providers, stack_markers=stacks, possible_test_files=tests,
                ignored_links=links, excluded_checkout_dirs=worktrees,
                limited=partial, review_hints=hints), inputs


def configuration(root, inputs):
    try:
        data = regular(root / CONFIG, 65536)
    except FileNotFoundError:
        return {}, set()
    doc = json.loads(data.decode(), object_pairs_hook=selection["unique"])
    if (not isinstance(doc, dict) or set(doc) != {"version", "apps", "always", "inputs"}
            or type(doc["version"]) is not int or doc["version"] != 1
            or not isinstance(doc["apps"], dict)):
        raise ValueError
    apps = doc["apps"]
    if len(apps) > 128:
        raise ValueError
    for app, prefixes in apps.items():
        if (not re.fullmatch(r"[A-Za-z0-9_.-]+", app)
                or not all(p == "." or relative(p) for p in selection["names"](prefixes, paths=True))):
            raise ValueError
    extra = selection["names"](doc["inputs"], paths=True, empty=True)
    if len(extra) > 64:
        raise ValueError
    for name in sorted(extra):
        if not relative(name):
            raise ValueError
        inputs[name] = hashlib.sha256(regular(root / name, 1024 * 1024)).hexdigest()
    inputs[CONFIG] = hashlib.sha256(data).hexdigest()
    return apps, selection["names"](doc["always"], empty=True)


def check_cases(rows, apps, gates, protected):
    flags = {}
    tested = set()
    owners_by_path = defaultdict(set)
    for app, prefixes in apps.items():
        for prefix in prefixes:
            owners_by_path[prefix].add(app)
    shared = {p for p, owners in owners_by_path.items() if len(owners) > 1}
    full_control = main = False
    complete = 0
    for number, row in enumerate(rows, 1):
        issues = selection["audit"](row)
        touched = set()
        visited = set()
        unknown = False
        for path in row["paths"]:
            if not relative(path):
                raise ValueError
            components = path.split("/")
            if len(components) > 128:
                raise ValueError
            owners = set()
            for p in ["."] + ["/".join(components[:end]) for end in range(1, len(components)+1)]:
                if p in owners_by_path:
                    owners.update(owners_by_path[p])
                    visited.add(p)
            touched.update(owners)
            if not owners or path in protected or path.startswith(".github/workflows/") or path in PROVIDERS:
                unknown = True
        chosen = set(row["selected"])
        full = set(row["full"])
        if gates - set(row["always"]):
            issues["mandatory_omitted"] = len(gates - set(row["always"]))
        if apps:
            if unknown and chosen != full:
                issues["unsafe_focus"] = 1
            # A mistaken expectation must not hide an omitted consumer or shared check.
            seen_apps = {name.split(":")[0] for name in chosen - set(row["always"])}
            missing = (set(apps) if chosen == full else touched) - seen_apps
            if missing:
                issues["app_missing"] = len(missing)
        complete += int("completed" in row)
        if issues:
            flags[number] = dict(issues)
        elif row["event"] == "main":
            main = True
        elif row["event"] in ("pr", "local", "approved-alpha"):
            if unknown or row["scope"] != "verified" or not row["paths"]:
                full_control |= chosen == full
            else:
                tested.update(touched)
                shared.difference_update(visited)
    return dict(cases=len(rows), flagged=flags, completed_sets=complete,
                apps_without_change_case=len(set(apps) - tested), shared_paths_without_case=len(shared),
                full_fallback=full_control, main=main)


def inspect(root, evidence, portable):
    report, inputs = inventory(root)
    try:
        apps, gates = configuration(root, inputs)
    except (OSError, ValueError, RuntimeError, RecursionError):
        raise ValueError("Check .ci-review.json and its declared files. Use regular files inside the project.") from None
    stamp = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    gaps = []
    if report["limited"]:
        gaps.append("Inventory incomplete. Inspect skipped or oversized workflow inputs.")
    if not report["workflows"]:
        gaps.append("No supported CI definition found. Locate the project’s CI entry point.")
    if not apps:
        gaps.append("Map app IDs to path prefixes in .ci-review.json. Use --init for a new file.")
    if not report["possible_test_files"]:
        gaps.append("No familiar test names found. Verify actual test discovery.")
    report.update(version=1, apps=len(apps), mandatory=len(gates), fingerprint=stamp,
                  selection=None, gaps=gaps, status="unverified")
    if evidence is None:
        gaps.append("Supply private selector and execution evidence with --selection FILE.")
    else:
        try:
            evidence = evidence.parent.resolve() / evidence.name
            rows, origin = selection["load_cases"](io.BytesIO(regular(evidence)))
            result = check_cases(rows, apps, gates, {k for k, v in inputs.items() if v != "test-name"})
        except (OSError, ValueError, RuntimeError, RecursionError):
            raise ValueError("Invalid selection evidence. Use a regular JSON replay file up to 4 MiB.") from None
        report["selection"] = result
        if origin != stamp:
            gaps.append("Stale or unbound evidence. Replay against the current inputs.")
        if result["apps_without_change_case"]:
            gaps.append("Include a representative change for every app.")
        if result["shared_paths_without_case"]:
            gaps.append("Replay changes to every shared prefix with all consumers.")
        if not result["main"] or not result["full_fallback"]:
            gaps.append("Include full main and uncertain-change controls.")
        if result["completed_sets"] != len(rows):
            gaps.append("Compare actual completion for every selection.")
        if result["flagged"]:
            report["status"] = "mismatch"
        elif not gaps:
            report["status"] = "replay-matched"
    report["timing"] = "Unverified. No local timing history available."
    meta = root / ".git"
    if not portable and not meta.is_symlink() and meta.is_dir():
        report["timing"] = runpy.run_path(str(HERE / "report.py"))["local_signal"](root)
    report["limits"] = "Static hints and supplied cases only. Verify the actual revision, required jobs and results separately."
    return report


def render(r):
    print("CI review · " + r["status"])
    if r["initialized"]:
        print("Created .ci-review.json with an empty app map.")
    providers = ", ".join(f"{p} ({v})" for p, v in sorted(r["workflows"].items()))
    print(f"Workflows · {providers or 'none recognized'}")
    print(f"Tools · {', '.join(sorted(r['stack_markers'])) or 'unknown'} · "
          f"{r['possible_test_files']} possible test files · {r['apps']} mapped apps · {r['mandatory']} mandatory checks")
    for hint, count in sorted(r["review_hints"].items()):
        print(f"Review · {hint} ({count})")
    if r["selection"]:
        s = r["selection"]
        print(f"Selection · {len(s['flagged'])}/{s['cases']} flagged · {s['completed_sets']} with completion evidence")
        for n, flags in list(s["flagged"].items())[:5]:
            print(f"Case {n} · " + ", ".join(f"{k}={v}" for k, v in flags.items()))
    print(r["timing"])
    for gap in r["gaps"]:
        print("Next · " + gap)
    print(r["limits"])


def main(argv=None, portable=True):
    p = argparse.ArgumentParser(prog="shared-skills ci", description=__doc__, allow_abbrev=False)
    p.add_argument("repo", type=Path, nargs="?", default=Path.cwd(), help="local checkout or project folder")
    p.add_argument("--init", action="store_true", help="create an empty .ci-review.json once, no overwrites")
    p.add_argument("--selection", type=Path, metavar="FILE", help="private observed replay, never run project code")
    p.add_argument("--strict", action="store_true", help="exit 1 on incomplete or mismatched selection evidence")
    p.add_argument("--json", action="store_true", help="emit machine-readable counts, input fingerprint and gaps")
    args = p.parse_args(argv)
    try:
        root = args.repo.resolve(strict=True)
        if not root.is_dir() or root.parent == root or root == Path.home().resolve():
            raise ValueError("Choose an individual project folder.")
        if args.init:
            if args.selection is not None or args.strict:
                raise ValueError("Initialize the map separately from checking evidence.")
            with (root / CONFIG).open("x", encoding="utf-8") as f:
                json.dump(dict(version=1, apps={}, always=[], inputs=[]), f, indent=2)
                f.write("\n")
        report = inspect(root, args.selection, portable)
        report["initialized"] = args.init
    except (ValueError, OSError, RuntimeError) as exc:
        msg = "Choose a readable project folder and regular inputs."
        if isinstance(exc, FileExistsError):
            msg = ".ci-review.json exists. No files replaced."
        if isinstance(exc, ValueError):
            msg = str(exc)
        if args.json:
            print(json.dumps(dict(version=1, status="error", error=msg)))
        else:
            print(msg, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        render(report)
    return int(args.strict and report["status"] != "replay-matched")


if __name__ == "__main__":
    sys.exit(main())
