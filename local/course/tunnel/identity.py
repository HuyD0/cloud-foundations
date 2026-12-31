"""Install one local tunnel credential. Never read an account certificate or replace an identity."""

import base64
import json
import os
from pathlib import Path
import stat
import subprocess
import uuid

NS = "local-course-tunnel"


def require(ok):
    if not ok:
        raise SystemExit("Check the local cluster and a private tunnel JSON file outside Git.")


def read_credential(file):
    path = Path(file)
    require(path.is_absolute() and not path.is_symlink() and path.is_file())
    info = path.stat()
    require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600)
    require(info.st_size < 4096 and not path.parent.stat().st_mode & 0o077)
    require(not any((p / ".git").exists() for p in path.resolve().parents))
    try:
        raw = json.loads(path.read_bytes())
        require(str(uuid.UUID(raw["TunnelID"])) == raw["TunnelID"])
        require(len(base64.b64decode(raw["TunnelSecret"], validate=True)) >= 32)
        require(len(raw["AccountTag"]) == 32 and int(raw["AccountTag"], 16) >= 0)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise SystemExit("Invalid local tunnel file.") from None
    return {key: raw[key] for key in ("AccountTag", "TunnelID", "TunnelSecret")}


def kubectl(*args):
    return subprocess.check_output(["kubectl", *args], text=True, timeout=30).strip()


def main():
    require(not os.getenv("GITHUB_ACTIONS") and os.getenv("KUBECONFIG"))
    require(kubectl("config", "current-context") == "k3d-foundations")
    require(kubectl("config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}")
            == "https://127.0.0.1:6551")
    identity = read_credential(os.environ.get("TUNNEL_FILE", ""))
    secret = {"apiVersion": "v1", "kind": "Secret", "immutable": True,
              "metadata": {"name": "connector-identity", "namespace": NS},
              "stringData": {"id": identity["TunnelID"], "credentials.json": json.dumps(identity)}}
    result = subprocess.run(["kubectl", "create", "-f", "-"], text=True, input=json.dumps(secret),
                            capture_output=True, timeout=30)
    if result.returncode:
        raise SystemExit("Could not create the connector secret. Check for an existing credential.")
    print("Installed the tunnel credential in the isolated connector namespace.")


if __name__ == "__main__":
    main()
