"""Owner-operated continuous delivery for one already connected Mac gateway."""

import fcntl
import hashlib
import json
import os
import plistlib
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import control as host
import origin
import receipt
from authority import pair, private, save

SHA = r"[a-f0-9]{40}"
PENDING = "delivery-pending.json"
SETTINGS = ("apps.json", "profile.json", "credits.json", "tester-models.json", "alpha-apps.json",
            "tunnel-id", "tunnel.json", "ingress.json")
LIMIT = 900


class Hold(Exception):
    """Only fixed operator-facing messages. Never relay CLI errors, tokens or replies."""


def require(ok, message):
    if not ok:
        raise Hold(message)


def git(*args):
    return host.run("git", "-C", host.REPO, *args).decode().strip()


def github(path):
    return json.loads(host.run(
        "gh", "api", "--hostname", "github.com", "--method", "GET",
        "repos/{owner}/{repo}/" + path, timeout=20,
    ))


def evidence():
    """Require the latest successful main push, not a PR check or an older attempt."""
    sha = github("branches/main")["commit"]["sha"]
    require(re.fullmatch(SHA, sha), "Unexpected main revision.")
    runs = github("actions/workflows/checks.yml/runs?branch=main&event=push&per_page=1")
    run, = runs["workflow_runs"]
    require(run["event"] == "push" and run["head_branch"] == "main"
            and run["head_sha"] == sha and run["path"] == ".github/workflows/checks.yml"
            and run["repository"]["id"] == run["head_repository"]["id"]
            and run["status"] == "completed" and run["conclusion"] == "success",
            "Wait for passing main checks.")
    number, attempt = int(run["id"]), int(run["run_attempt"])
    jobs = github(f"actions/runs/{number}/attempts/{attempt}/jobs?per_page=100")
    names = [job["name"] for job in jobs["jobs"]]
    mandatory = ("changes", "scripts", "check (services/ai-gateway)", "all-checks")
    require(len(names) == jobs["total_count"] and all(names.count(n) == 1 for n in mandatory)
            and all(j["head_sha"] == sha and j["conclusion"] == "success" for j in jobs["jobs"]),
            "Incomplete or failed main check evidence.")
    return sha, number, attempt


def clean_source(sha):
    require(git("rev-parse", "HEAD") == sha and not git("status", "--porcelain"),
            "Use a clean, trusted checkout of the verified main revision.")


def watch():
    """One foreground handoff. Never execute a PR or update a user's checkout."""
    print("Waiting for a passing gateway change on main. Ctrl-C stops the wait.")
    while True:
        try:
            sha, _, _ = evidence()
        except Hold:
            time.sleep(90)
            continue
        old = host.release().name
        if old != sha:
            git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin", sha)
            git("merge-base", "--is-ancestor", old, sha)
            paths = git("diff", "--name-only", old, sha, "--",
                        "local/gateway", "services/ai-gateway/service", host.MODELS)
            if any(not name.endswith(".md") for name in paths.splitlines()):
                break
        time.sleep(90)
    print("Verified gateway change on main", sha)
    confirm("prepare " + sha[:12])
    require(evidence()[0] == sha, "Main changed. Restart the watch.")
    # Git manages cleanup. Never force removal of a checkout with saved work.
    parent = Path(tempfile.mkdtemp(prefix="gateway-review-"))
    repo = parent / "candidate"
    git("worktree", "add", "--quiet", "--detach", str(repo), sha)
    try:
        subprocess.run(["make", "-s", "gateway-deliver"], cwd=repo, check=True,
                       env=host.clean() | {"UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never"})
    finally:
        git("worktree", "remove", str(repo))
        parent.rmdir()


