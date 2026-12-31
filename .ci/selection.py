"""Audit normalized selector replays offline. Never dispatch, skip or certify a CI job."""
import argparse
import json
import sys
from collections import Counter


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def names(values, *, paths=False, empty=False):
    if not isinstance(values, list) or (not values and not empty):
        raise ValueError("Expected a list")
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("Expected a name")
        if not paths:
            app, _, check = item.partition(":")
            if not app.strip() or not check.strip():
                raise ValueError("Use app:case identities")
    if len(set(values)) != len(values):
        raise ValueError("Duplicate entry")
    return set(values)


def audit(case):
    """Compare independent expectations with observed collection, ignoring display labels."""
    fields = {"event", "scope", "paths", "seen", "always", "full", "expected", "selected"}
    if not isinstance(case, dict) or set(case) not in (fields, fields | {"completed"}):
        raise ValueError("Check replay fields")
    if not all(isinstance(case[k], str) and case[k].strip() for k in ("event", "scope")):
        raise ValueError("Missing event or scope")
    paths = names(case["paths"], paths=True, empty=True)
    seen = names(case["seen"], paths=True, empty=True)
    full = names(case["full"])
    always = names(case["always"], empty=True)
    expected = full if case["expected"] == "full" else names(case["expected"])
    if not always <= expected <= full:
        raise ValueError("Inconsistent expectations")
    selected = names(case["selected"], empty=True)
    can_focus = (case["event"] in ("local", "pr", "approved-alpha")
                 and case["scope"] == "verified" and bool(paths) and paths == seen)
    required = expected if can_focus else full
    counts = Counter()
    if seen != paths:
        counts["path_mismatch"] += 1
    if required - selected:
        counts["missing"] += len(required - selected)
    if selected - required:
        counts["extra"] += len(selected - required)
    if selected == full and required != full:
        counts["avoidable_full"] += 1
    if "completed" in case:
        completed = names(case["completed"], empty=True)
        if selected - completed:
            counts["unfinished"] += len(selected - completed)
        if completed - selected:
            counts["unplanned"] += len(completed - selected)
    return counts


def load_cases(source):
    rows = json.load(source, object_pairs_hook=unique)
    stamp = None
    if isinstance(rows, dict) and set(rows) == {"fingerprint", "cases"}:
        stamp = rows["fingerprint"]
        if not isinstance(stamp, str) or len(stamp) != 64 or set(stamp) - set("0123456789abcdef"):
            raise ValueError("Invalid fingerprint")
        rows = rows["cases"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("Missing cases")
    return rows, stamp


def read_replays(source):
    rows, _ = load_cases(source)
    return [audit(row) for row in rows]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", help="Private JSON array. Without a file, use shared-skills compare stdin and stdout.")
    args = parser.parse_args(argv)
    try:
        if args.file:
            with open(args.file, encoding="utf-8") as source:
                reports = read_replays(source)
        else:
            reports = read_replays(sys.stdin)
    except (ValueError, OSError, RecursionError):
        print("Invalid selection evidence. Check the replay format. Keep required coverage.", file=sys.stderr)
        return 2
    if not args.file:
        print(json.dumps(["flag" if row else "clear" for row in reports]))
        return 0
    flagged = {n: row for n, row in enumerate(reports, 1) if row}
    print(json.dumps({"cases": len(reports), "flagged": flagged}, sort_keys=True))
    return int(bool(flagged))


if __name__ == "__main__":
    sys.exit(main())
