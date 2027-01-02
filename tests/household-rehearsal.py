# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0", "PyYAML==6.0.3"]
# ///
"""Practise Family Hub's move to the shared database, with made-up shoppers, in a cluster that is removed afterwards.

It runs the real move code, the real bridge and Family Hub's own pinned release. Its home folder is a temporary one, so
the installed Family Hub, its settings and its records are out of reach. A stand-in in memory plays Azure.

    make database-family-rehearse HUB_REPO=/path/to/family-hub HUB_REVISION=full-commit

With --real-backup and the owner's yes, the same steps run on a copy of the newest private backup that Family Hub already
made (or the one file named). The live list and Azure are never contacted: the settings here are made up, and the only
Azure this code can reach is the stand-in on this Mac. Only counts, pass or fail are printed. The copy lives in one private
temporary folder and in the throwaway server. Both go after success, failure, Control+C or a normal stop. Nothing can
clean up after a forced stop (kill -9) or a power cut: the next run then refuses and says so.
"""
import argparse
from contextlib import contextmanager
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
HOST, KEY, OTHER = "hub.made-up.invalid", "made-up-browser", "made-up-second-browser"
TENANT = "00000000-0000-4000-8000-00000000000"
RELEASE_KEEPS = (".py", "uv.lock", "pyproject.toml", "family_hub/shopping.js", "family_hub/shopping.css", "family_hub/helpers.webp")
# The release's own code, but its Azure is the stand-in. Added to the temporary copy only.
STAND_IN = '''

def client(path, role, *, other=False):
    from azure.core.credentials import AzureNamedKeyCredential
    where = private_json(path.parent / "stand-in.json")
    require(where["address"].startswith("http://127.0.0.1:"))
    return TableClient(where["address"], table_name="hub" + role, credential=AzureNamedKeyCredential("devstoreaccount1", where["key"]), retry_total=0)
'''
# Everything below runs inside the release, through its own code.
MADE_UP = '''
import hashlib, json, sqlite3, sys, time
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from family_hub import table_admin, table_store as ts
from family_hub.offers import Flyer
from family_hub.store import Item, Store, today
path, out, key, other = map(str, sys.argv[1:])
store = Store(Path(path))
store.add([Item(name=name, quantity=n) for n, name in enumerate(("Milk", "Crème brûlée", "Nan’s “best” jam", "Tofu 🦊 \\\\ ' %s"), 1)])
store.add([Item(name="Oats")], "favourites")
store.import_flyer(Flyer.model_validate({"store": "Made-up Market", "valid_from": today() - timedelta(days=1), "valid_to": today() + timedelta(days=5),
    "items": [{"name": f"Thing {n}", "brand": "Brand", "size": "1 kg", "sale": "3.99", "was": None if n % 2 else "4.99", "min_qty": 1 + n % 3} for n in range(900)]}))
with store.connection() as db:
    offer = store.offer_info(db.execute("SELECT rowid AS offer_id, * FROM offers WHERE name = 'Thing 2'").fetchone())
assert isinstance(store.choose_offer(offer["ref"]), dict)
data = {}
with closing(sqlite3.connect(path)) as db:
    for n in range(100, 700):
        db.execute("INSERT INTO items (id, list_name, product, name, quantity, completed) VALUES (?, 'shopping', ?, ?, 1, 1)", (n, f"old {n}", f"Old {n}"))
    db.execute("UPDATE items SET completed = 1 WHERE id = 2")
    db.execute("INSERT INTO shopping_checks VALUES (2, ?)", (int(time.time()),))
    db.execute("UPDATE sqlite_sequence SET seq = 712 WHERE name = 'items'")
    db.commit()
    data["shopping"] = ts.dump(db, "shopping")
later = int(time.time()) + 10**6
with closing(sqlite3.connect(":memory:")) as db:
    db.executescript(ts.schema("identity"))
    db.execute("INSERT INTO clients VALUES ('made-up-app', ?, '{}')", (int(time.time()),))
    db.execute("INSERT INTO grants VALUES ('access', 'refresh', 'made-up-app', 'ana@made-up.invalid', 'subject', ?, ?)", (later, later))
    for word, who in ((key, "ana@made-up.invalid"), (other, "ben@made-up.invalid")):
        db.execute("INSERT INTO browser_sessions VALUES (?, ?, ?)", (hashlib.sha256(word.encode()).hexdigest(), who, later))
    data["identity"] = ts.dump(db, "identity")
table_admin.backup(Path(out), data)
'''
SEED = '''
import sys
from pathlib import Path
from azure.core.exceptions import ResourceExistsError
from family_hub import table_admin, table_store as ts
from family_hub.identity import private_json
config = Path(sys.argv[1])
for role in ts.GROUPS:
    try:
        ts.live_client(config, role).create_table()
    except ResourceExistsError:
        pass
table_admin.initialize(config, private_json(Path(sys.argv[2])))
'''
WHOLE = '''
import sys
from pathlib import Path
from family_hub import table_admin
from family_hub.identity import private_json
table_admin.validate(private_json(Path(sys.argv[1])))
'''
SAVE_IN_AZURE = '''
import sys
from pathlib import Path
from family_hub.store import Item, Store
Store(Path(sys.argv[1])).add([Item(name=sys.argv[2])])
'''