def files(folder):
    """Compare every staged module and pin against the approved Git objects."""
    sha = folder.name
    require(re.fullmatch(SHA, sha) and private(folder / "complete").read_text() == sha,
            "Incomplete release.")
    for base, target in (("local/gateway", folder), ("services/ai-gateway/service", folder / "service")):
        private(target, True)
        paths = git("ls-tree", "--name-only", sha + ":" + base).splitlines()
        expected = {p for p in paths if re.fullmatch(
            r"[a-z_0-9]+\.py|apple_app_attest_root\.pem|requirements\.txt", p)}
        require({f.name for f in target.glob("*.py")} == {p for p in expected if p.endswith(".py")},
                "Unexpected Python modules.")
        for name in expected:
            data = host.run("git", "-C", host.REPO, "show", f"{sha}:{base}/{name}")
            require(private(target / name).read_bytes() == data, "Staged file changed.")
    # A release from before the choices has none, and does not look for it.
    if b'RELEASE / "models.json"' in private(folder / "runtime.py").read_bytes():
        require(private(folder / "models.json").read_bytes() == host.models(sha), "Staged file changed.")


def fingerprint():
    h = hashlib.sha256()
    for name in SETTINGS:
        path = host.ROOT / name
        if name in ("credits.json", "alpha-apps.json") and not os.path.lexists(path):
            continue
        h.update(name.encode() + hashlib.sha256(private(path).read_bytes()).digest())
    return h.hexdigest()


def connector_args():
    """Reconnect only the exact existing connector. No creation, DNS or ingress writes."""
    root = host.ROOT
    tunnel = private(root / "tunnel-id").read_text()
    config = root / "ingress.json"
    expected = origin.config(root, host.profile()["host"], tunnel)
    require(json.loads(private(root / "tunnel.json").read_bytes())["TunnelID"] == tunnel
            and json.loads(private(config).read_bytes()) == expected, "Unexpected tunnel settings.")
    return host.tunnel_command("--config", config, "run", tunnel)


def job_matches(job, args):
    name = host.LABEL + job
    path = private(host.AGENTS / (name + ".plist"))
    info = host.run("launchctl", "print", f"{host.DOMAIN}/{name}")
    require(plistlib.loads(path.read_bytes()) == host.plist(job, args)
            and b"state = running" in info
            and all(str(a).encode() in info for a in args[1:] if len(str(a)) > 8),
            "Unexpected running job or login settings.")


def worker(folder):
    host.ready(folder)
    for job in ("bridge", "serve"):
        job_matches(job, host.command(folder, job))
    with httpx.Client(transport=httpx.HTTPTransport(uds=str(host.ROOT / "app.sock")),
                      trust_env=False, timeout=5) as client:
        reply = client.get("http://" + origin.hostname(host.profile()["host"]) + "/status",
                           headers={"CF-Connecting-IP": "127.0.0.1"})
        require(reply.status_code == 401, "Unsigned requests must be denied.")


def event_mark():
    path = private(host.ROOT / "events.log")
    info = path.stat()
    return info.st_ino, info.st_size


def check_events(mark):
    inode, offset = mark
    current, length = event_mark()
    require(current == inode and offset <= length, "Event log rotated. Inspect delivery.")
    with private(host.ROOT / "events.log").open("rb") as stream:
        stream.seek(offset)
        events = [line.split()[-1] for line in stream if line.strip()]
    errors = {b"warm_failed", b"unsettled", b"settle_failed", b"store_failed",
              b"trace_failed", b"internal_error", b"not_configured"}
    require(errors.isdisjoint(events), "Provider, spending or trace error during delivery.")


def public(wait=45):
    base = "https://" + origin.hostname(host.profile()["host"])
    end = time.monotonic() + wait
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=5,
                      headers={"Cache-Control": "no-cache"}) as client:
        while True:
            try:
                for path, expected in (("/healthz", 204), ("/status", 401),
                                       ("/probe/identity", 404), ("/", 404)):
                    response = client.get(base + path)
                    if response.status_code >= 500:
                        break  # The connector can take a few seconds to come up.
                    require(response.status_code == expected
                            and response.headers.get("cf-cache-status", "").upper() != "HIT",
                            "Unexpected public access or cached health response.")
                else:
                    return
            except httpx.HTTPError:
                pass
            require(time.monotonic() < end, "Public health check timed out.")
            time.sleep(2)


def confirm(words):
    require(sys.stdin.isatty() and input(f"Type {words} to approve, or Return to stop. ") == words,
            "No approval. Nothing switched.")


