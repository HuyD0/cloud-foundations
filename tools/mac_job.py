"""One heavy job per Mac account, including worktrees and temporary CI homes.

Keep the ticket format and time windows compatible with the shared Mac guard.
"""
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
import tempfile
from pathlib import Path

MIN_FREE = 20 * 1024**3
SWAP_RATE = 64 * 1024**2
WAIT = 1800
HEAD_START = 600
BACKGROUND_DELAY = 120


def background(command, kind=None):
    """Only defer known local work. Explicit development and required jobs keep their place."""
    purpose = os.environ.get("LOCAL_CI_PURPOSE")
    if purpose:
        return purpose in ("background", "rehearsal")
    if not command or kind in ("alpha", "vm", "docker"):
        return False
    tool = Path(os.fsdecode(command[0])).name
    args = list(command[1:])
    full = tool == "make" and args in (["check"], ["--no-print-directory", "-j1", "check-all"])
    return kind == "batch" or full or "--rehearse" in args or "--rehearsal" in args


LIMIT = 4 * 1024**3
GRACE = 15


def busy(path):
    import fcntl
    try:
        with path.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


class RunStats:
    """Local, bounded routing observations. Never persist argv, paths or test output."""

    def __init__(self, folder, command, kind=None, project_key=None):
        import hashlib
        import time as clock
        self.queued = clock.monotonic()
        self.started = None
        self.peak = None
        self.failed_limit = False
        self.root = folder.parent if folder.name == "small" else folder
        self.deferred = (os.environ.get("GITHUB_ACTIONS") != "true"
                         and background(command, kind) and not (self.root / "strict-fifo").exists())
        self.disabled = (self.root / "logging-off").exists()
        if self.disabled:
            return
        args = [os.fsdecode(a) for a in command]
        tool = Path(args[0]).name if args else ""
        if tool not in ("make", "npm", "uv", "swift", "xcodebuild", "xcrun", "go", "pytest"):
            tool = "python" if tool.lower().startswith("python") else "other"
        task = next((w for w in ("pytest", "unittest", "archive", "test", "check", "build",
                                  "infra-check", "gateway-db-test", "gateway-billing-test") if w in args), "other")
        files = sum(a.endswith((".py", ".swift", ".mjs", ".js")) for a in args[1:])
        small = folder.name == "small"
        filtered = any(w in ("-k", "--filter", "-only-testing") or w.startswith("-only-testing:")
                       or (w == "-m" and args[i+1:i+2] not in (["pytest"], ["unittest"]))
                       for i, w in enumerate(args))
        self.data = dict(background=self.deferred, queued_at=int(clock.time()), tool=tool,
                         task=kind if kind in ("alpha", "vm", "docker", "pytest", "batch") else task,
                         lane="small" if small else "heavy", reason="reviewed" if small else "default",
                         file_args=files, filtered=filtered,
                         project=None, waiting=None, free_gib=None, pressure=None, other_lane_busy=None)
        with contextlib.suppress(OSError, ValueError):
            cwd = Path.cwd()
            base = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
            meta = base / ".git"
            if meta.is_file():
                with meta.open("rb") as link:
                    path = link.readline(4096).partition(b"gitdir: ")[2].strip()
                if path:
                    meta = (base / os.fsdecode(path)).resolve()
                    if meta.parent.name == "worktrees":
                        meta = meta.parent.parent
            inode = (meta if meta.is_dir() else base).stat().st_ino
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            salt = self.root / ".metrics-key"
            try:
                key = os.open(salt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(key, "wb") as secret:
                    secret.write(os.urandom(32))
            with os.fdopen(os.open(salt, os.O_RDONLY | os.O_NOFOLLOW), "rb") as secret:
                value = secret.read(32)
            if len(value) == 32:
                key = str(inode) if project_key is None else str(project_key)
                self.data["project"] = hashlib.sha256(value + os.fsencode(key)).hexdigest()[:12]
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            self.data["waiting"] = sum(1 for _ in folder.glob("waiting-*.slot"))
            self.data["free_gib"] = int(shutil.disk_usage(self.root if self.root.exists() else Path.home()).free // 1024**3)
            self.data["pressure"] = pressure()
            other = self.root if small else self.root / "small"
            self.data["other_lane_busy"] = busy(other / "heavy.lock")
            self.data["lane_busy"] = busy(folder / "heavy.lock")

    def acquire(self, folder, *, seconds=WAIT, nested=True):
        try:
            fd = reserve(folder, seconds, nested=nested, deferred=self.deferred)
        except SystemExit as exc:
            reason = str(exc).lower()
            outcome = ("low_disk" if "gib" in reason else "pressure" if "pressure" in reason
                       else "busy" if not seconds else "queue_timeout")
            self.finish(outcome)
            raise
        except BaseException:
            self.finish("cancelled")
            raise
        self.started = time.monotonic()
        if not self.disabled:
            self.data["nested"] = fd is None
        return fd

    def finish(self, outcome):
        import fcntl
        import json
        if self.disabled:
            return
        now = time.monotonic()
        row = dict(version=2, queued_at=self.data.pop("queued_at"), features=self.data,
                   result=dict(wait_s=round((self.started if self.started is not None else now) - self.queued, 3),
                               run_s=None if self.started is None else round(now-self.started, 3),
                               peak_tree_mib=None if self.peak is None else round(self.peak / 1024**2, 1),
                               outcome="memory_limit" if self.failed_limit else outcome))
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            flags = os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_APPEND
            with os.fdopen(os.open(self.root / "metrics.lock", flags, 0o600), "ab") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                history = self.root / "metrics"
                history.mkdir(mode=0o700, exist_ok=True)
                log = history / time.strftime("runs-%Y%m%d.jsonl", time.gmtime())
                line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
                total = len(line)
                for old in sorted(history.glob("runs-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].jsonl"), reverse=True):
                    info = old.stat()
                    if old != log and (time.time() - info.st_mtime >= 30*86400 or total+info.st_size > 4*1024**2):
                        old.unlink()
                    else:
                        total += info.st_size
                if total > 4*1024**2:
                    print("Local metrics full for today.", file=sys.stderr)
                    return
                with os.fdopen(os.open(log, flags, 0o600), "ab") as out:
                    out.write(line)
        except OSError:
            print("Could not save local CI metrics.", file=sys.stderr)


_controller = None


@contextlib.contextmanager
def controller_job(folder, kind, project):
    """Controllers dispatch one job at a time. Measure local admission, not upstream wait."""
    global _controller
    stats = RunStats(folder, [], kind, project)
    fd = stats.acquire(folder, seconds=0, nested=False)
    previous, _controller = _controller, stats
    outcome = "controller_error"
    try:
        mark_watched(fd)
        yield
        outcome = "controller_finished"
    finally:
        _controller = previous
        os.close(fd)
        stats.finish(outcome)


def python_test(command):
    """Only recognize a test at the program position, never in a later argument."""
    import re

    words = command.strip().split()
    if not words:
        return False
    if Path(words[0]).name in {"pytest", "py.test"}:
        return True
    if not re.fullmatch(r"python(?:[0-9.]+)?", Path(words[0]).name.lower()):
        return False
    words = words[1:]
    while words and re.fullmatch(r"-[IBuqsEO]+", words[0]):
        words.pop(0)
    if not words:
        return False
    if words[0] == "-m":
        return len(words) > 1 and words[1] in ("pytest", "unittest")
    if Path(words[0]).parts[-2:] in (("tests", "gateway-database.py"), ("tests", "gateway-billing.py")):
        return True
    return bool(re.fullmatch(r"(pytest|py\.test|test_.+\.py|.+[-_]test\.py)", Path(words[0]).name))


class TestBudget:
    """Watch only the test processes of this invocation, never machine-wide jobs."""
    stats = None

    def __init__(self):
        import ctypes
        self.lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        self.since = {}
        self.failed = False
        self.interrupted = {}

    def sample(self, pid):
        import ctypes
        # Darwin rusage_info_v0: UUID, seven counters, footprint, start and exit time.
        info = (ctypes.c_uint64 * 12)()
        if self.lib.proc_pid_rusage(pid, 0, ctypes.byref(info)):
            return None
        return info[9], info[10]

    def tree(self, root):
        import ctypes
        todo = [root]
        visited = set()
        children = (ctypes.c_int * 1024)()
        while todo:
            pid = todo.pop()
            if pid <= 1 or pid in visited:
                continue
            visited.add(pid)
            yield pid
            n = self.lib.proc_listchildpids(pid, children, ctypes.sizeof(children))
            if n > 0:
                todo.extend(children[:n])

    def is_test(self, pid):
        import ctypes
        name = ctypes.create_string_buffer(128)
        if self.lib.proc_name(pid, name, len(name)) <= 0 or not name.value.lower().startswith(b"python"):
            return False
        try:
            # Inspect only this oversized Python descendant. Never log its arguments.
            args = subprocess.check_output(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="],
                                           text=True, timeout=3, stderr=subprocess.DEVNULL)
            return python_test(args)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return False

    def check(self, root, *, self_only=False):
        now = time.monotonic()
        over = {}
        total = 0
        for pid in ([root] if self_only else self.tree(root)):
            sample = self.sample(pid)
            if sample:
                total += sample[0]
            if not sample or sample[0] <= LIMIT:
                continue
            key = (pid, sample[1])
            start = self.since.get(key, now)
            over[key] = start
            if now - start < GRACE or not self.is_test(pid):
                continue
            # Recheck membership, process lifetime and usage immediately before acting.
            if not self_only and pid not in self.tree(root):
                continue
            again = self.sample(pid)
            if not again or again[1] != key[1] or again[0] <= LIMIT:
                over.pop(key)
                continue
            if key in self.interrupted:
                if now - self.interrupted[key] >= 3:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)
                continue
            message = (f"Python test exceeded 4 GiB for 15 seconds ({again[0] / 1024**3:.2f} GiB). "
                       "Test stopped. Check fixture cleanup or split the suite before retrying.\n")
            with contextlib.suppress(OSError):
                os.write(2, message.encode())
            with contextlib.suppress(OSError):
                fd = os.open(directory() / "last-test-limit.txt",
                             os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w") as output:
                    output.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message)
            # Never signal the whole group here. An archive or simulator could be a sibling.
            self.failed = True
            self.interrupted[key] = now
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGINT)
        self.since = over
        if self.stats is not None:
            if total:
                self.stats.peak = max(self.stats.peak or 0, total)
            self.stats.failed_limit |= self.failed