def newest():
    """The newest whole backup by the time in its name. `make family-hub-backup` made it, and it compared it with Azure then."""
    place = Path.home() / "Library/Application Support/Family Hub/backups"
    if place.is_symlink() or not place.is_dir() or place.stat().st_mode & 0o077:
        sys.exit("There is no private backup folder.")
    found = sorted(path for path in place.iterdir() if re.fullmatch(r"tables-\d{8}-\d{6}\.json", path.name))
    if not found:
        sys.exit("There is no backup to practise on.")
    return found[-1]


def parsed():
    parser = argparse.ArgumentParser()
    parser.add_argument("repo")
    parser.add_argument("revision")
    parser.add_argument("--real-backup")
    parser.add_argument("--owner-approved", action="store_true")
    args = parser.parse_args()
    if os.getenv("GITHUB_ACTIONS") or os.getenv("CI") or os.getenv("DOCKER_HOST") or sys.platform != "darwin":
        sys.exit("Run this on the Mac only.")
    if not re.fullmatch("[0-9a-f]{40}", args.revision):
        sys.exit("Give the full commit.")
    if args.real_backup is not None:
        if not args.owner_approved:
            sys.exit("Ask the owner first, then add APPROVED=yes. Nothing was read.")
        args.real_backup = newest() if args.real_backup == "newest" else Path(args.real_backup)
        real = args.real_backup
        if real.is_symlink() or not real.is_file() or real.stat().st_mode & 0o077 or real.stat().st_uid != os.getuid():
            sys.exit("Give one private backup file.")
        if any((folder / ".git").exists() for folder in real.resolve().parents):
            sys.exit("That file is inside a repository. Nothing was read.")
        args.real_backup = real.resolve()
    elif args.owner_approved:
        sys.exit("The yes is only for a real backup. Made-up data needs none.")
    return args


class Mac:
    """Plays launchd for this one temporary home folder: the same start and stop, with ordinary processes."""

    def __init__(self, ops, tools):
        self.ops, self.tools, self.on = ops, tools, {}

    def registered(self, name):
        return name in self.on

    def start(self, plist):
        name = plist["Label"]
        self.stop(name)
        self.ops.AGENTS.mkdir(parents=True, exist_ok=True)
        self.ops.save(self.ops.AGENTS / (name + ".plist"), plistlib.dumps(plist))
        env = {"HOME": os.environ["HOME"], "LANG": "en_US.UTF-8", **plist.get("EnvironmentVariables", {})}
        env["PATH"] = f"{self.tools}:/usr/bin:/bin"
        self.on[name] = subprocess.Popen(plist["ProgramArguments"], cwd=plist["WorkingDirectory"], env=env, start_new_session=True,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self, name):
        made = self.on.get(name)
        if made:
            made.terminate()
            try:
                made.wait(20)
            except subprocess.TimeoutExpired:
                made.kill()
                made.wait()
            del self.on[name]

    def end(self):
        for name in list(self.on):
            self.stop(name)


def leftovers():
    """Folders and containers of any run of this program."""
    boxes = subprocess.run(["docker", "--context", "desktop-linux", "ps", "-aq", "--filter", "label=" + MARK], capture_output=True, text=True).stdout.split()
    return [*boxes, *Path("/private/tmp").glob(FOLDER + "*")]


