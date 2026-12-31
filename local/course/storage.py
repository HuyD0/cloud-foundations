"""Protect one local volume during adoption. Never provision or delete a disk here."""

import json
import os
import subprocess
import sys

NS = "local-course"
CLAIM = "course-data"
MARKER = "course-storage"
NEW_CLASS = "course-local-retain"


def kube(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", NS, *args], input=stdin, check=True,
                          text=True, stdout=subprocess.PIPE, timeout=40).stdout.strip()


def get(kind, name):
    return json.loads(kube("get", kind, name, "--ignore-not-found", "-o", "json") or "null")


def require(ok):
    if not ok:
        raise SystemExit("Unexpected course storage. Stop and inspect the original claim, volume and backup.")


def validate(claim, volume, marker, *, starting):
    require(claim and not claim["metadata"].get("deletionTimestamp"))
    meta, spec = claim["metadata"], claim["spec"]
    require(meta["namespace"] == NS and meta["name"] == CLAIM and meta["uid"])
    storage = spec["storageClassName"]
    require(storage in ("local-path", NEW_CLASS))
    if claim["status"]["phase"] == "Pending":
        # WaitForFirstConsumer needs a pod before a new disk can bind.
        require(starting and storage == NEW_CLASS and not marker and not volume and not spec.get("volumeName"))
        return None
    require(claim["status"]["phase"] == "Bound" and volume and volume["status"]["phase"] == "Bound")
    pv, binding = volume["metadata"], volume["spec"]
    require(pv["name"] == spec["volumeName"] and not pv.get("deletionTimestamp"))
    ref = binding["claimRef"]
    require(binding["storageClassName"] == storage and ref["uid"] == meta["uid"]
            and ref["name"] == CLAIM and ref["namespace"] == NS)
    ids = {"claim": meta["uid"], "volume": pv["uid"]}
    if marker:
        require(marker.get("immutable") and marker.get("data") == ids and not marker["metadata"].get("deletionTimestamp"))
    return ids


def protect(mode):
    claim = get("pvc", CLAIM)
    require(claim)
    name = claim["spec"].get("volumeName")
    volume = get("pv", name) if name else None
    marker = get("configmap", MARKER)
    ids = validate(claim, volume, marker, starting=mode == "start")
    if not ids:
        sc = get("storageclass", NEW_CLASS)
        require(sc and sc["reclaimPolicy"] == "Retain" and sc["provisioner"] == "rancher.io/local-path"
                and sc["volumeBindingMode"] == "WaitForFirstConsumer" and not get("deployment", "postgres"))
        return
    policy = volume["spec"]["persistentVolumeReclaimPolicy"]
    if policy != "Retain":
        require(mode == "start" and policy == "Delete" and claim["spec"]["storageClassName"] == "local-path")
        # Reject a concurrent change or rebind between the lookup and patch.
        patch = [
            {"op": "test", "path": "/metadata/uid", "value": ids["volume"]},
            {"op": "test", "path": "/metadata/resourceVersion", "value": volume["metadata"]["resourceVersion"]},
            {"op": "test", "path": "/spec/claimRef/uid", "value": ids["claim"]},
            {"op": "replace", "path": "/spec/persistentVolumeReclaimPolicy", "value": "Retain"},
        ]
        kube("patch", "pv", name, "--type=json", "-p", json.dumps(patch))
        volume = get("pv", name)
        require(validate(get("pvc", CLAIM), volume, marker, starting=False) == ids)
        require(volume["spec"]["persistentVolumeReclaimPolicy"] == "Retain")
    if not marker:
        require(mode != "check")
        kube("create", "-f", "-", stdin=json.dumps({
            "apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": MARKER, "namespace": NS},
            "immutable": True, "data": ids,
        }))


if __name__ == "__main__":
    require(not os.getenv("GITHUB_ACTIONS") and os.getenv("KUBECONFIG")
            and kube("config", "current-context") == "k3d-foundations"
            and kube("config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}")
            == "https://127.0.0.1:6551")
    require(len(sys.argv) == 3 and sys.argv[1] in ("start", "bound", "check"))
    require(sys.argv[2] in ("local-course", "local-course-beta"))
    NS = sys.argv[2]
    protect(sys.argv[1])
