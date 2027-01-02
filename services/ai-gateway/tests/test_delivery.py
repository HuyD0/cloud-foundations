"""Offline release rehearsal. No launchd, GitHub, model, cluster or operator account."""

import fcntl
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "local/gateway"))
import control
import delivery
import try_provider
from authority import save

OLD, NEW, PREVIOUS = "a" * 40, "b" * 40, "c" * 40
CHOICES = {"test-gemini": "google/example", "test-openai": "openai/example"}
CHECKS = [(key, model, 200) for key, model in CHOICES.items()]


def evidence(monkeypatch, **changes):
    run = dict(event="push", head_branch="main", head_sha=NEW, path=".github/workflows/checks.yml",
               repository={"id": 1}, head_repository={"id": 1}, status="completed",
               conclusion="success", id=8, run_attempt=3)
    run.update(changes)
    jobs = [dict(name=name, head_sha=NEW, conclusion="success") for name in
            ("changes", "scripts", "check (services/ai-gateway)", "all-checks")]
    responses = {"branches/main": {"commit": {"sha": NEW}},
                 "actions/workflows/checks.yml/runs?branch=main&event=push&per_page=1":
                     {"workflow_runs": [run]},
                 "actions/runs/8/attempts/3/jobs?per_page=100": {"jobs": jobs, "total_count": 4}}
    monkeypatch.setattr(delivery, "github", responses.__getitem__)
    return jobs


@pytest.mark.parametrize("change", [
    {"event": "pull_request"}, {"head_branch": "other"}, {"head_sha": OLD},
    {"head_repository": {"id": 9}}, {"conclusion": "failure"},
    {"path": "other"}, {"status": "in_progress"},
])
def test_never_trust_another_source(monkeypatch, change):
    evidence(monkeypatch, **change)
    with pytest.raises(delivery.Hold):
        delivery.evidence()


@pytest.mark.parametrize("change", [{"conclusion": "skipped"}, {"head_sha": OLD}, {"name": "other"}])
def test_no_stale_or_missing_jobs(monkeypatch, change):
    jobs = evidence(monkeypatch)
    assert delivery.evidence() == (NEW, 8, 3)
    jobs[2].update(change)
    with pytest.raises(delivery.Hold):
        delivery.evidence()


def test_every_gate_must_be_approved_individually(monkeypatch, capsys):
    answers = ["all"] + [f"pay {key} {NEW[:12]}" for key in CHOICES] + [f"promote {NEW[:12]}"]
    settings = SimpleNamespace(tester=SimpleNamespace(test_models=CHOICES), max_output_tokens=64)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    for i in range(len(answers)):
        for bad in ("", "yes", "unknown", answers[i].replace(NEW[:12], OLD[:12]) if i else "*"):
            responses = iter(answers[:i] + [bad])
            monkeypatch.setattr("builtins.input", lambda _: next(responses))
            with pytest.raises(delivery.Hold):
                delivery.approve(NEW, settings, lambda *_: ({}, 200), tested=True)
    responses = iter(answers)
    assert delivery.approve(NEW, settings, lambda *_: ({}, 200), tested=True) == CHECKS
    assert "US$0.000200" in capsys.readouterr().out
    responses = iter(["all"])
    with pytest.raises(delivery.Hold, match="price"):
        delivery.approve(NEW, settings, lambda *_: ({}, 10_000), tested=True)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(delivery.Hold):
        delivery.confirm("pay")


@pytest.mark.parametrize("env", ["GITHUB_ACTIONS", "CI"])
@pytest.mark.parametrize("action", ["deliver", "review", "deliver-tested"])
def test_no_delivery_on_a_runner(monkeypatch, env, action):
    monkeypatch.setenv(env, "true")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    with pytest.raises(delivery.Hold, match="interactive"):
        delivery.main(action)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    for name, value in [("current", OLD), ("previous", PREVIOUS), ("events.log", ""),
                        ("control.lock", ""), *[(key, "unchanged") for key in delivery.SETTINGS]]:
        save(tmp_path / name, value.encode())
    for version in (OLD, NEW, PREVIOUS):
        (tmp_path / "releases" / version).mkdir(parents=True, mode=0o700)
    record = dict(before=OLD, after=NEW, previous=PREVIOUS, staged=None, settings=delivery.fingerprint())
    events = []

    def start(job, args):
        if job == "connector":
            events.append("connect")
        else:
            version = Path(args[2]).parent.name
            events.append(job + ("-new" if version == NEW else "-old"))

    monkeypatch.setattr(control, "start", start)
    monkeypatch.setattr(control, "stop", lambda job: events.append("stop-" + job))
    monkeypatch.setattr(delivery, "worker", lambda folder: events.append("worker-" + folder.name[0]))
    monkeypatch.setattr(delivery, "job_matches", lambda *_: None)
    monkeypatch.setattr(delivery, "public", lambda: events.append("health"))
    monkeypatch.setattr(delivery, "connector_args", lambda: ["existing"])
    monkeypatch.setattr(delivery, "files", lambda *_: None)
    monkeypatch.setattr(delivery, "trace", lambda request, *_: events.append("trace-" + request))
    return record, events