def approve(sha, settings, preview, *, tested):
    if not tested:
        print("No model calls. Live replies, spending and new traces will be untested.")
        print("Interrupt this gateway and switch the existing tunnel only after free checks pass.")
        confirm("promote " + sha[:12])
        return []

    choices = settings.tester.test_models
    require(choices, "Configure at least one tester choice.")
    print("Available provider checks:", ", ".join(sorted(choices)))
    selected = input("Choose one test name or all. Return cancels the release. ")
    require(selected == "all" or selected in choices, "No valid selection. Nothing switched.")
    checks = []
    for name, model in sorted(choices.items()):
        if selected not in ("all", name):
            continue
        _, maximum = preview(name, model, settings.max_output_tokens)
        require(0 < maximum < 10_000, "Review the test price before delivery.")
        print(f"One {model} request. Gateway reservation US$" + f"{maximum/1_000_000:.6f}."
              " Storage usage may also apply. No automatic retry.")
        confirm(f"pay {name} {sha[:12]}")
        checks.append((name, model, maximum))
    print("Interrupt this gateway, run only those checks privately, then switch the existing"
          " tunnel if all pass. On failure restore the previous release.")
    confirm("promote " + sha[:12])
    return checks


def timed_approval(sha, settings, preview, tested):
    """Release the maintenance lock even if the operator walks away mid-prompt."""
    def expired(*_):
        raise Hold("Approval expired. Nothing switched.")

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, LIMIT)
        return approve(sha, settings, preview, tested=tested)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def query(sql):
    # Read the same local-only reporting view as the operator. No external SQL.
    result = host.run("make", "-s", "-C", host.REPO, "query", "OFFLINE=1", "SQL=" + sql,
                      timeout=140, env=host.clean() | {"TZ": "UTC", "UV_OFFLINE": "1",
                                                      "UV_PYTHON_DOWNLOADS": "never"})
    return b"delivery_verified" in result


def trace(request, name, model, maximum):
    sql = receipt.statement(request, name, model, maximum)
    for attempt in range(3):
        if query(sql):
            return
        if attempt < 2:
            time.sleep(2)
    raise Hold("Missing, duplicate or unexpected local trace.")


def start_worker(folder):
    host.stop("connector")
    host.stop("serve")
    host.start("bridge", host.command(folder, "bridge"))
    host.start("serve", host.command(folder, "serve"))
    worker(folder)


def reconnect():
    args = connector_args()
    host.start("connector", args)
    public()
    job_matches("connector", args)


def pointer(key, value):
    path = host.ROOT / key
    if value is None:
        path.unlink(missing_ok=True)
    else:
        save(path, value.encode(), replace=True)


def optional_pointer(name):
    return host.release(name).name if os.path.lexists(host.ROOT / name) else None


def restore(record):
    require(fingerprint() == record["settings"], "Settings changed. Inspect before restoring.")
    before, after = record["before"], record["after"]
    require(all(re.fullmatch(SHA, v) for v in (before, after))
            and host.release().name in (before, after), "Unexpected current release.")
    for key in ("previous", "staged"):
        value = record[key]
        require(value is None or re.fullmatch(SHA, value), "Invalid prior release.")
    old = private(host.ROOT / "releases" / before, True)
    files(old)
    start_worker(old)
    pointer("current", before)
    pointer("previous", record["previous"])
    pointer("staged", record["staged"])
    reconnect()
    (host.ROOT / PENDING).unlink()


def transition(record, checks, send, recheck):
    """Only this block interrupts traffic. All approvals happened with the old worker online."""
    pending = host.ROOT / PENDING
    folder = host.ROOT / "releases" / record["after"]
    save(pending, json.dumps(record).encode())
    try:
        mark = event_mark()
        start_worker(folder)
        for name, model, maximum in checks:
            recheck()
            check_events(mark)
            request = send(name)
            trace(request, name, model, maximum)
            check_events(mark)
            print(name, "stream, spending and local trace verified.")
        worker(folder)
        recheck()
        check_events(mark)
        reconnect()
        recheck()
        pointer("staged", folder.name)
        pointer("previous", record["before"])
        pointer("current", folder.name)
        pending.unlink()
    except (Exception, KeyboardInterrupt) as exc:
        try:
            restore(record)
        except (Exception, KeyboardInterrupt):
            raise Hold("Recovery incomplete. Inspect the pending release and run gateway-rescue.") from None
        reason = str(exc) if isinstance(exc, Hold) else "Release check failed."
        raise Hold(reason + " Previous release restored and checked. Review spending before retrying.") from None


