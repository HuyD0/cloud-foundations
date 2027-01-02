"""Talks to the shared PostgreSQL through kubectl. No address, no open port and no password in a command line.

Everything here takes a `Kube`, so the practice run can use its own throwaway cluster and the same code.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

NAMESPACE = "data"
MOST_CONNECTIONS, KEPT_FREE = 60, 7
NODE = "k3d-foundations-server-0"


class Stop(SystemExit):
    """Ends the command with a plain sentence. Never carries a command or a record."""


def require(ok, why):
    if not ok:
        raise Stop(why)


class Refused(Exception):
    """PostgreSQL said no. `why` is its own code, or one of the words below."""

    def __init__(self, why):
        super().__init__(f"PostgreSQL stopped the command ({why or 'no reason given'})")
        self.why = why


# A login turned away before it gets in has no code, so the reason is found by these words.
AT_THE_DOOR = {b"pg_hba.conf rejects": "door list", b"permission denied for database": "no right to enter",
               b"password authentication failed": "wrong password", b"too many connections for role": "too many connections"}


class Kube:
    """kubectl for one cluster. `command` is how to reach it."""

    def __init__(self, *command):
        self.command = command

    def run(self, *args, data=None, timeout=90, ns=NAMESPACE):
        done = subprocess.run([*self.command, "-n", ns, *args], input=data, capture_output=True, timeout=timeout)
        if done.returncode:
            raise subprocess.CalledProcessError(done.returncode, "kubectl " + args[0])  # not what it said: it may quote a secret
        return done.stdout

    def get(self, kind, name, ns=NAMESPACE):
        return json.loads(self.run("get", kind, name, "--ignore-not-found", "-o", "json", ns=ns) or b"null")

    def create(self, *objects, ns=NAMESPACE):
        for item in objects:
            self.run("create", "-f", "-", data=json.dumps(item).encode(), ns=ns)


@contextmanager
def this_mac():
    """The one local cluster, with a login file that is thrown away afterwards."""
    require(sys.platform == "darwin" and not any(os.getenv(v) for v in ("GITHUB_ACTIONS", "CI", "DOCKER_HOST", "DOCKER_CONTEXT")),
            "Use the Mac that runs the cluster, outside any check.")
    def ask(*args):
        return subprocess.run(args, capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    require(ask("docker", "--context", "desktop-linux", "inspect", "--format",
                '{{index .Config.Labels "foundation.local/managed"}} {{.State.Running}}', NODE) == "mac true",
            "Start the local cluster first: make local-start")
    with tempfile.NamedTemporaryFile() as login:
        login.write(ask("k3d", "kubeconfig", "get", "foundations").encode())
        login.flush()
        kube = Kube("kubectl", "--kubeconfig", login.name, "--request-timeout=60s")
        require(ask("kubectl", "--kubeconfig", login.name, "config", "view", "--minify", "-o",
                    "jsonpath={.clusters[0].cluster.server}") == "https://127.0.0.1:6551", "Unexpected cluster address.")
        yield kube


class Talk:
    """One connection kept open, so a move is one transaction. Commands go in by the keyboard line, not as arguments."""

    def __init__(self, kube, db, login="", password="", patient=False):
        # A hold has to outlast kubectl's own limit on one request.
        command = [word for word in kube.command if not (patient and word.startswith("--request-timeout"))]
        shell = ('read -r PGPASSWORD; export PGPASSWORD; exec psql -h 127.0.0.1 -U "$1" -d "$2" "$3" "$4" "$5" "$6" "$7"' if login
                 else 'exec psql -U "$1" -d "$2" "$3" "$4" "$5" "$6" "$7"')
        self.said = tempfile.TemporaryFile()
        self.psql = subprocess.Popen(
            [*command, "-n", NAMESPACE, "exec", "-i", "deploy/postgres", "--", "sh", "-c", shell, "sh",
             login or "postgres", db, "-XqAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=sqlstate"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.said, text=True, encoding="utf-8")
        if login:
            self.psql.stdin.write(password + "\n")

    def run(self, text):
        end, lines = secrets.token_hex(8), []
        try:
            self.psql.stdin.write(f"{text}\n;\n\\echo {end}\n")
            self.psql.stdin.flush()
            for line in self.psql.stdout:
                if line.strip() == end:
                    return "".join(lines).strip()
                lines.append(line)
        except BrokenPipeError:
            pass
        self.psql.wait(timeout=30)
        self.said.seek(0)
        said = self.said.read()
        code = re.search(rb"ERROR:\s+([0-9A-Z]{5})\b", said)
        raise Refused(code[1].decode() if code else next((why for words, why in AT_THE_DOOR.items() if words in said), ""))

    def close(self):
        try:
            self.psql.stdin.close()
        except BrokenPipeError:
            pass
        self.psql.stdout.close()
        try:
            self.psql.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.psql.kill()
            self.psql.wait()
        self.said.close()


@contextmanager
def talk(kube, db="postgres", login="", password="", patient=False):
    made = Talk(kube, db, login, password, patient)
    try:
        yield made
    finally:
        made.close()


def sql(kube, text, db="postgres", login="", password=""):
    with talk(kube, db, login, password) as t:
        return t.run(text)


def packed(value):
    """Text as letters and digits only, so nothing a person wrote can ever be read as a command."""
    return f"convert_from(decode('{value.encode().hex()}', 'hex'), 'UTF8')"


def name_ok(name):
    require(re.fullmatch("[a-z][a-z0-9_]{1,40}", name), "Not a name this uses.")
    return name


def oid(kube, db):
    """A database's own number. Another one with the same name has another number."""
    return sql(kube, f"SELECT oid FROM pg_database WHERE datname = '{name_ok(db)}'")


