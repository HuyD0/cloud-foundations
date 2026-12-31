"""Run offline routing assertions through the portable shared-skills CI checker."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import ci
import routes


def review():
    started = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, help="new private replay file outside the checkout")
    args = parser.parse_args()
    before = ci.inspect(ROOT, None, portable=True)
    cases = list(routes.probes(ROOT))
    if not cases:
        raise SystemExit("No routing checks collected")
    evidence = {"fingerprint": before["fingerprint"], "cases": cases}
    # Use the same offline comparison as shared-skills ci --selection FILE --strict.
    # Here the identities refer exclusively to route assertions, never app builds.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "routes.json"
        path.write_text(json.dumps(evidence), encoding="utf-8")
        result = ci.inspect(ROOT, path, portable=True)
        if result["status"] != "replay-matched":
            result["initialized"] = False
            ci.render(result)
            raise SystemExit("Review routing before merging. Keep all mandatory checks.")
        if args.evidence:
            if args.evidence.resolve().is_relative_to(ROOT):
                raise SystemExit("Keep evidence outside the checkout")
            with args.evidence.open("x", encoding="utf-8") as out:
                out.write(path.read_text(encoding="utf-8"))
    print(f"{len(cases)} routing cases matched in {time.monotonic()-started:.3f}s. "
          "Job results are verified separately.")


if __name__ == "__main__":
    review()