def test_adding_removing_or_changing_alpha_access_needs_fresh_approval(installed, tmp_path):
    record, _ = installed
    path = tmp_path / "alpha-apps.json"
    path.unlink()
    without = delivery.fingerprint()
    save(path, b"{}")
    assert len({without, delivery.fingerprint(), record["settings"]}) == 3


def test_success_after_all_checks_with_one_worker(installed, tmp_path):
    record, events = installed

    def send(name):
        assert (tmp_path / delivery.PENDING).is_file()
        assert control.release().name == OLD
        events.append("send-" + name)
        return name

    delivery.transition(record, CHECKS, send, lambda: events.append("recheck"))
    assert events == ["stop-connector", "stop-serve", "bridge-new", "serve-new", "worker-b",
                      "recheck", "send-test-gemini", "trace-test-gemini", "recheck",
                      "send-test-openai", "trace-test-openai", "worker-b", "recheck",
                      "connect", "health", "recheck"]
    assert control.release().name == NEW and control.release("previous").name == OLD
    assert control.release("staged").name == NEW
    assert not (tmp_path / delivery.PENDING).exists() and delivery.fingerprint() == record["settings"]


@pytest.mark.parametrize("failure", [
    "bridge", "serve", "ready", "recheck", "provider", "trace", "spend",
    "interrupt", "connect", "public", "pointer",
])
def test_failure_restores_without_replaying(monkeypatch, tmp_path, installed, failure):
    record, events = installed
    sent = []
    triggered = False

    def fail_once(step):
        nonlocal triggered
        if not triggered and step == failure:
            triggered = True
            raise RuntimeError("sensitive failure details")

    def start(job, _):
        fail_once("connect" if job == "connector" else job)
        events.append(job)

    def send(choice):
        sent.append(choice)
        fail_once("provider")
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "spend":
            (tmp_path / "events.log").write_text("time settle_failed\n")
        return choice

    original = delivery.pointer

    def save_pointer(key, value):
        if key == "current":
            fail_once("pointer")
        original(key, value)

    monkeypatch.setattr(control, "start", start)
    monkeypatch.setattr(delivery, "worker", lambda _: fail_once("ready"))
    monkeypatch.setattr(delivery, "trace", lambda *_: fail_once("trace"))
    monkeypatch.setattr(delivery, "public", lambda: fail_once("public"))
    monkeypatch.setattr(delivery, "pointer", save_pointer)
    with pytest.raises(delivery.Hold, match="restored and checked") as err:
        delivery.transition(record, CHECKS, send, lambda: fail_once("recheck"))
    assert "sensitive" not in str(err.value)
    assert events[-5:] == ["stop-connector", "stop-serve", "bridge", "serve", "connector"]
    assert sent == list(CHOICES)[:len(sent)] and len(sent) <= 2
    if failure in ("provider", "trace", "interrupt", "spend"):
        assert sent == ["test-gemini"]
    assert control.release().name == OLD and control.release("previous").name == PREVIOUS
    assert not (tmp_path / "staged").exists()
    assert not (tmp_path / delivery.PENDING).exists()


def test_double_failure_blocks_automatic_retry_and_recovers(installed, tmp_path, monkeypatch):
    record, events = installed
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(delivery, "public", lambda: delivery.require(False, "offline"))
    with pytest.raises(delivery.Hold, match="incomplete"):
        delivery.transition(record, CHECKS, lambda *_: "id", lambda: None)
    pending = tmp_path / delivery.PENDING
    assert json.loads(pending.read_text()) == record
    assert pending.stat().st_mode & 0o777 == 0o600
    with pytest.raises(delivery.Hold, match="pending"):
        delivery.main("deliver")
    with pytest.raises(RuntimeError, match="interrupted"):
        control.main("install")
    monkeypatch.setattr("builtins.input", lambda _: "restore " + OLD[:12])
    monkeypatch.setattr(delivery, "public", lambda: None)
    delivery.main("rescue")
    assert not pending.exists() and control.release().name == OLD
    assert events.count("trace-id") == 2