def fingerprint(t):
    """Every record, next number and right in one database, as short sums worked out by the server. No record comes out."""
    found = {}
    for table in json.loads(t.run("SELECT coalesce(json_agg(format('%I.%I', n.nspname, c.relname) ORDER BY 1), '[]') FROM pg_class c "
                                  "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind = 'r' AND n.nspname !~ '^pg_|^information_schema$'")):
        found[table] = t.run(f"SELECT count(*) || ' ' || coalesce(md5(string_agg(m, '' ORDER BY m)), '') FROM (SELECT md5(r::text) AS m FROM {table} r) AS s")
    for number in json.loads(t.run("SELECT coalesce(json_agg(format('%I.%I', schemaname, sequencename) ORDER BY 1), '[]') FROM pg_sequences")):
        found[number] = t.run(f"SELECT last_value || ' ' || is_called FROM {number}")
    found["rights"] = t.run("""SELECT md5(coalesce(string_agg(line, '|' ORDER BY line), '')) FROM (
        SELECT concat_ws(' ', n.nspname, c.relname, c.relkind, pg_get_userbyid(c.relowner), c.relacl::text) AS line FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'v', 'm', 'S', 'i') AND n.nspname !~ '^pg_|^information_schema$'
        UNION ALL SELECT concat_ws(' ', nspname, pg_get_userbyid(nspowner), nspacl::text) FROM pg_namespace
        WHERE nspname !~ '^pg_|^information_schema$') AS s""")
    return hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()


def to_the_disk(handle):
    """Past the drive's own memory too, so a power cut cannot lose it."""
    os.fsync(handle)
    if hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(handle, fcntl.F_FULLFSYNC)


def settle(folder):
    """A new, replaced or moved name is only safe once its folder is on the disk."""
    handle = os.open(folder, os.O_RDONLY)
    try:
        to_the_disk(handle)
    finally:
        os.close(handle)


def private_folder(path):
    path = Path(path)
    if not path.is_dir():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        settle(path.parent)
    info = path.lstat()
    require(not path.is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o077, "That folder is not private.")
    return path


def write_private(path, data):
    """A new file only this account can read, safely on the disk before this returns. Never replaces one."""
    path = Path(path)
    part = path.with_name(f".{path.name}.{secrets.token_hex(4)}.part")  # an interrupted file never gets the real name
    try:
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(data)
            out.flush()
            to_the_disk(out.fileno())
        require(part.read_bytes() == data, "The disk did not keep the file.")
        os.link(part, path)  # refuses when the name is taken
    finally:
        part.unlink(missing_ok=True)
    settle(path.parent)
    return path


def replace_private(path, data):
    """The same, for the few small notes that may change. The old note stays until the new one is whole."""
    path = Path(path)
    os.replace(write_private(path.with_name(f".{path.name}.{secrets.token_hex(4)}.new"), data), path)
    settle(path.parent)
    return path
