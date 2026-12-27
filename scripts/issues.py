#!/usr/bin/env python3
"""Record, search and validate a project's issues. Works offline and needs only Python 3.9.

A finding is saved first as its own small file outside the repository, so parallel branches cannot
lose or overwrite it. --collect adds the shareable ones to the Markdown log. Private ones stay out.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

SKILL = ".agents/skills/issue-logger"
START, END = "<!-- review:start -->", "<!-- review:end -->"
SEVERITY = ("Blocker", "High", "Medium", "Low")
MODES = "layout accessibility feedback navigation content state logic privacy performance reliability security cost".split()
TASKS = "bug-fix feature design content infrastructure docs review other".split()
PRIVATE_MODES = {"privacy", "security"}
STATES = ("Open", "Needs check", "Retest", "Verified", "Refuted")
ACTIVE = STATES[:3]
EMPTY = f"""# Issue log

## Review first

{START}
{END}

## How to read this log

See the [issue logger](../.agents/skills/issue-logger/SKILL.md) for the format.
Blocker stops a core task or puts data at risk. High seriously disrupts or misleads.
Medium causes friction. Low is a smaller inconsistency.

## Reviews

## History

"""


def require(test, message):
    if not test:
        raise ValueError(message)


@dataclass
class Issue:
    key: str
    severity: str
    feature: str
    mode: str
    title: str
    check: str
    body: str
    events: list = field(default_factory=list)
    state: str = ""
    reports: int = 0
    first: str = ""
    verified: str = ""
    fixer: str = ""
    returns: list = field(default_factory=list)

    def event(self, kind, source, build, evidence):
        # A new suspicion after closure needs triage. Only proven returns count as regressions.
        if kind == "report":
            self.reports += 1
            if self.state not in ACTIVE:
                self.state = "Needs check"
            return
        require(self.reports, "start with a report")
        if kind == "note":
            return
        require(build.lower() not in {"unknown", "?", "-"}, "supply the revision or build")
        if kind == "confirm":
            require(self.state in ACTIVE and not self.verified, "use reopen after verification")
            self.first = self.first or build
            self.state = "Open"
        elif kind == "fix":
            require(self.state == "Open", "confirm the issue before logging a fix")
            self.fixer = source.casefold()
            self.state = "Retest"
        elif kind == "verify":
            require(self.state == "Retest", "verification needs a fix")
            require(source.casefold() not in {"unknown", self.fixer}, "record an independent verifier")
            require(evidence.startswith("PASS ") and evidence[5:].strip(), "record PASS with evidence")
            self.verified = build
            self.state = "Verified"
        elif kind == "reopen":
            require(self.state == "Needs check" and self.verified and self.verified != build,
                    "a regression needs a report on a new build after verification")
            self.returns.append(build)
            self.verified = ""
            self.state = "Open"
        elif kind == "refute":
            require(self.state == "Needs check", "refute a report with counterevidence")
            self.state = "Verified" if self.verified else "Refuted"
        else:
            raise ValueError(f"unknown event {kind}")


def parse(text):
    require(not re.search(r"^(<<<<<<<|=======|>>>>>>>)", text, re.M), "resolve merge conflicts")
    require(text.count(START) == text.count(END) == 1 and text.index(START) < text.index(END),
            "expected one summary")
    require(text.count("\n## History\n") == text.count("\n## Reviews\n") == 1 and
            text.index(END) < text.index("\n## Reviews\n") < text.index("\n## History\n"),
            "keep Reviews and History after the summary, in that order")
    intro, rest = text.split(START)
    summary, rest = rest.split(END)
    preamble, history = rest.split("\n## History\n")
    require(not re.search(r"^### [A-Z]+-[A-F0-9]+", intro + summary + preamble, re.M)
            and not re.search(r"^- \d{4}-", summary, re.M),
            "keep issue history outside the summary")
    reviews = preamble.split("\n## Reviews\n")[1]
    coverage = {}
    for line in reviews.strip().splitlines():
        if not line.strip():
            continue
        require(line.startswith("- "), "expected a review bullet")
        when, build, scope = line[2:].split(" | ", 2)
        date.fromisoformat(when)
        require(build and scope and build not in coverage, f"missing or repeated review build {build}")
        coverage[build] = scope

    issues = {}
    for block in history.split("\n### "):
        if not block.strip():
            continue
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        key = lines[0]
        require(re.fullmatch(r"[A-Z]{2,8}-[A-F0-9]{6}", key) and key not in issues, f"bad or repeated ID {key}")
        try:
            severity, feature, mode, title = lines[1].split(" · ", 3)
            require(severity in SEVERITY and mode in MODES, "check severity and failure type")
            require(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", feature) and title, "check feature and title")
            check = lines[2].removeprefix("**Check** ")
            require(check and check != lines[2], "supply the closing check")
            issue = Issue(key, severity, feature, mode, title, check, block)
            previous = date.min
            for line in lines[3:]:
                require(line.startswith("- "), "expected dated bullet")
                when, kind, source, build, evidence = line[2:].split(" | ", 4)
                day = date.fromisoformat(when)
                require(day >= previous and all(x.strip() for x in (source, build, evidence)), "check date order and evidence")
                previous = day
                issue.event(kind, source, build, evidence)
                issue.events.append((day, line))
            require(issue.reports, "missing report")
            issues[key] = issue
        except (ValueError, IndexError) as error:
            raise ValueError(f"{key} — {error}") from error
    return issues, coverage


# Credentials are never saved anywhere. The other shapes never reach a public log.
SECRET = re.compile(
    r"\bsk-[\w-]{16,}|\b[sr]k_live_\w{16,}|\bdapi[a-f0-9]{32}|\bgh[pousr]_\w{30,}|github_pat_\w{20,}|\bglpat-[\w-]{20,}|\bhf_\w{30,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}|\bAIza[\w-]{30,}|GOCSPX-[\w-]{20,}|\bxox[abeprs]-[\w-]{10,}|\beyJ[\w-]{10,}\.eyJ[\w-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY|://[^\s/:@]+:[^\s/@]+@|(?i:bearer)\s+(?=\S*\d)[\w.~+/=-]{20,}"
    # A name and its value: name=value, or name: value when the value has a digit in it.
    r"|(?i:password|passwd|pwd|secret|token|api[_-]?key|accountkey|accesskey|sig)[\"']?\s*(?:=\s*[\"']?[^\s,;\"']{6,}|:\s*[\"']?(?=[^\s,;]*\d)[^\s,;\"']{8,}|[=:]\s*[\"'][^\s\"']{6,}[\"'])")
PERSONAL = re.compile(
    r"[\w.+-]+@(?!(?:[\w-]+\.)*example\.|users\.noreply\.)(?:[\w-]+\.)+[A-Za-z]{2,}\b|(?<!\w)/(?:Users|home)/\w|[A-Za-z]:\\+Users\\+"
    r"|[\w-]+\.(?:ts\.net|vault\.azure\.net|azurecontainerapps\.io|azurecr\.io|azurewebsites\.net|azuredatabricks\.net"
    r"|core\.windows\.net|database\.azure\.com|cloud\.databricks\.com|databricksapps\.com)"
    r"|(?i:\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b|\b[0-9a-f]{32}\b)|\badb-\d{6,}"
    r"|(?<![\w.])(?<!version )(?!127\.0\.0\.1\b|0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}\b")
KEEP = "-keep"  # in the file name of a finding saved with --private: --share never moves it
SAFE = "-public"  # in the file name once someone said any stranger may read it. A public log takes nothing else


class Project:
    """Where this checkout keeps its log, and where its new findings wait."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.home = Path(os.environ.get("ISSUE_LOGGER_HOME") or Path.home() / ".issue-logger")
        path = self.root / SKILL / "project.json"
        if not path.is_file():  # an older branch: use what the project was installed with
            path = self.home / "projects" / f"{repo_name(self.root)}.json"
        # An unknown project counts as public, so nothing slips out by default.
        conf = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        self.name = conf.get("project", self.root.name)
        require(re.fullmatch(r"[A-Za-z0-9._-]+", self.name) and self.name.strip("."), "check the project name")
        self.prefix = conf.get("prefix", "ISS")
        self.public = conf.get("public", True)
        self.log_owner = conf.get("log_owner")  # set when another repository keeps the log
        self.folder = self.home / self.name
        self.snapshot = self.folder / "log-on-main.md"  # the log as main had it when a command last ran
        self.log, self.main = self.root / "docs/ISSUES.md", self.root
        if self.log_owner:
            above = self.root.parent
            inside = above / SKILL / "project.json"
            if inside.is_file() and json.loads(inside.read_text(encoding="utf-8")).get("project") == self.name:
                self.log, self.main = above / "docs/ISSUES.md", above
            else:
                self.log, self.main = self.snapshot, self.owner_checkout()
        self.notes = []  # what the reader should know about this answer

    def owner_checkout(self):
        for path in (self.home / "projects").glob("*.json"):
            conf = json.loads(path.read_text(encoding="utf-8"))
            if conf.get("project") == self.name and not conf.get("log_owner"):
                return Path(conf.get("checkout", ""))
        return None

    def waiting(self):
        """Every saved finding not yet on main, oldest first, as (path, private, text)."""
        found = []
        for box in ("inbox", "private"):
            for path in (self.folder / box).glob("*.md"):
                try:
                    found.append((path, box == "private", path.read_text(encoding="utf-8")))
                except FileNotFoundError:
                    pass  # another session moved it a moment ago
        return sorted(found, key=lambda x: x[0].name)

    def base(self):
        """This branch's log, with anything newer that main has. Never fails, so a finding can always be saved."""
        main = self.snapshot.read_text(encoding="utf-8") if self.snapshot.is_file() else EMPTY
        if not self.log.is_file():
            if self.log_owner and not self.snapshot.is_file():
                self.notes.append(f"The log in {self.log_owner} could not be read here, so past issues may be missing.")
            return main
        text = self.log.read_text(encoding="utf-8")
        try:
            parse(text)
        except (ValueError, IndexError) as error:
            self.notes.append(f"docs/ISSUES.md needs repair, so this uses the copy on main: {error}")
            return main
        # Issue by issue, so one that two branches changed differently does not hide the others.
        for block in main.split("\n## History\n", 1)[-1].split("\n### ")[1:]:
            key = piece_key("### " + block)
            both = add_piece(text, "### " + block)
            if both == text:
                continue
            try:
                parse(EMPTY + "\n### " + find_block(both, key))
                text = both
            except (ValueError, IndexError):
                self.notes.append(f"{key} was changed here and on main in ways that do not fit together. This shows the version here.")
        return text

    def view(self):
        """The log with everything waiting added, and the IDs whose first report is private."""
        self.notes, self.private_events = [], set()
        text, private = self.base(), set()
        for path, hidden, piece in self.waiting():
            try:
                text = merge(text, piece)
            except (ValueError, IndexError) as error:
                self.notes.append(f"Needs attention · {path.name} · {error}")
            if hidden:
                self.private_events.update(piece_events(piece))
            if hidden and "**Check** " in piece:
                private.add(piece_key(piece))
        return text, private

    @contextmanager
    def locked(self):
        """One change at a time, so a check and the save that follows it belong together."""
        for folder in (self.home, self.folder):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock, start = self.folder / "lock", time.monotonic()
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL, 0o600))
                break
            except (FileExistsError, PermissionError):  # Windows says the second while the first is being removed
                if not os.access(self.folder, os.W_OK):
                    raise
                try:
                    if time.time() - lock.stat().st_mtime > 60:  # left behind by something that was stopped
                        lock.unlink()
                        continue
                except OSError:
                    pass
                if time.monotonic() - start > 30:
                    raise OSError("another session is still saving")
                time.sleep(0.05)
        try:
            yield
        finally:
            lock.unlink()

    def save(self, piece, key, kind, private, mark):
        box = self.folder / ("private" if private else "inbox")
        box.mkdir(mode=0o700, exist_ok=True)
        path = box / f"{datetime.now():%Y%m%dT%H%M%S%f}-{key}-{kind}-{uuid4().hex[:4]}{mark}.md"
        part = path.with_suffix(".part")  # a reader never sees half a finding
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n") as out:
            out.write(piece)
        part.rename(path)

    def settle(self):
        """Put aside findings that main already has. Until then a finding is kept, whatever happens to its branch."""
        if not self.main or not self.main.is_dir():
            return
        # Only what is already on this computer: never let Git fetch a missing file.
        got = subprocess.run(["git", "-C", str(self.main), "show", "origin/main:docs/ISSUES.md"], capture_output=True,
                             timeout=5, env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
        if got.returncode:
            return
        main = got.stdout.decode("utf-8").replace("\r\n", "\n")
        parse(main)
        old = self.snapshot.read_text(encoding="utf-8") if self.snapshot.is_file() else ""
        dated = lambda text: len(re.findall(r"^- \d{4}-", text, re.M))
        if main != old and dated(main) >= dated(old):  # another clone may be behind this one
            for folder in (self.home, self.folder):
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            part = self.folder / f"log-{uuid4().hex}.part"
            part.write_bytes(main.encode("utf-8"))
            part.replace(self.snapshot)
        done = self.folder / "merged"
        for path, private, piece in self.waiting():
            block = find_block(main, piece_key(piece))
            if not private and block and all(has_event(block.splitlines(), e) for e in piece_events(piece)):
                done.mkdir(mode=0o700, exist_ok=True)
                try:
                    path.rename(done / path.name)
                except OSError:
                    pass  # another session did it, or the next run will


def repo_name(root):
    got = subprocess.run(["git", "-C", str(root), "config", "--get", "remote.origin.url"], capture_output=True, text=True)
    return re.sub(r"\.git$", "", re.split(r"[/:]", got.stdout.strip())[-1]) or Path(root).name


def piece_key(piece):
    return piece.split("\n", 1)[0].removeprefix("### ").strip()


def piece_events(piece):
    return [line for line in piece.splitlines() if line.startswith("- ")]


def find_block(text, key):
    history = text.split("\n## History\n", 1)[-1]
    return next((b for b in history.split("\n### ") if b.split("\n", 1)[0].strip() == key), None)


def has_event(lines, event):
    """Each saved event ends in its own short mark, so correcting its wording does not bring the old one back."""
    mark = re.search(r"\be=[0-9a-f]{6}\]$", event)
    return any(line.endswith(mark[0]) for line in lines) if mark else event in lines


def add_piece(text, piece):
    """Add an issue, or the events a log lacks. Adding it twice changes nothing."""
    key, block = piece_key(piece), find_block(text, piece_key(piece))
    if block is None:
        require("**Check** " in piece, f"{key} is not in this log")
        return text.rstrip("\n") + "\n\n" + piece.strip() + "\n"
    lines = block.rstrip("\n").splitlines()
    for event in piece_events(piece):
        if has_event(lines, event):
            continue
        at = max((n for n, line in enumerate(lines) if line.startswith("- ") and line[2:12] <= event[2:12]), default=None)
        require(at is not None, f"{key} has an event older than its first report")
        lines.insert(at + 1, event)
    tail = block[len(block.rstrip("\n")):]
    head, history = text.split("\n## History\n", 1)
    return head + "\n## History\n" + history.replace("### " + block, "### " + "\n".join(lines) + tail, 1)


def merge(text, piece):
    new = add_piece(text, piece)
    parse(new)
    return new


def write_log(path, before, after):
    require(path.read_text(encoding="utf-8") == before, "the log changed while this ran, run it again")
    path.write_bytes(after.encode("utf-8"))


def refreshed(raw):
    issues, _ = parse(raw)
    return raw.split(START)[0] + START + "\n\n" + rollup(list(issues.values())) + "\n\n" + END + raw.split(END)[1]


def one_line(name, value, pipe=False):
    value = " ".join((value or "").split())
    require(value, f"supply --{name}")
    require(pipe or "|" not in value, f"leave | out of --{name}")
    require(not SECRET.search(value), f"--{name} looks like it holds a key or password. Describe it without the value")
    return value


def event_line(args, kind):
    evidence = one_line("text", args.text, pipe=True)
    marks = [f"made-by={one_line('made-by', args.made_by).replace(' ', '-')}"] if args.made_by else []
    marks += [f"task={args.task}"] if args.task else []
    marks += [f"e={uuid4().hex[:6]}"]
    return (f"- {date.today()} | {kind} | {one_line('source', args.source)} | {one_line('build', args.build)} | {evidence} [{' '.join(marks)}]")


def record(project, args):
    """Save a new finding, or an event on an existing one, where no branch can lose it."""
    text, hidden = project.view()
    index, _ = parse(text)
    if args.add:
        key = new_id(project, index)
        kind, mode = "report", args.mode
        require(args.severity in SEVERITY and mode in MODES, "supply --severity and --mode")
        piece = (f"### {key}\n\n{args.severity} · {one_line('feature', args.feature)} · {mode} · {one_line('add', args.add)}\n\n"
                 f"**Check** {one_line('closing-check', args.closing_check)}\n\n{event_line(args, kind)}\n")
    else:
        key, kind = args.event.upper(), args.kind
        require(key in index, f"no issue {key}. Search with --find first")
        require(kind, "supply --kind")
        require(kind != "verify" or re.match(r"PASS\s+\S", args.text or ""), "record PASS with evidence")
        mode = index[key].mode
        piece = f"### {key}\n\n{event_line(args, kind)}\n"
    merge(text, piece)
    private, why = args.private, "you asked for that, and --share will leave it out" if args.private else ""
    if not private and key in hidden:
        private, why = True, "its first report is private. If all of it is safe to publish, run --share " + key
    elif project.public and not private:
        if mode in PRIVATE_MODES:
            private, why = True, f"{mode} findings never go in a public log"
        elif PERSONAL.search(piece):
            private, why = True, "it seems to hold something personal or a real address"
        elif not args.public:
            private, why = True, "this repository is public. If it is safe for anyone to read, run --share " + key
    project.save(piece, key, kind, private, KEEP if args.private else SAFE if args.public and not private else "")
    print(f"{key} saved, {'private' if private else 'waiting for the log'}." + (f" Kept private: {why}." if why else ""))
    if os.environ.get("CLAUDE_CODE_REMOTE") == "true":
        print("This cloud computer is temporary. Copy this finding into your final message:\n" + piece)


def share(project, key):
    """Move a private finding to the queue for the log, after someone judged it safe."""
    mine = [(p, piece) for p, private, piece in project.waiting() if private and piece_key(piece) == key]
    kept = [p for p, _ in mine if p.stem.endswith(KEEP)]
    moving = [(p, piece) for p, piece in mine if p not in kept]
    require(moving, f"{key} was saved with --private, so it stays here" if kept else f"no private finding {key}")
    text, hidden = project.view()
    issue = parse(text)[0].get(key)
    require(issue, f"{key} cannot be read")
    require(key not in hidden or any("**Check** " in piece for _, piece in moving),
            f"the first report of {key} was saved with --private, so all of it stays here")
    require(not project.public or issue.mode not in PRIVATE_MODES, f"{issue.mode} findings never go in a public log")
    for _, piece in moving:
        require(not project.public or not PERSONAL.search(piece),
                f"{key} seems to hold something personal or a real address. Add a new finding without it")
    box = project.folder / "inbox"
    box.mkdir(mode=0o700, exist_ok=True)
    print(f"{key} is now waiting for the log. This is what others will read:")
    for path, piece in moving:
        path.rename(box / f"{path.stem}{SAFE}.md")
        print(piece)
    if kept:
        print(f"Left out, because they were saved with --private: {len(kept)}.")


def collect(project):
    """Add the shareable findings to this branch's log. They stay saved until main has them."""
    require(not project.log_owner, f"the log lives in {project.log_owner}. Collect there")
    require(project.log.is_file(), "this branch has no log yet. Start from current main")
    raw = text = project.log.read_text(encoding="utf-8")
    added, stuck = 0, []
    for path, private, piece in project.waiting():
        if private:
            continue
        try:
            require(not project.public or path.stem.endswith(SAFE),
                    "nobody has said strangers may read this. Save it again with --public if they may")
            after = merge(text, piece)
            mode = parse(after)[0][piece_key(piece)].mode
            require(not project.public or mode not in PRIVATE_MODES, f"{mode} findings never go in a public log")
            require(not project.public or not PERSONAL.search(piece), "holds something personal or a real address")
            added += after != text
            text = after
        except (ValueError, IndexError) as error:
            stuck.append(f"  {path.name} · {error}")
    text = refreshed(text)
    if text != raw:
        write_log(project.log, raw, text)
    print(f"Added {added}. Private findings left out {sum(1 for _, private, _ in project.waiting() if private)}.")
    if stuck:
        print("Still waiting, because they do not fit the log as it is:", *stuck, sep="\n")


def new_id(project, index):
    while True:
        key = project.prefix + "-" + uuid4().hex[:6].upper()
        if key not in index:
            return key


def quality(issues):
    """Counts by who made the thing with the problem. Counts are clues: harder work attracts more problems."""
    table = defaultdict(Counter)
    for i in issues:
        for _, line in i.events:
            maker = re.search(r"made-by=(\S+?)(?: |\])", line)
            if not maker:
                continue
            row, kind, source = table[maker[1]], line.split(" | ")[1], line.split(" | ")[2].casefold()
            row[kind] += 1
            row["asked by the owner"] += kind == "report" and source == "owner"
            for task in re.findall(r"\btask=([a-z-]+)(?= |\])", line):
                row["task " + task] += 1
    for maker in sorted(table):
        print(maker + " · " + ", ".join(f"{k} {n}" for k, n in table[maker].items() if n))
    print("No findings name who made the work yet." if not table else
          "These are counts, not a score. Compare tools on the same task before choosing between them.")


def check_copies(root):
    """The shared files must be the ones the master copy installed."""
    lock = root / SKILL / "installed.json"
    if not lock.is_file():
        return
    for name, want in json.loads(lock.read_text(encoding="utf-8"))["files"].items():
        path = root / name
        got = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() if path.is_file() else None
        require(got == want, f"{name} differs from the shared copy. Change it in the issue-logger folder, then install it again")


def counts(values):
    return ", ".join(f"{name} {n}" for name, n in Counter(values).most_common()) or "none"


def rollup(issues, private=()):
    active = sorted((i for i in issues if i.state in ACTIVE),
                    key=lambda i: (SEVERITY.index(i.severity), ACTIVE.index(i.state), i.feature))
    totals = Counter(i.severity for i in active)
    levels = " · ".join(f"{totals[s]} {s.lower()}" for s in SEVERITY if totals[s])
    lines = [f"**{len(active)} active**" + (" · " + levels if levels else ""), ""]
    for i in active:
        repeat = f" ×{i.reports}" if i.reports > 1 else ""
        lines.append(f"- [{i.key}](#{i.key.lower()}){repeat} · {i.severity} · {i.state} · {i.feature} · {i.title}"
                     + (" · private, do not publish" if i.key in private else ""))
        if i.severity in {"Blocker", "High"}:
            lines.append(f"  - **Next check** {i.check}")
    def number(n, noun):
        return f"{n} {noun}" + ("" if n == 1 else "s")

    lines.extend(["", " · ".join((number(len(issues), "issue"),
                                  number(sum(i.reports for i in issues), "report"),
                                  number(sum(len(i.returns) for i in issues), "regression"))),
                  "", f"**Status** · {counts(i.state for i in issues)}",
                  "", f"**Active by failure type** · {counts(i.mode for i in active)}"])
    return "\n".join(lines)


def trends(issues, coverage, private=()):
    new, recurring = defaultdict(list), defaultdict(list)
    for i in issues:
        if i.first and i.state != "Refuted":
            new[i.first].append(i)
        for build in i.returns:
            recurring[build].append(i)
    for build in dict.fromkeys([*coverage, *new, *recurring]):
        print(f"{build} — {coverage.get(build, 'coverage unknown')}")
        for name, group in (("First confirmed", new[build]), ("Regressions", recurring[build])):
            details = counts(f"{i.feature}/{i.mode}" for i in group)
            ids = ", ".join(i.key + (" private" if i.key in private else "") for i in group)
            print(f"  {name} {len(group)} · {details}" + (f" ({ids})" if ids else ""))
    print("Compare builds with equivalent coverage. Reports and pending claims do not add defects.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=Path(__file__).resolve().parents[1], help="the project, when this script is not in it")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--add", metavar="TITLE", help="save a new finding")
    mode.add_argument("--event", metavar="ID", help="save a repeat, fix, check or note on an existing issue")
    mode.add_argument("--pending", action="store_true", help="findings waiting for the log, and private ones")
    mode.add_argument("--share", metavar="ID", help="let a private finding into the log, once judged safe")
    mode.add_argument("--collect", action="store_true", help="add the waiting findings to this branch's log")
    mode.add_argument("--find", metavar="TERM", help="search every status, including past fixes")
    mode.add_argument("--since", type=date.fromisoformat, metavar="YYYY-MM-DD", help="all activity from this date inclusive")
    mode.add_argument("--quality", action="store_true", help="counts by the tool and model that made the work")
    mode.add_argument("--trends", action="store_true", help="first confirmations and regressions by build")
    mode.add_argument("--init", action="store_true", help="create a missing log without replacing an existing file")
    mode.add_argument("--refresh", action="store_true", help="replace only the marked summary")
    mode.add_argument("--check", action="store_true", help="validate the log, its summary and the shared files")
    mode.add_argument("--id", action="store_true", help="suggest an unused ID")
    detail = parser.add_argument_group("details for --add and --event")
    detail.add_argument("--severity", choices=SEVERITY)
    detail.add_argument("--feature", help="lower-case name, such as sign-in")
    detail.add_argument("--mode", choices=MODES, help="failure type")
    detail.add_argument("--closing-check", help="what would show it is fixed")
    detail.add_argument("--kind", choices="report confirm fix verify reopen refute note".split())
    detail.add_argument("--source", help="who saw or did it: Owner, Claude, Codex, Gemini or a check's name. No personal names")
    detail.add_argument("--build", default="unknown", help="commit or version")
    detail.add_argument("--text", help="what happened, what should have happened, and the evidence")
    detail.add_argument("--made-by", help="tool and model that made the work with the problem, such as codex/gpt-6")
    detail.add_argument("--task", choices=TASKS)
    seen = detail.add_mutually_exclusive_group()
    seen.add_argument("--private", action="store_true", help="never put it in the log")
    seen.add_argument("--public", action="store_true", help="in a public repository: safe for anyone to read")
    args = parser.parse_args()
    project = Project(args.root)

    if args.init:
        project.log = project.root / "docs/ISSUES.md"
        project.log.parent.mkdir(parents=True, exist_ok=True)
        with project.log.open("xb") as log:
            log.write(refreshed(EMPTY).encode("utf-8"))
        return
    if args.refresh or args.check:
        check_copies(project.root)
        if project.log_owner:
            return print(f"Shared files checked. The log lives in {project.log_owner}.")
        log = project.root / "docs/ISSUES.md"
        raw = log.read_text(encoding="utf-8")
        updated = refreshed(raw)
        if args.refresh:
            return write_log(log, raw, updated) if updated != raw else None
        require(updated == raw, "summary is stale, run --refresh")
        issues = parse(raw)[0].values()
        if project.public:
            for i in issues:
                require(i.mode not in PRIVATE_MODES and not PERSONAL.search(i.body), f"{i.key} should not be in a public log")
            require(not PERSONAL.search(raw), "the log seems to hold something personal or a real address")
        require(not SECRET.search(raw), "the log seems to hold a key or password")
        return print(f"Issue log and summary checked. Total records checked {len(issues)}.")

    try:
        project.settle()
    except (ValueError, IndexError, OSError, subprocess.SubprocessError):
        pass  # tidying up must never stop a search or a save
    if args.add or args.event or args.share or args.collect:
        try:
            with project.locked():
                if args.share:
                    return share(project, args.share.upper())
                return collect(project) if args.collect else record(project, args)
        except OSError as error:
            raise ValueError(f"NOT SAVED: {error}. Put the finding in your final message and say it was not saved") from error
    raw, private = project.view()
    index, coverage = parse(raw)
    issues = list(index.values())
    label = lambda i: f"{i.key} · {i.state}" + (" · private" if i.key in private else "")
    if args.id:
        return print(new_id(project, index))
    if args.pending:
        for path, hidden, piece in project.waiting():
            issue = index.get(piece_key(piece))
            print(f"{piece_key(piece)} · {'private' if hidden else 'waiting'} · {issue.title if issue else path.name}")
    elif args.find is not None:
        matches = [i for i in issues if args.find.casefold() in i.body.casefold()]
        if not matches:
            print("No matching history. Check related features and failure types.")
        for i in matches:
            print(f"{label(i)} · {i.feature}/{i.mode} · {i.title}\n  Check {i.check}")
    elif args.trends:
        trends(issues, coverage, private)
    elif args.quality:
        quality(issues)
    elif args.since:
        for i in issues:
            changes = [line for day, line in i.events if day >= args.since]
            if changes:
                print(f"{label(i)} · {i.severity} · {i.feature} · {i.title}")
                for line in changes:
                    print(line + (" (private, do not publish)" if line in project.private_events else ""))
    else:
        print(rollup(issues, private))
        boxes = Counter(hidden for _, hidden, _ in project.waiting())
        print(f"\n**Not in the log yet** · {boxes[False]} waiting, {boxes[True]} private")
    for note in project.notes:
        print(note)

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        main()
    except (ValueError, IndexError, OSError) as error:
        raise SystemExit(f"Issue log — {error}")