def test_never_overwrite_a_changed_private_profile(tmp_path, installed):
    record, events = installed
    (tmp_path / "profile.json").write_text("other")
    with pytest.raises(delivery.Hold, match="Settings changed"):
        delivery.restore(record)
    assert not events and (tmp_path / "profile.json").read_text() == "other"


def test_only_retry_the_local_read(monkeypatch):
    calls = []
    monkeypatch.setattr(delivery.time, "sleep", lambda _: None)
    monkeypatch.setattr(delivery, "query", lambda sql: calls.append(sql))
    with pytest.raises(delivery.Hold, match="trace"):
        delivery.trace("gw_" + "f" * 32, *CHECKS[0])
    assert len(calls) == 3 and len(set(calls)) == 1


def test_query_is_always_offline_and_utc(monkeypatch):
    def check(*args, **options):
        assert args[0] == "make" and "query" in args and "OFFLINE=1" in args
        assert options["env"]["TZ"] == "UTC" and options["env"]["UV_OFFLINE"] == "1"
        return b"delivery_verified"

    monkeypatch.setattr(control, "run", check)
    assert delivery.query("select 1")


def test_bootout_waits_for_old_process(monkeypatch, tmp_path):
    alive = [True, True, False]
    monkeypatch.setattr(control, "AGENTS", tmp_path)
    monkeypatch.setattr(control, "loaded", lambda job: (len(alive) == 3, False))
    monkeypatch.setattr(control, "run", lambda *_: b"\tpid = 12345\n")
    monkeypatch.setattr(control.time, "sleep", lambda _: None)

    def probe(pid, sig):
        assert pid == 12345 and sig == 0
        if not alive.pop(0):
            raise ProcessLookupError

    monkeypatch.setattr(os, "kill", probe)
    control.stop("serve")
    assert not alive


def test_live_test_uses_private_socket_and_returns_id(monkeypatch, tmp_path, capsys):
    from service.settings import Settings
    from test_gateway import WHOLE
    from test_tester import CHECKS as TEST_CONFIG, SETTINGS

    settings = Settings.from_env(SETTINGS | TEST_CONFIG)
    monkeypatch.setattr(try_provider, "sign_in", lambda *_: "fake")
    socket = tmp_path / "app.sock"
    sent = []

    def answer(request):
        sent.append(request)
        assert request.headers["CF-Connecting-IP"] == "127.0.0.1"
        assert request.headers["authorization"] == "Bearer fake"
        assert request.url.host == "gateway.example.test"
        return httpx.Response(200, content=WHOLE, headers={
            "Content-Type": "text/event-stream", "X-Request-Id": "gw_" + "e" * 32})

    def private(**options):
        assert options == {"uds": str(socket), "retries": 0}
        return httpx.MockTransport(answer)

    monkeypatch.setattr(httpx, "HTTPTransport", private)
    key = try_provider.send(settings, "gateway.example.test", tmp_path, "test-openai", socket=socket)
    assert key == "gw_" + "e" * 32 and len(sent) == 1
    assert "fake" not in capsys.readouterr().out