class Practice:
    def __init__(self, args, base):
        self.args, self.base = args, base
        self.quiet = bool(args.real_backup)
        self.step = "getting ready"
        spec = importlib.util.spec_from_file_location("database_rehearsal", ROOT / "tests/database-rehearsal.py")
        self.tools = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tools)
        self.tools.MARK = MARK  # its own label, so a clean-up can never touch another practice run
        sys.path.insert(0, str(ROOT / "local/database"))
        import control
        import household
        import pg
        self.control, self.household, self.pg = control, household, pg
        self.ops = household.family()
        for path in (control.HOME, household.HOME, self.ops.ROOT, self.ops.AGENTS, self.ops.CLOSED):
            self.expect(base in path.parents, "A path is outside the temporary home.")
        self.root, self.home, self.backups = self.ops.ROOT, household.HOME, control.HOME / "backups"
        self.times = {}

    def expect(self, good, problem):
        if not good:
            raise AssertionError(problem)

    def say(self, *words):
        print(f"{time.monotonic() - BEGAN:5.0f}s ", *words, flush=True, file=OUT)

    @contextmanager
    def images(self):
        """PostgreSQL under a local name, and one that only sleeps. Nothing is downloaded."""
        t, made = self.tools, []
        try:
            box = t.docker("create", "--label", t.MARK, "--pull=never", t.POSTGRES).decode().strip()
            try:
                t.docker("commit", "--change", 'ENTRYPOINT ["sleep", "infinity"]', "--change", "CMD []", box, t.SLEEPER)
                made.append(t.SLEEPER)
            finally:
                t.docker("rm", "-fv", box)
            t.docker("tag", t.POSTGRES, t.PG_HERE)
            made.append(t.PG_HERE)
            yield
        finally:
            for name in made:
                t.docker("rmi", name)

    def release(self):
        """What `stage` installs: the pinned code and its locked packages. Only its Azure client differs."""
        made = self.root / "releases" / self.args.revision
        made.mkdir(mode=0o700, parents=True)
        packed = subprocess.run(["git", "-C", self.args.repo, "archive", self.args.revision, "family_hub", "pyproject.toml", "uv.lock"], check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(packed)) as held:
            for item in held:
                if item.isfile() and item.name.endswith(RELEASE_KEEPS):
                    (made / item.name).parent.mkdir(exist_ok=True)
                    (made / item.name).write_bytes(held.extractfile(item).read())
        with (made / "family_hub/table_store.py").open("a") as code:
            code.write(STAND_IN)
        subprocess.run(["uv", "sync", "-q", "--directory", made, "--python", "3.12", "--offline", "--locked", "--no-dev"], check=True, timeout=300)
        return made

    def inside(self, code, *args):
        done = subprocess.run([self.made / ".venv/bin/python", "-EsB", "-", *map(str, args)], cwd=self.made, input=code.encode(), capture_output=True, timeout=120)
        self.expect(done.returncode == 0, "The release could not do that." + ("" if self.quiet else done.stderr.decode()[-900:]))

    def prepare(self, address):
        """A working Family Hub on `Azure`, as it is before the move."""
        for path in (self.root, self.control.HOME, self.ops.AGENTS):
            path.mkdir(mode=0o700, parents=True)
        self.made = self.release()
        private = {"household.json": {"host": HOST, "members": ["ana@made-up.invalid", "ben@made-up.invalid"]},
                   "google.json": {"web": {"client_id": "made-up.apps.googleusercontent.com", "client_secret": "made-up", "redirect_uris": [f"https://{HOST}/oauth/google/callback"]}},
                   "tunnel.json": {"TunnelID": TENANT + "1"}, "tables.json": {"account": "madeup", "tenant": TENANT + "2", "shopping": TENANT + "3", "identity": TENANT + "4"},
                   "stand-in.json": {"address": address, "key": os.environ["AZURITE_KEY"]}, "postgres.json": {"port": 56432, "made-up": "the old copy's settings"},
                   "active-store.json": {"store": "tables.json"}}
        self.private = private
        for name, value in private.items():
            self.pg.write_private(self.root / name, json.dumps(value).encode())
        first = self.base / "first.json"
        if self.args.real_backup:
            self.step = "checking the backup"
            held = self.args.real_backup.read_bytes()
            self.pg.write_private(first, held)
            self.inside(WHOLE, first)
            self.expect(self.args.real_backup.read_bytes() == held, "The backup changed while it was read.")
            self.say("The backup is whole: Family Hub's own code read it and wrote it again without a difference")
            self.step = "starting Family Hub on the copy"
        else:
            self.inside(MADE_UP, self.base / "made-up.sqlite3", first, KEY, OTHER)
        self.inside(SEED, self.root / "tables.json", first)
        first.unlink()
        self.mac.start(self.ops.job(self.ops.WEB, [self.made / ".venv/bin/python", "-Es", "-m", "family_hub.remote"], {"FAMILY_HUB_DATABASE": str(self.root / "tables.json")}, self.made))
        for name in (self.ops.TUNNEL, self.ops.PRICES):  # nobody outside can knock here, so these only have to be on or off
            self.mac.start(self.ops.job(name, ["/bin/sh", "-c", "while :; do sleep 5; done", self.base]))
        self.ops.preflight(HOST)

    def shims(self, box):
        """`kubectl` and `k3d` as the bridge calls them. They only know the throwaway cluster."""
        folder = self.base / "tools"
        folder.mkdir()
        docker = subprocess.run(["which", "docker"], check=True, capture_output=True, text=True).stdout.strip()
        (folder / "k3d").write_text("#!/bin/sh\necho made-up\n")
        (folder / "kubectl").write_text(f"""#!/bin/sh
for word; do shift; case "$word" in --kubeconfig=*) ;; *) set -- "$@" "$word";; esac; done
DOCKER_CONFIG='{os.environ["DOCKER_CONFIG"]}' exec '{docker}' --context desktop-linux exec -i {box} kubectl "$@"
""")
        for path in folder.iterdir():
            path.chmod(0o700)
        return folder

    def argo(self, kube):
        """Plays Argo CD for the server's own folder. A commit here is a choice of door list."""
        def watch():
            done = None
            while not self.end.wait(0.5):
                try:
                    found = kube.get(self.control.APP, "shared-database", ns="argocd")
                    pin = found["spec"]["source"]["targetRevision"]
                    if pin != done:
                        items = self.server(pin)
                        for item in items:
                            kube.run("apply", "-f", "-", data=json.dumps(item).encode())
                        done = pin
                    # As the real one: a map that is no longer in the folder is out of step, unless it is marked as kept.
                    mine = {item["metadata"]["name"] for item in items}
                    extra = [one["metadata"] for one in json.loads(kube.run("get", "configmap", "-o", "json"))["items"]
                             if one["metadata"]["name"].startswith("door-list-") and one["metadata"]["name"] not in mine]
                    kept = all(one.get("annotations", {}).get("argocd.argoproj.io/compare-options") == "IgnoreExtraneous" for one in extra)
                    deploy = kube.get("deployment", "postgres")
                    ready = deploy["status"].get("readyReplicas") == 1 and deploy["status"].get("observedGeneration") == deploy["metadata"]["generation"]
                    status = {"sync": {"status": "Synced" if kept else "OutOfSync", "revision": done}, "health": {"status": "Healthy" if ready else "Progressing"}}
                    if found.get("status") != status:
                        kube.run("patch", self.control.APP, "shared-database", "--type=merge", "-p", json.dumps({"status": status}), ns="argocd")
                except (subprocess.SubprocessError, TypeError):
                    continue
        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        return thread

    def server(self, pin):
        items = self.tools.rendered("local/database/server")
        for item in items:
            if item["kind"] == "ConfigMap" and pin == OLD:
                item["data"]["pg_hba.conf"] = "".join(line for line in item["data"]["pg_hba.conf"].splitlines(True) if "family_hub" not in line)
                old = item["metadata"]["name"]
                item["metadata"]["name"] = "door-list-old"
        for item in items:
            if item["kind"] == "Deployment":
                if pin == OLD:
                    item = json.loads(json.dumps(item).replace(old, "door-list-old"))
                    items = [item if one["kind"] == "Deployment" else one for one in items]
                if pin == BROKEN:
                    item["spec"]["template"]["spec"]["containers"][0]["args"] = ["--no-such-setting"]
        return items

    # What a shopper does, through the website itself.

    def ask(self, path, body=None, key=KEY):
        command = ["curl", "-sS", "--max-time", "20", "--unix-socket", self.ops.SOCKET, "-H", "Host: " + HOST, "-H", "Cookie: __Host-fh-shop=" + key,
                   "-H", "Origin: https://" + HOST, "-w", "\n%{http_code}"]
        if body is not None:
            command += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        answer = subprocess.run([*command, "http://localhost" + path], check=True, capture_output=True, text=True).stdout
        text, code = answer.rsplit("\n", 1)
        return int(code), text

    def buy(self, name, key=KEY):
        code, text = self.ask("/shopping", {"action": "add", "item": {"name": name}}, key)
        self.expect(code == 200, f"Saving answered {code}.")
        return json.loads(text)["added_id"]

    def listed(self, key=KEY):
        code, text = self.ask("/shopping", key=key)
        return {item["name"]: item["id"] for item in json.loads(text)["pending"]} if code == 200 else code

    def azure(self):
        path = self.base / f"azure-{time.monotonic_ns()}.json"
        self.service.release = self.made
        self.expect(self.service.ask("save", path), "The stand-in did not answer.")
        data = json.loads(path.read_bytes())
        path.unlink()
        return data

    def stopped(self, action, kinds=(SystemExit,)):
        """It must stop here. Returns what it said."""
        return self.tools.refused(action, *kinds)

    def move(self, step=lambda name: None):
        return self.household.move(self.service, self.kube, self.home, self.backups, step)

    def open(self):
        self.household.reopen(self.service, self.kube, self.home, self.backups)

    def undo(self, agreed=None):
        return self.household.undo(self.service, self.kube, self.home, self.backups, agreed)

    def cleared(self):
        self.household.clear(self.kube, self.home)

    def timed(self, name, action):
        began = time.monotonic()
        found = action()
        self.times.setdefault(name, []).append(time.monotonic() - began)
        return found

    def up(self):
        return {name for name in self.service.names if self.mac.registered(name)}

    def code(self, agreed="look"):
        return self.stopped(lambda: self.undo(agreed)).rsplit("AGREED=", 1)[1]

    def lose_server(self):
        """The database itself is gone, as after a broken disk. The server and the other app stay."""
        self.control.shut_out(self.kube, "family_hub")
        self.pg.sql(self.kube, "DROP DATABASE family_hub WITH (FORCE)")

    def run(self):
        t = self.tools
        with self.images(), t.azure() as address, t.cluster(t.SLEEPER) as kube:
            self.kube = kube
            self.say("A throwaway cluster is running")
            self.step = "starting"
            self.mac = Mac(self.ops, self.shims(kube.command[kube.command.index("-i") + 1]))
            for name in ("start", "stop", "registered"):
                setattr(self.ops, name, getattr(self.mac, name))
            self.end = threading.Event()
            watching = None
            try:
                self.prepare(address)
                self.service = self.household.Service(self.ops)
                self.setup(kube)
                watching = self.argo(kube)
                (self.real if self.args.real_backup else self.practise)()
            finally:
                self.end.set()
                if watching:
                    watching.join(15)
                self.mac.end()

    def setup(self, kube):
        crd = {"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition", "metadata": {"name": self.control.APP},
               "spec": {"group": "argoproj.io", "scope": "Namespaced", "names": {"kind": "Application", "plural": "applications", "singular": "application"},
                        "versions": [{"name": "v1alpha1", "served": True, "storage": True,
                                      "schema": {"openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}}]}}
        kube.create(crd, {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "argocd"}},
                    {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": "practice"},
                     "spec": {"capacity": {"storage": "5Gi"}, "accessModes": ["ReadWriteOnce"], "storageClassName": "course-local-retain",
                              "persistentVolumeReclaimPolicy": "Retain", "hostPath": {"path": "/disk"}}})
        kube.run("wait", "--for=condition=Established", "crd/" + self.control.APP, "--timeout=30s")

        def server():
            for item in self.server(OLD):
                kube.run("apply", "-f", "-", data=json.dumps(item).encode())
        self.control.install(kube, server, (ROOT / "local/course/storage-class.yaml").read_bytes())
        for turn in range(20):
            try:
                kube.create({"apiVersion": "argoproj.io/v1alpha1", "kind": "Application", "metadata": {"name": "shared-database"},
                             "spec": {"source": {"repoURL": REPO, "path": "local/database/server", "targetRevision": OLD}}}, ns="argocd")
                return
            except subprocess.CalledProcessError:
                time.sleep(1)
        raise AssertionError("The list of apps did not open.")

    def upgrade(self):
        return self.control.upgrade(self.kube, REPO, NEW, self.backups, 120)

    def real(self):
        """Move, back, clear, move, open and back, on the copy. Counts only."""
        self.step = "updating the server"
        self.upgrade()
        was = self.azure()
        self.step = "moving"
        counts = self.move()
        self.say("Moved and compared. Counts:", counts)
        self.step = "going back before opening"
        self.expect(self.undo() == "before" and self.azure() == was, "The way back changed something.")
        self.cleared()
        self.step = "opening"
        self.move()
        self.open()
        self.expect(self.azure() == was, "The move wrote to Azure.")
        self.step = "going back after opening"
        outcome = self.undo()
        self.expect(outcome == "all" and self.azure() == was, "The way back changed something.")
        self.step = "the last checks"
        used = int(self.kube.run("exec", "deploy/postgres", "--", "cat", "/sys/fs/cgroup/memory.peak").decode())
        self.say(f"Opened, taken back and compared. The server used {used // 2**20} MB of 384 at most")

    def neighbour(self):
        """Web Alpha's database, filled and busy, so both apps share the server all the way through."""
        password = self.control.add(self.kube, "drill_alpha")["drill_alpha_app"]
        self.control.let_in(self.kube, "drill_alpha")
        self.pg.sql(self.kube, "CREATE TABLE notes (n int PRIMARY KEY, body text); GRANT ALL ON SCHEMA public TO drill_alpha_app; GRANT ALL ON notes TO drill_alpha_app; "
                               "INSERT INTO notes SELECT n, repeat(md5(n::text), 300) FROM generate_series(1, 4000) n", "drill_alpha")
        self.control.in_use(self.backups, "drill_alpha")
        self.beats, self.missed = [], []

        def beat():
            n = 10_000
            while not self.end.wait(0.2):
                n += 1
                try:
                    self.pg.sql(self.kube, f"INSERT INTO notes VALUES ({n}, 'made-up')", "drill_alpha", "drill_alpha_app", password)
                    self.beats.append(time.monotonic())
                except (self.pg.Refused, OSError, subprocess.SubprocessError):
                    self.missed.append(time.monotonic())
        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
        def longest():
            beats = [*self.beats, time.monotonic()]  # a save that still hangs counts too
            return max(b - a for a, b in zip(beats, beats[1:]))
        return longest

    def practise(self):
        kube, pg, control = self.kube, self.pg, self.control
        longest = self.neighbour()
        was = self.azure()
        self.expect(self.listed()["Milk"] and self.listed("nobody") == 401, "The starting list does not work.")
        self.say("Family Hub runs on the stand-in for Azure, and the other app saves in the shared server all the time")

        # 1. The installed server learns about Family Hub.
        self.stopped(self.move)
        self.expect(self.up() == set(self.service.names) and not (self.home / "now/journal.json").exists(), "A refused move changed something.")
        self.stopped(lambda: control.upgrade(kube, REPO, BROKEN, self.backups, 25))
        self.expect(len(control.doors(kube)) == 3, "The old server did not come back.")
        broken, self.beats[:] = longest(), self.beats[-1:]
        def pod():
            return json.loads(kube.run("get", "pod", "-l", "app=postgres", "-o", "json"))["items"][0]["metadata"]["uid"]
        first = pod()
        away = self.upgrade()
        control.check_apart(kube, {})
        self.expect(pod() != first, "PostgreSQL did not restart, so this measured nothing.")
        time.sleep(2)
        self.say(f"The door list is updated. PostgreSQL stood still for {longest():.1f} s, and was ready for apps again after {away:.1f} s. "
                 f"A version that does not start was taken back by itself after {broken:.0f} s")
        self.beats[:] = self.beats[-1:]

        # 2. Cut off in the middle, and back.
        def cut(name):
            if name == "offers":
                kube.run("delete", "pod", "-l", "app=postgres", "--force", "--grace-period=0")
                time.sleep(2)
        self.stopped(lambda: self.move(cut), (pg.Refused, subprocess.SubprocessError))
        control.wait_ready(kube)
        self.expect(not self.up() and not self.mac.registered(self.ops.SHARED_BRIDGE), "The list is open half way.")
        self.stopped(self.open)
        self.stopped(self.move)
        self.expect(self.undo() == "before" and self.up() == set(self.service.names) and self.azure() == was, "The way back is wrong.")
        self.expect(control.named(kube, "family_hub") == 0, "Something was left of the move that was cut off.")
        self.say("A server that stopped in the middle left nothing behind, and undo opened the list on Azure again")

        # 3. A whole move, and back before anyone was let in.
        done = self.timed("closed", self.move)
        self.expect(self.up() == {self.ops.WEB} and not (self.ops.AGENTS / (self.ops.TUNNEL + ".plist")).exists(), "The tunnel is on, or would start with the Mac.")
        self.expect(self.azure() == was and json.loads((self.root / "postgres-course.json").read_bytes()) == self.private["postgres.json"], "Azure or the old settings changed.")
        self.expect(self.listed() and self.listed("nobody") == 401, "The website does not answer on the new database.")
        self.say("Moved and compared:", done)
        passwords = json.loads((self.root / "postgres.json").read_bytes())
        for half, other in (("shopping", "grants"), ("identity", "items")):
            who = passwords[half]
            no = pg_refused(pg, lambda: pg.sql(kube, f"SELECT * FROM {other}", "family_hub", who["user"], who["password"]))
            self.expect(no == "42501", "One login can read the other half.")
            self.expect(pg_refused(pg, lambda: pg.sql(kube, "SELECT 1", "drill_alpha", who["user"], who["password"])) == "door list", "A login reached the other app.")
        control.check_apart(kube, {passwords[half]["user"]: passwords[half]["password"] for half in ("shopping", "identity")})
        self.expect(self.timed("undo before open", self.undo) == "before" and self.azure() == was, "Undo before open wrote to Azure.")
        self.expect(json.loads((self.root / "postgres.json").read_bytes()) == self.private["postgres.json"], "The old settings are not back.")
        self.stopped(self.move)
        self.cleared()
        self.stopped(self.cleared)
        self.say("Undone before opening. Azure was never written, and the leftover was cleared")

        # 4. Opened and used. Then the way back with everything.
        self.timed("closed", self.move)
        self.expect(self.azure() == was, "The move wrote to Azure.")
        self.timed("open", self.open)
        self.open()
        self.expect(self.up() == set(self.service.names), "Not everything runs again.")
        number = self.buy("Bread")
        self.expect(number > was["shopping"]["sequence"], "An item number was used twice.")
        self.expect(self.ask("/sign-out", {}, OTHER)[0] == 303 and self.listed(OTHER) == 401, "Signing out does not work.")
        code, _ = self.ask("/shopping", {"action": "check", "id": self.listed()["Tofu 🦊 \\ ' %s"]})
        self.expect(code == 200 and self.azure() == was, "A purchase failed, or went to Azure.")
        together, at_most = self.crowd()
        made, failed = control.backup(kube, self.backups)
        self.expect(len(made) == 2 and not failed, "The nightly copy does not hold both apps.")
        self.say(f"Opened and used. {together} saves at once all worked, with at most {at_most} connections of Family Hub's 10. The nightly copy holds both apps")
        put = {"cut": True}
        real_ask = self.service.ask

        def cut_ask(what, *args, **kwargs):
            if what == "put" and put:
                half_only = self.base / "half.json"
                target, before = (json.loads(Path(path).read_bytes()) for path in args[:2])
                pg.write_private(half_only, json.dumps({"identity": target["identity"], "shopping": before["shopping"]}).encode())
                real_ask("put", half_only, args[1])
                raise pg.Stop("cut off")
            return real_ask(what, *args, **kwargs)
        self.service.ask = cut_ask
        self.stopped(self.undo)
        put.clear()
        self.service.ask = real_ask
        self.expect(not self.up() and self.azure()["shopping"] == was["shopping"] and self.azure()["identity"] != was["identity"], "The cut was not in the middle.")
        self.stopped(self.open)
        self.expect(self.timed("undo after open", self.undo) == "all", "Undo left something out.")
        after = self.listed()
        self.expect("Bread" in after and "Tofu 🦊 \\ ' %s" not in after and f"Crowd {together - 1}" in after, "A change was lost on the way back.")
        self.expect(self.listed(OTHER) == 401 and self.listed() != 401, "Undo signed a browser in or out.")
        self.expect(self.buy("Rice") > max(after.values()), "An item number was used twice after the way back.")
        self.say("Cut off half way into Azure, then repeated. Everything went back, and the browser that signed out stayed out")
        self.cleared()

        # 5. The database is lost: first its nightly copy, then the older copy in Azure.
        was = self.azure()
        self.move()
        self.open()
        control.backup(kube, self.backups)
        self.buy("Saved after the last copy")
        self.stopped(lambda: self.household.restore(self.service, kube, self.home, self.backups))
        self.lose_server()
        self.expect(control.backup(kube, self.backups)[1] == ["family_hub"], "Nobody would hear that the database is gone.")
        self.stopped(self.undo)
        restored = self.timed("restore", lambda: self.household.restore(self.service, kube, self.home, self.backups))
        self.expect(self.up() == {self.ops.WEB} and restored["grants"] == restored["browser_sessions"] == 0, "Someone is still signed in after a restore.")
        self.open()
        self.expect(self.listed() == 401 and self.up() == set(self.service.names), "An old browser still works after a restore.")
        self.expect(self.azure() == was, "Restore wrote to Azure.")
        self.say("A lost database came back from its nightly copy, with everyone signed out:", restored)
        self.lose_server()
        code = self.code()
        self.expect(not self.up() and self.azure() == was and self.code() == code, "A question changed something.")
        self.expect(self.undo(code) == "lost", "The older copy was not used.")
        now = self.azure()
        self.expect(now["shopping"]["items"] == was["shopping"]["items"] and not now["identity"]["browser_sessions"] and now["shopping"]["sequence"] > 10**15, "The older copy is wrong.")
        self.say("With the database lost for good, a person could still choose Azure's older copy")
        for login in ("family_shop", "family_identity"):
            pg.sql(kube, f"DROP ROLE {login}")

        # 6. Too big for Azure, and someone who saved there meanwhile.
        was = self.azure()
        self.move()
        self.open()
        pg.sql(kube, "INSERT INTO offers SELECT made.* FROM (SELECT to_jsonb(o) AS one FROM offers o LIMIT 1) o, generate_series(1, 4000) n, "
                     "jsonb_populate_record(NULL::offers, one || jsonb_build_object('rowid', 1000000 + n, 'name', "
                     "(SELECT string_agg(md5(n::text || k::text), '') FROM generate_series(1, 60) k))) made", "family_hub")
        self.inside(SAVE_IN_AZURE, self.root / "tables.json", "Saved in the wrong place")
        said = self.stopped(self.undo)
        self.expect("too big" in said and "Azure after the move" in said and self.up() == set(self.service.names), "The questions are not the right ones.")
        self.expect(self.undo(self.code()) == "signed out", "Everyone should sign in again.")
        now = self.azure()
        self.expect(not now["shopping"]["offers"] and now["shopping"]["items"] == was["shopping"]["items"] and not now["identity"]["grants"], "The list did not come back whole.")
        kept = [json.loads(path.read_bytes()) for path in max(self.home.glob("undone-*")).glob("azure-was-*.json")]
        self.expect(any("Saved in the wrong place" in json.dumps(one) for one in kept), "What was saved in Azure is not kept.")
        self.cleared()
        self.say("Too big for Azure: the flyer prices stayed behind, the whole list went back")

        used = int(kube.run("exec", "deploy/postgres", "--", "cat", "/sys/fs/cgroup/memory.peak").decode())
        logs = kube.run("logs", "deploy/postgres")
        self.expect(not any(word.encode() in logs for word in ("made-up", "INSERT", "PASSWORD", "Milk", "Crème")), "The server's log holds people's words.")
        self.say(f"The most memory the server used with both apps: {used // 2**20} MB of 384. Its log holds no record or password")
        self.say("Seconds:", {name: [round(one) for one in all_] for name, all_ in self.times.items()})

    def crowd(self, total=40):
        from concurrent.futures import ThreadPoolExecutor
        most, end = [0], threading.Event()

        def count():
            while not end.wait(0.2):
                most[0] = max(most[0], int(self.pg.sql(self.kube, "SELECT count(*) FROM pg_stat_activity WHERE datname = 'family_hub'")))
        watch = threading.Thread(target=count)
        watch.start()
        try:
            with ThreadPoolExecutor(8) as pool:
                numbers = list(pool.map(lambda n: self.buy(f"Crowd {n}"), range(total)))
        finally:
            end.set()
            watch.join()
        self.expect(len(set(numbers)) == total and 0 < most[0] <= 10, "Saves together went wrong.")
        return total, most[0]


def pg_refused(pg, action):
    try:
        action()
    except pg.Refused as no:
        return no.why
    raise AssertionError("This should have been refused.")


REPO, OLD, NEW, BROKEN = "https://example.invalid/source.git", "a" * 40, "b" * 40, "c" * 40
MARK, FOLDER = "family-hub-rehearsal", "fh-practice-"
BEGAN, OUT = time.monotonic(), sys.stdout


def hush():
    """From here on only `say` can print. Nothing a library, a tool or a crash says can reach the screen."""
    global OUT
    OUT = os.fdopen(os.dup(1), "w")
    nowhere = os.open(os.devnull, os.O_WRONLY)
    for stream in (1, 2):
        os.dup2(nowhere, stream)


def interrupted(*_):
    for name in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, signal.SIG_IGN)  # the clean-up is under way
    raise KeyboardInterrupt


def main():
    args = parsed()
    os.umask(0o077)
    if leftovers():
        sys.exit(f"An earlier run was stopped by force. Look at /private/tmp/{FOLDER}* and the containers labelled {MARK} first. They may hold a copy.")
    if args.real_backup:
        hush()
    for name in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, interrupted)
    real_home, work, good = Path.home(), None, False
    for name, value in (("DOCKER_CONFIG", ".docker"), ("UV_CACHE_DIR", ".cache/uv"), ("UV_PYTHON_INSTALL_DIR", ".local/share/uv/python")):
        os.environ.setdefault(name, str(real_home / value))
    # A short path, because a socket's name may not be long. The home folder changes before any of the real code is loaded.
    with tempfile.TemporaryDirectory(prefix=FOLDER, dir="/private/tmp", ignore_cleanup_errors=True) as folder:
        os.environ.update(HOME=folder, TMPDIR=folder)
        tempfile.tempdir = folder
        try:
            work = Practice(args, Path(folder))
            work.run()
            good = True
        except BaseException as problem:
            if not args.real_backup:
                if work:
                    print("The cluster last said:", work.tools.Loud.last.decode(errors="replace")[-600:])
                raise
            # Its words could hold a record, so only the step and the kind are told.
            print(f"Failed while {work.step if work else 'getting ready'} ({type(problem).__name__}).", file=OUT, flush=True)
    clean = not leftovers()
    print("The copy, the temporary folder and the throwaway server are gone." if clean else "Something temporary is still here. Look before running this again.", file=OUT, flush=True)
    print("Passed." if good and clean else "Failed.", file=OUT, flush=True)
    sys.exit(0 if good and clean else 1)


if __name__ == "__main__":
    main()
