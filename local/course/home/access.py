"""Prepare shared Beta access offline. No cloud, Kubernetes or database client."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import uuid


class AccessError(ValueError):
    """A safe, fixed diagnostic with no private input."""


def need(ok, message):
    if not ok:
        raise AccessError(message)


def unique(pairs):
    values = dict(pairs)
    need(len(values) == len(pairs), "Duplicate settings.")
    return values


def load(path):
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
         and info.st_size <= 2_000_000, "Use a private, bounded input file.")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def identifier(value):
    need(isinstance(value, str) and len(value) == 36, "Expected a directory object ID.")
    parsed = uuid.UUID(value)
    need(str(parsed) == value and parsed.int, "Use canonical nonzero IDs.")
    return value


def administrators(beta, policy):
    # Only the separately reviewed source policy can confer admin rights.
    need(isinstance(policy, dict) and set(policy) == {"hostname", "directory", "admins"},
         "Expected source hostname, directory and admins.")
    need(isinstance(beta, dict) and identifier(policy["directory"]) == beta["directory"]
         and isinstance(policy["hostname"], str) and policy["hostname"] == beta["hostname"]
         and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}", policy["hostname"]),
         "Wrong directory or site.")
    need(isinstance(beta["owners"], list) and len(beta["owners"]) == 1,
         "Expected the original single Beta owner.")
    admins = policy["admins"]
    need(isinstance(admins, list) and len(admins) == 2, "Keep both original administrators.")
    checked = {identifier(item) for item in admins}
    need(len(checked) == len(admins) and identifier(beta["owners"][0]) in checked,
         "Duplicate administrator or missing recovery owner.")
    return checked


def people(rows, admins):
    # Match the app's Access.path and identity.short_id. Never use the short path as the login.
    need(isinstance(rows, list) and 0 < len(rows) <= 10_000, "Missing or oversized People snapshot.")
    index = {}
    for row in rows:
        need(isinstance(row, list) and len(row) == 3, "Invalid People row.")
        path, key, state = row
        who = identifier(key)
        short = hashlib.sha1(who.encode(), usedforsecurity=False).hexdigest()[:16]
        need(path == "/people/" + short and who not in index, "Duplicate or mismatched person.")
        need(state in ("approved", "waiting", "removed"), "Unexpected permission state.")
        need(not (who in admins and state == "removed"), "Review a conflicting administrator decision.")
        index[who] = state
    return index


def manifest(admins, source, restored):
    before = people(source, admins)
    need(people(restored, admins) == before, "People or decisions changed during the copy.")
    # A waiting person can request access. Only the app's approval record opens a lesson.
    allowed = admins | {key for key, state in before.items() if state != "removed"}
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "immutable": True,
            "metadata": {"name": "course-home-access", "namespace": "local-course-beta"},
            "stringData": {"admins": ",".join(sorted(admins)), "allowed": "\n".join(sorted(allowed)) + "\n"}}


def write_private(path, payload):
    folder = path.parent.resolve(strict=True)
    info = folder.stat()
    need(info.st_uid == os.getuid() and not info.st_mode & 0o077
         and not any((part / ".git").exists() for part in (folder, *folder.parents)),
         "Use a private directory outside Git.")
    with os.fdopen(os.open(folder / path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
        json.dump(payload, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beta", type=Path, required=True, help="Existing owner-only Beta settings")
    parser.add_argument("--policy", type=Path, required=True, help="Reviewed source administrators")
    parser.add_argument("--source", type=Path, help="People from the verified copy before restore")
    parser.add_argument("--restored", type=Path, help="People from the separate restored database")
    parser.add_argument("--write", type=Path, help="New private manifest outside Git, never applied here")
    args = parser.parse_args()
    try:
        admins = administrators(load(args.beta), load(args.policy))
        if not (args.source or args.restored or args.write):
            print(f"Checked {len(admins)} admins and the original owner. Learner comparison still required.")
            return
        need(args.source and args.restored and not args.source.samefile(args.restored),
             "Provide two independent snapshots.")
        source = load(args.source)
        result = manifest(admins, source, load(args.restored))
        if args.write:
            write_private(args.write, result)
        print(f"Access matched for {len(source)} People rows and {len(admins)} admins. No deployment.")
    except AccessError as error:
        raise SystemExit(f"Access preparation stopped. {error}") from None
    except FileExistsError:
        raise SystemExit("Access preparation stopped. Use a new output file.") from None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        # Never print a rejected identifier, row, filename or raw parser error.
        raise SystemExit("Access preparation stopped. Check private files, IDs, source policy and both snapshots.") from None


if __name__ == "__main__":
    main()