@pytest.fixture
def prepared(monkeypatch, installed, tmp_path):
    _, events = installed
    release = tmp_path / "releases" / NEW
    proof = [NEW, 7, 1]
    now = [0]
    monkeypatch.setattr(delivery.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(delivery, "evidence", lambda: tuple(proof))
    monkeypatch.setattr(delivery, "git", lambda *args: NEW if args[0] == "rev-parse" else "")
    monkeypatch.setattr(delivery, "query", lambda sql: True)
    monkeypatch.setattr(delivery, "pair", lambda *_a, **_k: None)
    monkeypatch.setattr(control, "profile", lambda: {"host": "gateway.example.test", "active": "example"})
    monkeypatch.setattr(control, "stage", lambda *a, publish: None if publish else release)
    monkeypatch.setattr(control, "run", lambda *args, **kw: None)
    monkeypatch.setattr(sys, "path", list(sys.path))
    settings = SimpleNamespace(tester=SimpleNamespace(test_models=CHOICES), max_output_tokens=64)
    monkeypatch.setitem(sys.modules, "runtime", SimpleNamespace(
        ROOT=tmp_path, RELEASE=release, check_tester=lambda: settings))
    monkeypatch.setattr(try_provider, "preview", lambda *_: ({}, 200))
    monkeypatch.setattr(try_provider, "send", lambda *args, **kw: events.append("sent-" + args[-1]) or args[-1])
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    return events, proof, now


def test_review_leaves_current_and_staged_untouched(prepared, monkeypatch, tmp_path, capsys):
    events, _, _ = prepared
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected prompt"))
    delivery.main("review")
    assert events == ["worker-a", "health"]
    assert "Review complete" in capsys.readouterr().out
    assert control.release().name == OLD and not (tmp_path / "staged").exists()
    assert not (tmp_path / delivery.PENDING).exists()


@pytest.mark.parametrize("answer", ["", "yes", "all", "promote " + OLD[:12], "promote " + NEW[:12]])
def test_normal_delivery_never_requests_a_model(prepared, monkeypatch, capsys, answer):
    events, _, _ = prepared
    prompts = []
    monkeypatch.setattr("builtins.input", lambda message: prompts.append(message) or answer)
    monkeypatch.setattr(try_provider, "preview", lambda *_: pytest.fail("unexpected quote"))
    monkeypatch.setattr(try_provider, "send", lambda *_a, **_k: pytest.fail("unexpected request"))
    if answer == "promote " + NEW[:12]:
        delivery.main("deliver")
        assert control.release().name == NEW
        assert events.count("health") == 2 and events.count("worker-b") == 2
        assert "No model requests sent" in capsys.readouterr().out
    else:
        with pytest.raises(delivery.Hold, match="No approval"):
            delivery.main("deliver")
        assert events == ["worker-a", "health"] and control.release().name == OLD
    assert len(prompts) == 1 and "promote " + NEW[:12] in prompts[0]
    assert not any(step.startswith("trace-") for step in events)


@pytest.mark.parametrize("choice", CHOICES)
def test_only_the_requested_model_runs_once(prepared, monkeypatch, choice):
    events, _, _ = prepared
    inputs = iter([choice, f"pay {choice} {NEW[:12]}", f"promote {NEW[:12]}"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    delivery.main("deliver-tested")
    assert [e for e in events if e.startswith(("sent-", "trace-"))] == ["sent-" + choice, "trace-" + choice]
    assert control.release().name == NEW


def test_normal_delivery_restores_old_worker_if_public_check_fails(prepared, monkeypatch, tmp_path):
    events, _, _ = prepared
    monkeypatch.setattr("builtins.input", lambda _: "promote " + NEW[:12])
    responses = iter([True, False, True])
    monkeypatch.setattr(delivery, "public", lambda: delivery.require(next(responses), "unavailable"))
    with pytest.raises(delivery.Hold, match="restored and checked"):
        delivery.main("deliver")
    assert events.count("connect") == 2 and control.release().name == OLD
    assert not any(step.startswith(("sent-", "trace-")) for step in events)
    assert not (tmp_path / delivery.PENDING).exists()


@pytest.mark.parametrize("action,checks", [("deliver", CHECKS), ("deliver-tested", [])])
def test_wrong_mode_never_reaches_the_switch(prepared, monkeypatch, action, checks):
    events, _, _ = prepared
    monkeypatch.setattr(delivery, "timed_approval", lambda *_: checks)
    with pytest.raises(delivery.Hold, match="selection"):
        delivery.main(action)
    assert events == ["worker-a", "health"] and control.release().name == OLD


@pytest.mark.parametrize("before_timeout", [[], ["all"], ["all", "pay test-gemini " + NEW[:12]],
                                             ["test-openai", "pay test-openai " + NEW[:12]]])
def test_unanswered_prompts_expire_and_unlock(prepared, monkeypatch, tmp_path, before_timeout):
    events, _, _ = prepared
    inputs = iter(before_timeout)
    timers = []
    alarm = delivery.signal.SIGALRM
    previous = delivery.signal.getsignal(alarm)
    monkeypatch.setattr(delivery.signal, "setitimer", lambda _, seconds: timers.append(seconds))

    def idle(_):
        answer = next(inputs, None)
        if answer is None:
            delivery.signal.getsignal(alarm)(alarm, None)
        return answer

    monkeypatch.setattr("builtins.input", idle)
    with pytest.raises(delivery.Hold, match="expired"):
        delivery.main("deliver-tested" if before_timeout else "deliver")
    assert timers == [delivery.LIMIT, 0] and delivery.signal.getsignal(alarm) == previous
    assert events == ["worker-a", "health"] and control.release().name == OLD
    assert control.release("previous").name == PREVIOUS and (tmp_path / "releases" / NEW).is_dir()
    assert not (tmp_path / delivery.PENDING).exists()
    with (tmp_path / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("action", ["deliver", "deliver-tested"])
@pytest.mark.parametrize("change", ["main", "attempt", "settings", "expiry", None])
def test_full_delivery_rechecks_after_consent(monkeypatch, prepared, tmp_path, change, action):
    events, proof, now = prepared

    def approve(*_, tested):
        assert tested == (action == "deliver-tested")
        if change == "attempt":
            proof[2] += 1
        elif change == "main":
            proof[0] = "d" * 40
        elif change == "settings":
            (tmp_path / "credits.json").write_text("different")
        elif change == "expiry":
            now[0] += delivery.LIMIT
        return CHECKS if tested else []

    monkeypatch.setattr(delivery, "approve", approve)
    if change is None:
        delivery.deliver(action)
        assert control.release().name == NEW
        assert ("trace-test-openai" in events) == (action == "deliver-tested")
    else:
        with pytest.raises(delivery.Hold):
            delivery.deliver(action)
        assert "stop-connector" not in events and control.release().name == OLD


@pytest.mark.parametrize("changed", ["local/gateway/runtime.py", "ai-gateway/models.auto.tfvars"])
def test_watch_only_hands_off_a_passing_change_in_a_clean_checkout(installed, monkeypatch, tmp_path, changed):
    revisions = iter([OLD, NEW, NEW])
    monkeypatch.setattr(delivery, "evidence", lambda: (next(revisions), 5, 1))
    monkeypatch.setattr(delivery.time, "sleep", lambda _: None)
    monkeypatch.setattr(delivery.tempfile, "mkdtemp", lambda **_: str(tmp_path / "review"))
    (tmp_path / "review").mkdir()
    steps = []
    monkeypatch.setattr(delivery, "git", lambda *a: steps.append(a) or changed)
    monkeypatch.setattr(delivery, "confirm", lambda words: steps.append((words,)))
    monkeypatch.setattr(delivery, "subprocess", SimpleNamespace(run=lambda args, **kw: steps.append(
        (tuple(args), kw["cwd"], kw["check"]))))
    delivery.watch()
    assert control.MODELS in steps[2]  # a change to the models alone is a new release too
    assert steps[3] == ("prepare " + NEW[:12],)
    assert steps[4][:3] == ("worktree", "add", "--quiet") and steps[4][-1] == NEW
    assert steps[5] == (("make", "-s", "gateway-deliver"), tmp_path / "review/candidate", True)
    assert steps[6][:2] == ("worktree", "remove") and "--force" not in steps[6]


@pytest.mark.parametrize("response", [200, 302, 403])
def test_public_probe_blocks_exposed_identity_and_redirects(monkeypatch, response):
    client = httpx.Client

    def handler(request):
        assert request.url.scheme == "https" and request.method == "GET"
        assert "authorization" not in request.headers
        statuses = {"/healthz": 204, "/status": 401, "/probe/identity": response}
        return httpx.Response(statuses[request.url.path])

    monkeypatch.setattr(control, "profile", lambda: {"host": "gateway.example.test"})
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    with pytest.raises(delivery.Hold, match="public access"):
        delivery.public()


def test_a_release_holds_the_models_of_its_own_commit(monkeypatch, tmp_path):
    """Stage for real from a small repository, then compare as a delivery does."""
    import subprocess

    repo, root = tmp_path / "repo", tmp_path / "root"
    source = Path(control.__file__).resolve().parents[2]
    for name in ("local/gateway", "services/ai-gateway/service"):
        (repo / name).mkdir(parents=True)
    for name in ("local/gateway/runtime.py", "services/ai-gateway/service/prices.py", control.MODELS):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes((source / name).read_bytes())
    git = ("git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test")
    for args in (("init", "-q"), ("add", "."), ("commit", "-qm", "x", "--no-verify")):
        subprocess.run((*git, *args), check=True, capture_output=True)
    for path in (root, root / "releases"):
        path.mkdir(mode=0o700)
    real = control.run
    monkeypatch.setattr(control, "run", lambda *a, **kw: real(*a, **kw) if a[0] == "git" else b"")
    monkeypatch.setattr(control, "REPO", repo)
    release = control.stage(repo, root)
    kept = json.loads((release / "models.json").read_text())
    assert kept == control.provision.chosen((source / control.MODELS).read_text()) and len(kept["choices"]) > 1
    monkeypatch.setattr(delivery, "git", lambda *a: real("git", "-C", repo, *a).decode().strip())
    delivery.files(release)
    (release / "models.json").write_text("{}")
    with pytest.raises(delivery.Hold):
        delivery.files(release)
    (release / "models.json").unlink()
    with pytest.raises((delivery.Hold, OSError)):
        delivery.files(release)

    # A release from before the choices names only the tester's file, and is still accepted.
    (repo / "local/gateway/runtime.py").write_text('NAME = "tester-models.json"\n')
    subprocess.run((*git, "commit", "-qam", "old", "--no-verify"), check=True, capture_output=True)
    old = control.stage(repo, root)
    (old / "models.json").unlink()
    delivery.files(old)
