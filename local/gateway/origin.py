"""Boundary for a dedicated cloudflared process on an owner-only Unix socket."""

import re
import uuid

ROUTES = {
    "/healthz": "GET",
    "/attest/challenge": "POST",
    "/attest/register": "POST",
    "/session": "POST",
    "/status": "GET",
    "/models": "GET",
    "/usage": "POST",
    "/ai-gateway/anthropic/v1/messages": "POST",
    "/ai-gateway/tts/v1/speak": "POST",
}


def hostname(host):
    if not re.fullmatch(r"gateway(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?){2,}", host):
        raise ValueError("Dedicated gateway hostname required")
    return host


def config(root, host, tunnel):
    return {
        "tunnel": str(uuid.UUID(tunnel)),
        "credentials-file": str(root / "tunnel.json"),
        "no-autoupdate": True,
        "metrics": "127.0.0.1:0",
        "loglevel": "error",
        "ingress": [
            {
                "hostname": hostname(host),
                "path": "^(" + "|".join(ROUTES) + ")$",
                "service": "unix:" + str(root / "app.sock"),
                "originRequest": {"httpHostHeader": host},
            },
            {"service": "http_status:404"},
        ],
    }


def public(app, host):
    async def restricted(scope, receive, send):
        if scope["type"] == "lifespan":
            return await app(scope, receive, send)
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        path = scope["path"]
        hosts = [v for k, v in scope["headers"] if k.lower() == b"host"]
        if (
            hosts != [host.encode()]
            or ROUTES.get(path) != scope["method"]
            or scope.get("raw_path") != path.encode()
            or scope["query_string"]
        ):
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await app(scope, receive, send)

    return restricted