def watch_pytest(config, stats):
    """Also cover direct python -m pytest without a command supervisor."""
    import threading
    done = threading.Event()
    budget = TestBudget()

    budget.stats = stats
    budget.check(os.getpid(), self_only=True)

    class Result:
        outcome = "interrupted"

        def pytest_sessionfinish(self, session, exitstatus):
            self.outcome = "passed" if exitstatus == 0 else "failed"

    result = Result()
    config.pluginmanager.register(result)

    def check():
        while not done.wait(1):
            budget.check(os.getpid(), self_only=True)

    thread = threading.Thread(target=check, daemon=True, name="pytest-memory")
    thread.start()

    def finish():
        done.set()
        thread.join(timeout=4)
        stats.finish(result.outcome)
        if budget.failed:
            raise SystemExit(1)  # A caught interrupt must not turn the check green.

    config.add_cleanup(finish)


def wait_for_tests(child, *, timeout=None, stats=None):
    if sys.platform != "darwin":
        return child.wait(timeout=timeout)
    deadline = None if timeout is None else time.monotonic() + timeout
    budget = TestBudget()
    budget.stats = stats or _controller
    if budget.stats is not None:
        budget.check(child.pid)
    while True:
        remaining = 1 if deadline is None else deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(child.args, timeout)
        try:
            result = child.wait(timeout=min(0.5 if budget.stats is not None else 1, remaining))
            return 1 if budget.failed else result
        except subprocess.TimeoutExpired:
            budget.check(child.pid)


