# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["azure-identity==1.27.1", "azure-data-tables==12.7.0"]
# ///
"""Private local rehearsal. No Azure account, live cluster, personal files or downloaded images."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time

from azure.core.exceptions import ServiceRequestError, ServiceResponseError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local/course/tables"))
import beta_copy as beta
import records
import restore
import runtime

IMAGE = "mcr.microsoft.com/azure-storage/azurite@sha256:c26024d62bf4a5b88a40968afd217234c00e1fc9a4790dc6105d1ca7979f6eec"


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, check=True, text=True, timeout=45).stdout.strip()


@contextmanager
def emulator():
    assert not os.getenv("DOCKER_HOST") and docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}").startswith("unix:")
    job = docker("run", "--rm", "-d", "--pull=never", "-p", "127.0.0.1::10002", IMAGE, "azurite-table",
                 "--silent", "--inMemoryPersistence", "--tableHost", "0.0.0.0")
    try:
        address = docker("port", job, "10002/tcp")
        assert address.startswith("127.0.0.1:")
        os.environ["AZURITE_KEY"] = docker("exec", job, "node", "-p",
            "require('./dist/src/common/utils/constants').EMULATOR_ACCOUNT_KEY.toString('base64')")
        yield "http://" + address + "/devstoreaccount1"
    finally:
        os.environ.pop("AZURITE_KEY", None)
        docker("stop", "-t", "2", job)
        assert not docker("ps", "-aq", "--filter", "id=" + job)


def rehearsal(repo, revision):
    assert not os.getenv("GITHUB_ACTIONS") and __debug__
    with records.adapter(repo, revision) as module, emulator() as url:
        with module._client(url) as service:
            for i in range(40):
                try:
                    list(service.list_tables())
                    break
                except (ServiceRequestError, ServiceResponseError):
                    if i == 39:
                        raise
                    time.sleep(.25)
        def connect():
            return module.TableStore(url, prefix="drill")
        records.probe(module, connect)
        store = connect()
        trial = "trial-" + "1" * 32
        runtime.trial(store, "save", trial)
        store.service.close()
        store = connect()
        runtime.trial(store, "recover", trial)
        assert not any(records.read(store).values())
        data = records.sample("example")
        data["events"] += [dict(data["events"][0], id="entry" + str(i), at=float(i)) for i in range(105)]
        data["docs"][0]["body"] = '{"progress":"é"}'
        records.copy_empty(module, store, data)
        try:
            records.copy_empty(module, store, data)
        except SystemExit as exc:
            assert "Nonempty" in str(exc)
        else:
            raise AssertionError("A second import would overwrite data.")
        assert records.read(store) == records.ordered(data)
        assert beta.bounded(store.service, "drill", module) == records.ordered(data)
        # Independent table prefix, including an explicit removal and an implicit lesson.
        import hashlib
        import json
        import uuid
        people = [str(uuid.UUID(int=i)) for i in range(1, 7)]
        admins = set(people[:2])
        rows = records.sample(people[2])
        receipts = [uuid.UUID(int=i, version=4).hex for i in range(50)]
        rows["docs"][0]["saves"] = " ".join(receipts)
        rows["docs"][1]["owner"] = people[3]
        for who, fields in zip(people[2:], [{}, {"state": "approved", "ai": 4}, {"state": "waiting"},
                                          {"state": "removed"}], strict=True):
            short = hashlib.sha1(who.encode(), usedforsecurity=False).hexdigest()[:16]
            rows["docs"].append(dict(owner="local", path="/people/" + short,
                                     body=json.dumps({"key": who, **fields}), updated_at=2.0))
        target = module.TableStore(url, prefix="shadow")
        records.copy_empty(module, target, rows)
        target.service.close()
        target = module.TableStore(url, prefix="shadow")
        copied = beta.bounded(target.service, "shadow", module)
        permitted = beta.compare(rows, copied, admins)["stringData"]
        assert set(permitted["allowed"].splitlines()) == set(people[:-1])
        assert set(permitted["admins"].split(",")) == admins
        # Exercise the actual writer at the retention limit, including a packed body.
        doc = rows["docs"][0]
        one = target.for_owner(doc["owner"])
        saved = {"step": "check", "practice": "x" * 40000}
        assert one.update_if(doc["path"], {"step": "learn"}, saved) == saved
        item = target._tables["docs"].get_entity(module.key(doc["owner"]), module.key(doc["path"]))
        assert "body_z00" in item and item["saves"].split(" ")[:-1] == receipts[1:]
        assert item["saves"].split(" ")[-1] not in receipts
        doc.update(body=json.dumps(saved), saves=item["saves"], updated_at=item["updated_at"])
        copied = beta.bounded(target.service, "shadow", module)
        beta.compare(rows, copied, admins)
        assert records.read(target) == copied
        backup = runtime.snapshot(target)
        assert records.read(store) == records.ordered(data)
        target.service.close()
        print("Beta adapter matched two administrators, learner rules and five collections on reconnect.")
        snapshot = runtime.snapshot(store)
        store.service.close()
        types = {"text": "text", "number": "double precision", "whole": "integer"}
        with restore.isolated() as postgres:
            schema = "CREATE SCHEMA drill;\n"
            for name, columns in module.TABLES.items():
                fields = ", ".join(f'"{key}" {types[kind]} NOT NULL' for key, kind in columns.items())
                schema += f"CREATE TABLE drill.{name} ({fields});\n"
            postgres(*restore.PSQL, data=schema.encode())
            postgres(*restore.PSQL, data=b"INSERT INTO drill.docs VALUES ('example','lesson','{}',12.5);")
            dump = postgres(*restore.DUMP)
        original = restore.restored(dump)
        assert original["docs"] == [dict(owner="example", path="lesson", body="{}", updated_at=12.5)]
        assert restore.recover_snapshot(snapshot, dump) == records.ordered(data)
        recovered = restore.recover_snapshot(backup, dump)
        assert all(type(row["updated_at"]) is float for row in recovered["docs"])
        beta.compare(rows, recovered, admins)
        rebuilt = module.TableStore(url, prefix="rebuilt")
        try:
            records.copy_empty(module, rebuilt, recovered)
            beta.compare(rows, beta.bounded(rebuilt.service, "rebuilt", module), admins)
            assert rebuilt.for_owner(doc["owner"]).get(doc["path"]) == saved
        finally:
            rebuilt.service.close()
        print("Save receipts matched through update, backup, scratch recovery and a fresh import.")
        print("Both the PostgreSQL dump and the Tables backup restored in isolated scratch databases.")
        print("Five-collection copy, multiple batches, exact reread and overwrite refusal verified.")


if __name__ == "__main__":
    rehearsal(*sys.argv[1:])