def deliver(action):
    require(action in ("review", "deliver", "deliver-tested"), "Unknown delivery operation.")
    proof = evidence()
    sha = proof[0]
    clean_source(sha)
    old = host.release()
    require(old.name != sha, "Already running that revision. No request sent.")
    git("merge-base", "--is-ancestor", old.name, sha)
    files(old)
    settings_hash = fingerprint()
    target = host.stage(host.REPO, host.ROOT, publish=False)
    require(target.name == sha, "Unexpected staged revision.")
    files(target)
    # Only the verified release supplies the model mapping, prices and tester logic.
    sys.path.insert(0, str(target))
    import runtime
    import try_provider

    require(runtime.RELEASE == target and runtime.ROOT == host.ROOT, "Wrong runtime.")
    settings = runtime.check_tester()
    active = host.profile()["active"]
    pair(host.ROOT / "certificates" / active, margin=30)
    worker(old)
    job_matches("connector", connector_args())
    public()
    host.run(*host.command(target, "check-db"), env=host.clean(), timeout=20)
    require(query("select 'delivery_verified' as result from (select count(*) from local_spans)"),
            "Local reporting is unavailable.")
    record = dict(before=old.name, previous=optional_pointer("previous"),
                  staged=optional_pointer("staged"), after=sha, settings=settings_hash)
    print("Checked main", sha, "and the current gateway.")
    if action == "review":
        require(fingerprint() == settings_hash and evidence() == proof,
                "Settings or main checks changed. Review again.")
        clean_source(sha)
        print("Review complete. No model calls or switch. Run delivery for fresh checks and approval.")
        return
    print("Approvals expire in 15 minutes.")
    expires = time.monotonic() + LIMIT
    checks = timed_approval(sha, settings, try_provider.preview, action == "deliver-tested")
    require(bool(checks) == (action == "deliver-tested"), "Unexpected model test selection.")

    def recheck():
        require(time.monotonic() < expires and fingerprint() == settings_hash
                and host.release() == old and optional_pointer("previous") == record["previous"]
                and optional_pointer("staged") == record["staged"],
                "Approval expired or installation changed.")
        clean_source(sha)
        require(evidence() == proof, "Main or its CI attempt changed.")

    files(target)
    files(old)
    job_matches("connector", connector_args())
    worker(old)
    recheck()
    address = origin.hostname(host.profile()["host"])

    def send(name):
        return try_provider.send(settings, address, Path.home(), name, socket=host.ROOT / "app.sock")

    transition(record, checks, send, recheck)
    print("Live and checked", sha)
    if not checks:
        print("No model requests sent. Live replies, spending and new traces were not tested.")


def main(action):
    os.umask(0o077)
    require(sys.stdin.isatty() and not os.environ.get("CI") and not os.environ.get("GITHUB_ACTIONS"),
            "Use an interactive terminal on the trusted Mac.")
    folder = private(host.ROOT, True)
    pending = folder / PENDING
    if action == "watch":
        require(not os.path.lexists(pending), "Resolve the pending delivery first.")
        watch()
        return
    with private(folder / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "rescue":
            record = json.loads(private(pending).read_bytes())
            require(re.fullmatch(SHA, record["before"]), "Check the pending release.")
            confirm("restore " + record["before"][:12])
            restore(record)
            print("Previous release restored and checked.")
        elif action in ("review", "deliver", "deliver-tested"):
            require(not os.path.lexists(pending), "Resolve the pending delivery first.")
            deliver(action)
        else:
            raise Hold("Unknown delivery operation.")


if __name__ == "__main__":
    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        main(sys.argv[1])
    except Hold as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt):
        sys.exit("Delivery stopped. Check private prerequisites and any pending recovery.")
