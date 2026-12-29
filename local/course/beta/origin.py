"""Create private, immutable beta TLS material and verify one exact tunnel origin."""

import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
BETA = "local-course-beta"
TUNNEL = "local-course-tunnel"
ORIGIN = f"https://login.{BETA}.svc.cluster.local:8443"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def run(*args, stdin=None):
    result = subprocess.run(args, input=stdin, text=True, capture_output=True, timeout=45)
    require(not result.returncode, f"{args[0]} {args[1]} failed. Inspect private configuration and existing resources.")
    return result.stdout.strip()


def check_context():
    require(not os.getenv("GITHUB_ACTIONS") and os.getenv("KUBECONFIG")
            and run("kubectl", "config", "current-context") == "k3d-foundations"
            and run("kubectl", "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}")
            == "https://127.0.0.1:6551", "Use the beta Make targets from the Mac.")


def hostname():
    host = json.loads((HERE / "private.json").read_text())["hostname"]
    require(len(host) <= 253 and re.fullmatch(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}", host),
            "Use one lowercase hostname without a wildcard or port.")
    return host


def configuration(host):
    return {"ingress": [
        {"hostname": host, "service": ORIGIN, "originRequest": {
            "originServerName": host, "httpHostHeader": host, "caPool": "/etc/cloudflared/ca.pem",
            "noTLSVerify": False, "connectTimeout": "10s"}},
        {"service": "http_status:404"}]}


def get(ns, kind, name):
    raw = run("kubectl", "-n", ns, "get", kind, name, "--ignore-not-found", "-o", "json")
    return json.loads(raw) if raw else {}


def create(ns, kind, name, data):
    manifest = {"apiVersion": "v1", "kind": kind, "immutable": True,
                "metadata": {"name": name, "namespace": ns}, "stringData" if kind == "Secret" else "data": data}
    run("kubectl", "create", "-f", "-", stdin=json.dumps(manifest))


def issue(host):
    for ns, kind, name in [(BETA, "secret", "beta-tls"), (BETA, "configmap", "beta-host"),
                           (TUNNEL, "configmap", "beta-origin")]:
        require(not run("kubectl", "-n", ns, "get", kind, name, "--ignore-not-found", "-o", "name"),
                "Existing TLS settings. Plan rotation before replacing them.")
    with tempfile.TemporaryDirectory() as tmp:
        def file(name):
            return str(Path(tmp) / name)

        def generate(name, cn, *extensions):
            args = ["openssl", "req", "-new", "-newkey", "rsa:3072", "-nodes", "-sha256",
                    "-keyout", file(name + ".key"), "-out", file(name), "-subj", "/CN=" + cn]
            run(*args, *extensions)

        generate("ca", "Course beta origin", "-x509", "-days", "366",
                 "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                 "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        generate("csr", "Course beta")
        Path(file("extensions")).write_text(f"subjectAltName=DNS:{host}\nbasicConstraints=critical,CA:FALSE\n"
                                            "extendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\n")
        run("openssl", "x509", "-req", "-in", file("csr"), "-CA", file("ca"), "-CAkey", file("ca.key"),
            "-CAcreateserial", "-days", "365", "-sha256", "-extfile", file("extensions"), "-out", file("leaf"))
        run("openssl", "verify", "-CAfile", file("ca"), "-verify_hostname", host, "-purpose", "sslserver", file("leaf"))
        rules = json.dumps(configuration(host))
        Path(file("config.yaml")).write_text(rules)
        run("cloudflared", "tunnel", "--config", file("config.yaml"), "ingress", "validate")
        create(BETA, "Secret", "beta-tls", {"tls.key": Path(file("csr.key")).read_text(),
               "tls.crt": Path(file("leaf")).read_text(), "host.conf": f"set $site {host};\n"})
        create(BETA, "ConfigMap", "beta-host", {"host": host})
        create(TUNNEL, "ConfigMap", "beta-origin", {"config.yaml": rules, "ca.pem": Path(file("ca")).read_text()})
        print("Verified the origin certificate and installed the private configuration.")


def settings(host):
    source = get(TUNNEL, "configmap", "beta-origin")
    public = get(BETA, "configmap", "beta-host")
    require(source.get("immutable") and public.get("immutable") and public["data"]["host"] == host,
            "Missing or changed beta hostname.")
    require(json.loads(source["data"]["config.yaml"]) == configuration(host), "Unexpected tunnel rules.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=source["data"]["ca.pem"])
    return context


if __name__ == "__main__":
    check_context()
    require(sys.argv[1:] in (["tls"], ["check"]), "Use the beta Make targets.")
    if sys.argv[1] == "tls":
        issue(hostname())
    settings(hostname())
