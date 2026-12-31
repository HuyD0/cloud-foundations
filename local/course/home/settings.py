"""Render one private ConfigMap. Never contact the cluster, sign-in service or DNS."""
import json
import re
import sys


def configuration(site: str, home: str) -> dict:
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if (not isinstance(home, str) or not isinstance(site, str) or len(site) > 253
            or not re.fullmatch(rf"(?:{label}\.)+[a-z]{{2,63}}", home)
            or not re.fullmatch(rf"{label}\.{re.escape(home)}", site)):
        raise ValueError("Expected the course one label below its exact parent hostname.")
    origin = "https://" + home
    return {"apiVersion": "v1", "kind": "ConfigMap", "immutable": True,
            "metadata": {"name": "course-home", "namespace": "local-course-beta"},
            "data": {"origin": origin, "home.conf": f"set $home {origin};\n"}}


if __name__ == "__main__":
    try:
        settings = json.load(sys.stdin)
        print(json.dumps(configuration(settings["hostname"], settings["home"])))
    except (KeyError, TypeError, ValueError):
        raise SystemExit("Supply the exact hostname and home as JSON on standard input.") from None
