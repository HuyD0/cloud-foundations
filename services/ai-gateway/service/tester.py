"""The owner's way in from a computer, to test what the apps' models answer.

A phone proves itself with App Attest (signin.py). A computer cannot, so here
Microsoft Entra ID says who is asking: the owner signs in with the Azure CLI,
which gets a token addressed to an app registration made only for this
(ai-gateway-foundation/tester.tf). There is no key or password.

The token is accepted when Microsoft signed it for our tenant and for that
registration, it has not run out, the Azure CLI asked for it on behalf of a
signed-in person (the scope), and that person was given the role. Whoever
passes may use one app's models and any explicitly enabled provider checks.
They share a separate tester daily limit.

With GATEWAY_TESTER unset none of this is reachable.

Sources, on learn.microsoft.com/entra/identity-platform: access-tokens (the
signing keys, and looking for new ones), claims-validation, and
access-token-claims-reference.

Nothing here logs a token or puts one in an error.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt

from .settings import Tester
from .signin import Caller, NotSignedIn

LOGIN = "https://login.microsoftonline.com"
# Microsoft suggests looking for new keys once a day.
KEYS_SECONDS = 24 * 60 * 60
# Anyone can send a token that names a key we do not have. That may make us
# look again, but not more often than this.
LOOK_AGAIN_SECONDS = 60
FETCH_SECONDS = 10
# Clocks differ a little.
LEEWAY_SECONDS = 60
MAX_TOKEN = 10_000
# Three parts. A phone's token has two.
_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


class KeysUnavailable(Exception):
    """Microsoft's public keys could not be fetched, so nobody can be checked."""


def token_in(authorization: str) -> str | None:
    """The token, when it has the shape of Microsoft's. Otherwise it is a phone's."""
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or len(token) > MAX_TOKEN or not _JWT.fullmatch(token):
        return None
    return token


class TesterSignIn:
    def __init__(
        self,
        client: httpx.AsyncClient,
        tester: Tester,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._tester = tester
        self._clock = clock
        self._issuer = f"{LOGIN}/{tester.tenant_id}/v2.0"
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched = self._looked = float("-inf")
        self._lock = asyncio.Lock()

    async def caller(self, token: str) -> Caller:
        tester = self._tester
        try:
            key = await self._key(jwt.get_unverified_header(token).get("kid"))
            claims = jwt.decode(
                token,
                key,
                # Fixed here. The token does not get to choose.
                algorithms=["RS256"],
                audience=tester.audience,
                issuer=self._issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "nbf", "iss", "aud"], "strict_aud": True},
            )
        except jwt.ExpiredSignatureError:
            raise NotSignedIn("tester_token_over") from None
        except jwt.PyJWTError:
            raise NotSignedIn("tester_token") from None

        oid = claims.get("oid")
        if (
            claims.get("ver") != "2.0"
            or claims.get("tid") != tester.tenant_id
            or not isinstance(oid, str)
            or not oid
        ):
            raise NotSignedIn("tester_token")
        # "scp" is only in a token for a signed-in person. A program that
        # signed in as itself has none, whatever roles it was given.
        if claims.get("idtyp") == "app" or tester.scope not in _words(claims.get("scp")):
            raise NotSignedIn("tester_scope")
        if claims.get("azp") != tester.client_id:
            raise NotSignedIn("tester_client")
        roles = claims.get("roles")
        if not isinstance(roles, list) or tester.role not in roles:
            raise NotSignedIn("tester_role")
        # The person's ID, scrambled the way an install is, for the counters.
        return Caller(tester.app, hashlib.sha256(f"tester:{oid}".encode()).hexdigest())

    def _stale(self) -> bool:
        return self._clock() - self._fetched >= KEYS_SECONDS

    async def _key(self, kid: Any) -> jwt.PyJWK:
        # A key we have is used at once, so a stranger's made-up key cannot
        # make a good token wait while we look for it.
        if isinstance(kid, str) and kid in self._keys and not self._stale():
            return self._keys[kid]
        # One look at a time; the others wait and share what it found.
        async with self._lock:
            now = self._clock()
            if (self._stale() or kid not in self._keys) and now - self._looked >= LOOK_AGAIN_SECONDS:
                self._looked = now
                found = await self._fetch()
                if found:
                    self._keys, self._fetched = found, now
            # Keys we already have stay good while Microsoft cannot be reached.
            if not self._keys:
                raise KeysUnavailable
            if not isinstance(kid, str) or kid not in self._keys:
                raise jwt.InvalidTokenError
            return self._keys[kid]

    async def _fetch(self) -> dict[str, jwt.PyJWK]:
        """Our tenant's signing keys by their ID, or none when that failed."""
        url = f"{LOGIN}/{self._tester.tenant_id}/discovery/v2.0/keys"
        try:
            # For all of it: httpx's own limit is for each step.
            async with asyncio.timeout(FETCH_SECONDS):
                reply = await self._client.get(url)
            listed = reply.json()["keys"] if reply.status_code == 200 else []
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
            return {}
        keys = {}
        for entry in listed if isinstance(listed, list) else []:
            if not isinstance(entry, dict) or entry.get("kty") != "RSA":
                continue
            # A key can be for another issuer, such as personal accounts.
            issuer = str(entry.get("issuer", self._issuer))
            if issuer.replace("{tenantid}", self._tester.tenant_id) != self._issuer:
                continue
            try:
                keys[str(entry["kid"])] = jwt.PyJWK(entry, algorithm="RS256")
            except (jwt.PyJWTError, KeyError, ValueError):
                continue
        return keys


def _words(value: Any) -> list[str]:
    return value.split(" ") if isinstance(value, str) else []
