"""A loopback-only implementation of the gateway's Entra identity contract."""

import base64
import hmac
import json
import os
import secrets
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def private(path, directory=False):
    s = path.lstat()
    if (
        path.is_symlink()
        or s.st_uid != os.getuid()
        or s.st_mode & 0o077
        or not (path.is_dir() if directory else path.is_file())
    ):
        raise ValueError("Owner-only path required")
    return path


def save(path, content, *, replace=False):
    private(path.parent, True)
    temp = path.with_name("." + secrets.token_hex(12))
    with os.fdopen(
        os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    try:
        if replace:
            temp.replace(path)
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def issue(folder):
    """Generate one new pair. Never modify another pair, including on renewal."""
    private(folder.parent, True)
    folder.mkdir(mode=0o700)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "gateway")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=180))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    save(
        folder / "private.pem",
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    save(folder / "public.pem", certificate.public_bytes(serialization.Encoding.PEM))


def pair(folder, margin=0):
    private(folder, True)
    cert = x509.load_pem_x509_certificate(private(folder / "public.pem").read_bytes())
    key = serialization.load_pem_private_key(
        private(folder / "private.pem").read_bytes(), None
    )
    now = datetime.now(UTC)
    if (
        key.public_key().public_numbers() != cert.public_key().public_numbers()
        or now < cert.not_valid_before_utc
        or now + timedelta(days=margin) >= cert.not_valid_after_utc
    ):
        raise ValueError("Certificate mismatch or renewal due")
    return cert, key


def scope(resource, allowed):
    if resource not in allowed:
        raise ValueError("Unapproved resource")
    # Preserve a final slash on the resource, including Azure Storage.
    return resource + "/.default"


def exchange(tenant, client, resource, allowed, folder, post=None):
    url = f"https://login.microsoftonline.com/{uuid.UUID(tenant)}/oauth2/v2.0/token"
    client = str(uuid.UUID(client))
    requested = scope(resource, allowed)
    cert, key = pair(folder)
    now = int(datetime.now(UTC).timestamp())
    thumb = (
        base64.urlsafe_b64encode(cert.fingerprint(hashes.SHA256()))
        .rstrip(b"=")
        .decode()
    )
    assertion = jwt.encode(
        dict(
            aud=url,
            iss=client,
            sub=client,
            jti=str(uuid.uuid4()),
            iat=now,
            nbf=now - 5,
            exp=now + 240,
        ),
        key,
        algorithm="PS256",
        headers={"x5t#S256": thumb},
    )
    data = dict(
        grant_type="client_credentials",
        client_id=client,
        scope=requested,
        client_assertion_type="urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        client_assertion=assertion,
    )
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as http:
        reply = (post or http.post)(url, data=data)
        if reply.status_code != 200:
            raise RuntimeError("Entra refused the request")
        token = reply.json()["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError("Missing access token")
        return token


@contextmanager
def endpoint(client, allowed, fetch):
    secret = secrets.token_urlsafe(48)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path)
            values = self.headers.get_all("X-IDENTITY-HEADER") or []
            auth = len(values) == 1 and hmac.compare_digest(
                values[0].encode(), secret.encode()
            )
            try:
                params = parse_qs(path.query, strict_parsing=True, max_num_fields=3)
                (resource,) = params["resource"]
                valid = (
                    auth
                    and path.path == "/identity"
                    and not path.netloc
                    and params["client_id"] == [client]
                    and resource in allowed
                    and params["api-version"] == ["2019-08-01"]
                )
            except (ValueError, KeyError):
                valid = False
            if not valid:
                self.send_error(403)
                return
            try:
                body = json.dumps({"access_token": fetch(resource)}).encode()
            except Exception:
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield {
                "IDENTITY_ENDPOINT": f"http://127.0.0.1:{server.server_port}/identity",
                "IDENTITY_HEADER": secret,
                "AZURE_CLIENT_ID": client,
            }
        finally:
            server.shutdown()
            thread.join()