def directory():
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / "Library/Caches/local-ci"


def pressure():
    if sys.platform != "darwin":
        return 1
    return int(subprocess.check_output(
        ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"], timeout=3))


def swapped_out():
    output = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=3)
    for line in output.splitlines():
        if line.startswith("Swapouts:"):
            return int(line.split()[1].rstrip(".")) * os.sysconf("SC_PAGE_SIZE")
    raise ValueError("missing swap counter")


def memory_busy():
    # Old swap can stay allocated long after a job exits. Sample current writes.
    try:
        level = pressure()
        if level == 1:
            return False
        if level != 2:
            return True
        before = swapped_out()
        start = time.monotonic()
        time.sleep(0.5)
        delta = swapped_out() - before
        return pressure() >= 4 or delta >= SWAP_RATE * (time.monotonic() - start)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit("Cannot check Mac memory pressure. No job started.") from exc


def mark_watched(fd):
    # Only a live reservation owner writes this. A nested pytest can skip a second timer.
    if fd is not None:
        os.write(fd, b" watched")


def ancestor_holds(fd, folder, *, watched=False):
    # Only consulted after a failed flock. An environment marker alone proves nothing.
    owner, _, marker = os.pread(fd, 32, 0).strip().partition(b" ")
    if watched and marker != b"watched":
        return False
    owner, _, descriptor = owner.partition(b":")
    claimed = int(owner) if owner.isdigit() else 0
    if claimed == os.getpid():
        # A legacy holder may leave stale metadata, even our own PID. Check the
        # original descriptor still holds this file before nesting in-process.
        import fcntl
        if not descriptor.isdigit() or int(descriptor) == fd:
            return False
        try:
            held = int(descriptor)
            if not os.path.samestat(os.fstat(held), os.fstat(fd)):
                return False
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (OSError, OverflowError):
            return False
    pid = os.getppid()
    parents = []
    try:
        while pid > 1 and pid not in parents:
            parents.append(pid)
            if pid == claimed:
                if sys.platform != "darwin":
                    return True
                # Older supervisors do not update the PID. Check the live descriptor.
                break
            pid = int(subprocess.check_output(
                ["/bin/ps", "-p", str(pid), "-o", "ppid="], timeout=2))
        # Older checkouts flock the same file but write no PID. Require an actual
        # ancestor with the file open before allowing their nested build tools.
        if watched and claimed not in parents:
            return False
        if sys.platform == "darwin" and parents and (
            claimed in parents or os.environ.get("LOCAL_CI_GUARDED") == "1"
        ):
            found = subprocess.run(
                ["/usr/sbin/lsof", "-nP", "-t", "-a", "-p", ",".join(map(str, parents)),
                 str(folder / "heavy.lock")],
                capture_output=True, text=True, timeout=4)
            candidates = [claimed] if watched else parents
            return found.returncode == 0 and any(str(p) in found.stdout.split() for p in candidates)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return False


def ahead(ticket):
    """Check only older requests. Kernel locks distinguish live and abandoned tickets."""
    import fcntl

    for entry in ticket.parent.glob("waiting-*.slot"):
        if entry.name >= ticket.name:
            continue
        try:
            fd = os.open(entry, os.O_RDWR | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            entry.unlink(missing_ok=True)
        finally:
            os.close(fd)
    return False


def reserve(folder, seconds=WAIT, *, nested=False, deferred=False):
    import fcntl

    if nested and covered(folder=folder):
        return None
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=folder, prefix=".request-")
    ticket = Path(name)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        # Python 3.9 on macOS uses a per-process epoch for monotonic_ns().
        order = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        # Order waiting tickets only. A lone request starts immediately.
        if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
            order = max(order // 1000, order - HEAD_START * 10**9)
        elif deferred:
            order += BACKGROUND_DELAY * 10**9
            if seconds:  # Keep a nonblocking probe nonblocking.
                seconds += BACKGROUND_DELAY
        visible = folder / f"waiting-{order:020d}-{ticket.name}.slot"
        ticket.rename(visible)
        ticket = visible
        return admit(ticket, seconds, nested)
    finally:
        ticket.unlink(missing_ok=True)
        os.close(fd)


def admit(ticket, seconds, nested):
    import fcntl

    folder = ticket.parent
    deadline = time.monotonic() + seconds
    announced = None
    inspect_after = time.monotonic() + 30  # reserve already checked the live parent.
    while True:
        fd = os.open(folder / "heavy.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # An external waiter rarely changes its parent. Keep retrying
                # the cheap lock, but avoid starting ps on every poll.
                if nested and time.monotonic() >= inspect_after:
                    if ancestor_holds(fd, folder):
                        return None
                    inspect_after = time.monotonic() + 30
                reason = ("Another small check is running." if folder.name == "small"
                          else "Another large build is running.")
            else:
                if shutil.disk_usage(folder).free < MIN_FREE:
                    raise SystemExit("Less than 20 GiB free. Leave space for builds and macOS swap.")
                if ahead(ticket):
                    reason = "An earlier Mac job is waiting."
                elif memory_busy():
                    reason = "High memory pressure or rapid swapping on the Mac."
                else:
                    # Do not advertise a waiter that is deferring its start.
                    os.ftruncate(fd, 0)
                    os.write(fd, f"{os.getpid()}:{fd}".encode())
                    result, fd = fd, None
                    return result
        finally:
            if fd is not None:
                os.close(fd)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit(reason + " No job started. Retry later.")
        if reason != announced:
            print(reason + " Waiting for the shared Mac slot.", file=sys.stderr, flush=True)
            announced = reason
        time.sleep(min(remaining, 2))


@contextlib.contextmanager
def slot(folder=None, *, seconds=WAIT, nested=False):
    fd = reserve(folder or directory(), seconds, nested=nested)
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def job_folder(small=False):
    # The small slot is bounded too. Never turn an existing heavy reservation
    # into a request for a second resource.
    if small and not (directory() / "strict-fifo").exists() and not covered():
        return directory() / "small"
    return directory()


def hold_for_pytest(config, *, small_files=()):
    if sys.platform == "darwin" and not getattr(config.option, "collectonly", False):
        try:
            args = [str(a) for a in config.invocation_params.args if a not in ("-q", "-v")]
            small = (len(args) == 1 and args[0] in small_files) or tuple(args) in small_files
            folder = job_folder(small)
            stats = RunStats(folder, ["pytest", *args], "pytest")
            fd = stats.acquire(folder)
        except SystemExit as exc:
            import pytest
            raise pytest.UsageError(str(exc)) from exc
        if fd is not None:
            config.add_cleanup(lambda: os.close(fd))
        if fd is not None or not covered(folder=folder, watched=True):
            watch_pytest(config, stats)


def covered(*, watched=False, folder=None):
    import fcntl

    folder = folder or directory()
    try:
        with os.fdopen(os.open(folder / "heavy.lock", os.O_RDWR | os.O_NOFOLLOW), "r+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return ancestor_holds(handle.fileno(), folder, watched=watched)
    except FileNotFoundError:
        pass
    return False


class Cancelled(BaseException):
    pass


def run_step(command, stats):
    # Only the supervisor owns a reservation. Never pass its fd to a helper.
    child = subprocess.Popen(command, start_new_session=True, close_fds=True,
                             env=dict(os.environ, LOCAL_CI_GUARDED="1"))

    # Interrupt wait first. Waiting inside the handler re-enters Popen's wait lock.
    def cancel(sig, _frame):
        raise Cancelled(sig)

    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {sig: signal.signal(sig, cancel) for sig in signals}
    try:
        code = wait_for_tests(child, stats=stats)
        return code if code >= 0 else 128 - code
    except Cancelled as exc:
        signum = exc.args[0]
        for sig in signals:
            signal.signal(sig, signal.SIG_IGN)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signum)
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        raise
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def phases(steps):
    for number, step in enumerate(steps, 1):
        if number > 1 and sys.platform == "darwin":
            # Never park a job in the queue while it holds a reservation.
            if shutil.disk_usage(directory()).free < MIN_FREE:
                raise SystemExit("Less than 20 GiB free. Next check stopped before launch.")
            if memory_busy():
                raise SystemExit("High memory pressure or rapid swapping. Next check stopped before launch.")
        if len(steps) > 1:
            print(f"Running check {number} of {len(steps)}", file=sys.stderr, flush=True)
        yield step


def supervise(command, folder, *, replace_nested=False, following=()):
    stats = RunStats(folder, command, "batch" if following else None)
    fd = stats.acquire(folder)
    if fd is None and replace_nested and not following:
        os.execvpe(command[0], command, dict(os.environ, LOCAL_CI_GUARDED="1"))
    outcome = "failed"
    try:
        mark_watched(fd)
        for step in phases((command, *following)):
            code = run_step(step, stats)
            if code:
                return code
        outcome = "passed"
        return 0
    except Cancelled as exc:
        outcome = "cancelled"
        return 128 + exc.args[0]
    finally:
        if fd is not None:
            os.close(fd)
        stats.finish(outcome)


def batch(steps):
    """Run one job's related checks in order. Preserve argv and stop at the first failure."""
    if not steps or any(not step or not step[0] for step in steps):
        raise SystemExit("Usage: mac_job.py --batch COMMAND [ARGS...] ::: COMMAND [ARGS...]")
    if sys.platform == "darwin" and not covered(watched=True):
        return supervise(steps[0], directory(), following=steps[1:])
    # An existing supervisor watches the whole tree and owns cancellation.
    for step in phases(steps):
        code = subprocess.call(step)
        if code:
            return code if code >= 0 else 128 - code
    return 0


def main(command, *, small=False):
    if not command:
        raise SystemExit("Usage: mac_job.py COMMAND [ARGS...]")
    if command[0] == "--batch":
        steps = [[]]
        for arg in command[1:]:
            if arg == ":::":
                steps.append([])
            else:
                steps[-1].append(arg)
        raise SystemExit(batch(steps))
    if command == ["--held"]:
        raise SystemExit(0 if sys.platform != "darwin" or covered() else 1)
    if sys.platform == "darwin":
        raise SystemExit(supervise(command, job_folder(small), replace_nested=True))
    os.execvp(command[0], command)


if __name__ == "__main__":
    main(sys.argv[1:])
