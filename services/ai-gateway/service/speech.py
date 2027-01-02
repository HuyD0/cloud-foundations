"""Google voice for a finished Daily Drill reply. Off unless explicitly provisioned.

The app never chooses the voice, billing project or limit. The shared ledger
charges before synthesis. Nothing refunds a possibly billable call.
See docs/SPEECH.md for setup, billing assumptions and provider references.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime

import httpx

from . import providers
from .ledger import CapReached
from .storage import Conflict, Found, Store, StoreError, Write
from .tokens import Tokens

MAX_BYTES = 3000
MAX_ALLOWANCE = 900_000
PARTITION = "drill_speech"
VOICE = "en-US-Chirp3-HD-Charon"
SYNTHESIZE = "https://texttospeech.googleapis.com/v1/text:synthesize"


class Unavailable(Exception):
    """No upstream error text or learner content crosses this boundary."""


@dataclass(frozen=True)
class Config:
    app: str
    limit: int
    audience: str
    provider: str
    account: str
    project: str

    @classmethod
    def read(cls, env: Mapping[str, str]) -> Config | None:
        def get(field: str) -> str:
            return env.get("DRILL_SPEECH_" + field, "")

        limit = get("LIMIT")
        if not limit or limit == "0":
            return None
        if not (
            re.fullmatch(r"[1-9][0-9]{0,5}", limit)
            and int(limit) <= MAX_ALLOWANCE
            and re.fullmatch(r"[a-z][a-z0-9-]{0,29}", get("APP"))
            and re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", get("PROJECT"))
            and re.fullmatch(r"[0-9]{10,24}", get("ACCOUNT"))
            and re.fullmatch(
                r"//iam\.googleapis\.com/projects/[0-9]+/locations/global/"
                r"workloadIdentityPools/[a-z0-9-]+/providers/[a-z0-9-]+",
                get("PROVIDER"),
            )
            and re.fullmatch(r"api://[a-zA-Z0-9._/-]{1,200}", get("AUDIENCE"))
        ):
            raise ValueError("Invalid speech configuration")
        return cls(
            get("APP"),
            int(limit),
            get("AUDIENCE"),
            get("PROVIDER"),
            get("ACCOUNT"),
            get("PROJECT"),
        )


def _charge(found: Found | None, key: str, day: date, size: int, limit: int) -> Write:
    # Today's UTC date plus the preceding 32 span even a 31-day billing
    # month that straddles UTC midnight. A clock going backwards fails closed.
    daily: dict[str, int] = {}
    if found is not None:
        try:
            values = json.loads(found.row["days"])
            if not isinstance(values, dict) or not values:
                raise ValueError
            for stamp, used in values.items():
                age = (day - date.fromisoformat(stamp)).days
                if age < 0 or type(used) is not int or used < 1:
                    raise ValueError
                if age < 33:
                    daily[stamp] = used
        except (KeyError, ValueError, TypeError, RecursionError):
            raise StoreError from None
    today = day.isoformat()
    daily[today] = daily.get(today, 0) + size
    # Only "speech" may lead to the paid offer: the shared free share is really used up.
    if sum(daily.values()) > limit:
        raise CapReached("speech" if key == "all" else "speech_install")
    if daily[today] > (100_000 if key == "all" else 20_000):
        raise CapReached("speech_day" if key == "all" else "speech_install")
    return Write(key, {"days": json.dumps(daily)}, found.version if found else None)


async def reserve(
    store: Store,
    now: Callable[[], datetime],
    install: str,
    size: int,
    limit: int,
    authenticate: Callable[[], Awaitable[str]] | None = None,
) -> str | None:
    """Both rows change together, even when several replicas see the last bytes."""
    if not 0 < size <= MAX_BYTES or not 0 < limit <= MAX_ALLOWANCE:
        raise StoreError
    keys = ("all", "device_" + install)
    for attempt in range(10):
        total, phone = await asyncio.gather(
            *(store.get(PARTITION, key) for key in keys)
        )
        day = now().astimezone(UTC).date()
        writes = [
            _charge(total, keys[0], day, size, limit),
            _charge(phone, keys[1], day, size, min(300_000, limit)),
        ]
        # Avoid even a token exchange if already over the cap. An identity
        # outage uses no allowance. The atomic write checks for any race
        # during sign-in before we permit synthesis.
        token = await authenticate() if authenticate else None
        try:
            await store.commit(PARTITION, writes)
            return token
        except Conflict:
            await asyncio.sleep(0.005 * (attempt + 1))
    raise StoreError


def _field(reply: httpx.Response, name: str) -> str:
    if reply.status_code != 200:
        raise Unavailable
    try:
        value = reply.json()[name]
        if not isinstance(value, str) or not value:
            raise Unavailable
        return value
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Unavailable from None


class Speech:
    def __init__(
        self,
        config: Config,
        client: httpx.AsyncClient,
        tokens: Tokens,
        store: Store,
        now: Callable[[], datetime],
    ) -> None:
        self.config, self.client, self.tokens = config, client, tokens
        self.store, self.now = store, now
        self._lock = asyncio.Lock()
        self._until = 0.0
        self._access = ""

    async def _token(self) -> str:
        # A short-lived Google token for this one service account. No key files.
        async with self._lock:
            started = time.monotonic()
            if started < self._until:
                return self._access
            token, _ = await self.tokens.azure(self.config.audience)
            account = providers.GoogleConfig(
                self.config.project, self.config.audience,
                self.config.provider.removeprefix("//iam.googleapis.com/"),
                self.config.account,
            )
            access = await providers.exchange_google(self.client, account, token)
            self._access = access.access_token
            self._until = started + max(0, (access.expires_in or 0) - 60)
            return self._access

    async def shared_limit_reached(self, text: str) -> bool:
        """An offer may straddle a date change. Do not pay if free speech fits again."""
        total = await self.store.get(PARTITION, "all")
        if total is None:
            return False
        try:
            _charge(total, "all", self.now().astimezone(UTC).date(), len(text.encode()), self.config.limit)
        except CapReached as exc:
            return exc.which == "speech"
        return False

    async def render(self, install: str, text: str) -> bytes:
        token = await reserve(
            self.store,
            self.now,
            install,
            len(text.encode()),
            self.config.limit,
            self._token,
        )
        if not token:
            raise Unavailable
        # One plain text request. No SSML, model choice, user ID, history or retry.
        reply = await self.client.post(
            SYNTHESIZE,
            follow_redirects=False,
            headers={
                "Authorization": "Bearer " + token,
                "X-Goog-User-Project": self.config.project,
            },
            json={
                "input": {"text": text},
                "voice": {"languageCode": "en-US", "name": VOICE},
                "audioConfig": {"audioEncoding": "MP3"},
            },
        )
        if reply.status_code == 401:
            self._until = 0
        try:
            audio = base64.b64decode(_field(reply, "audioContent"), validate=True)
        except ValueError:
            raise Unavailable from None
        if not audio or len(audio) > 2_000_000:
            raise Unavailable
        return audio
