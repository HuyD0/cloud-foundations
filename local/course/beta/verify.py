"""Check TLS and the authorization request over loopback without navigating to a live address."""

import datetime as dt
import http.client
import json
from pathlib import Path
import re
import runpy
import selectors
import socket
import ssl
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
origin = runpy.run_path(str(HERE / "origin.py"))
require, run = origin["require"], origin["run"]


def request(port, context, site, host, path):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
        with context.wrap_socket(conn, server_hostname=site) as secure:
            require(secure.version() in ("TLSv1.2", "TLSv1.3"), "Unexpected TLS version.")
            remaining = ssl.cert_time_to_seconds(secure.getpeercert()["notAfter"]) - time.time()
            require(remaining > dt.timedelta(days=14).total_seconds(), "Rotate the beta origin certificate.")
            headers = [f"GET {path} HTTP/1.1", f"Host: {host}", "Connection: close",
                       "X-Forwarded-Email: untrusted@example.invalid", "X-Forwarded-User: fake",
                       "X-Forwarded-Host: untrusted.example.invalid", "X-Forwarded-Proto: http",
                       "X-MS-CLIENT-PRINCIPAL-ID: fake"]
            secure.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
            reply = http.client.HTTPResponse(secure)
            reply.begin()
            return reply.status, reply.headers, reply.read(32768)


def probe(port, context, host):
    private = json.loads((HERE / "private.json").read_text())
    client = json.loads(run("terraform", "-chdir=" + str(HERE / "login"), "output", "-json", "registration"))["client"]
    require(request(port, context, host, "other.example.invalid", "/")[0] == 421, "Unexpected Host accepted.")
    for path in ["/", "/api/health", "/api/docs/data/users/check/progress"]:
        status, headers, _ = request(port, context, host, host, path)
        url = urlsplit(headers.get("Location", ""))
        query = parse_qs(url.query)
        require(status == 302 and url.scheme == "https" and url.hostname == private["directory"] + ".ciamlogin.com"
                and query.get("client_id") == [client] and query.get("state") and query.get("nonce")
                and query.get("redirect_uri") == [f"https://{host}/oauth2/callback"]
                and query.get("code_challenge_method") == ["S256"], "Check beta login, PKCE and the callback.")
        cookies = [v.lower() for v in headers.get_all("Set-Cookie", [])]
        require(any(c.startswith("__host-course-beta") and all(prop in c for prop in
                    ("; secure", "; httponly", "; samesite=lax", "path=/")) and "domain=" not in c for c in cookies),
                "Check secure cookie settings.")
    require(request(port, context, host, host, "/oauth2/auth")[0] == 401, "Unexpected anonymous access.")
    status, _, body = request(port, context, host, host, "/oauth2/callback?error=access_denied")
    require(status == 403 and b"Try your Google account" in body and b"Request ID" not in body,
            "Check the denied sign-in response.")
    print("Verified pinned TLS, host rejection, identity header handling, secure cookies, Entra redirect and denial.")


def main():
    origin["check_context"]()
    host = origin["hostname"]()
    context = origin["settings"](host)
    if sys.argv[1:] == ["--routes"]:
        for target, expected in [(host, origin["ORIGIN"]), ("unmatched.example.invalid", "http_status:404")]:
            out = run("kubectl", "-n", origin["TUNNEL"], "exec", "deployment/connector", "--",
                      "cloudflared", "tunnel", "--config", "/etc/cloudflared/config.yaml", "ingress", "rule",
                      "https://" + target + "/api/health")
            require("service: " + expected in out, "Unexpected connector route.")
        print("Verified the HTTPS origin and catch-all 404 in the running connector. DNS is separate.")
        return
    with subprocess.Popen(["kubectl", "-n", origin["BETA"], "port-forward", "--address", "127.0.0.1",
                           "service/login", ":8443"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as fwd:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(fwd.stdout, selectors.EVENT_READ)
                require(selector.select(20), "Timed out waiting for the local proxy.")
                line = re.match(r"Forwarding from 127\.0\.0\.1:(\d+) -> 8443", fwd.stdout.readline())
                require(line, "The protected beta service did not open.")
                probe(int(line.group(1)), context, host)
        finally:
            fwd.terminate()


if __name__ == "__main__":
    main()
