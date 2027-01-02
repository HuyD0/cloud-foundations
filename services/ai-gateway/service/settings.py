"""The gateway's own settings, read from environment variables.

Nothing about the owner is written in the code: the apps' Apple identities and
the storage account arrive as settings. A setting that is missing or wrong is
reported by name only, never by value (providers.ConfigError).

GATEWAY_APPS is JSON, one entry per app:

    {"play": {"app_id": "TEAMID1234.com.example.play", "models": ["play-planner"]}}

    app_id            Apple team ID, a dot, and the bundle ID
    models            the logical model names this app may ask for
    day_usd           optional: this app's daily limit in dollars
    trace_experiment  optional: its MLflow experiment ID

GATEWAY_ALPHA_APPS optionally maps a registered name to one other signed
identity on the same team. It grants no additional daily budget or models.

GATEWAY_TESTER is JSON too, and optional: it lets the owner call one app's
models from a computer (tester.py). Terraform writes it. app is one of
GATEWAY_APPS, and day_usd is a daily limit apart from that app's own:

    {"tenant_id": "...", "audience": "...", "client_id": "...",
     "scope": "Gateway.Test", "role": "Gateway.Tester", "app": "play", "day_usd": 1}

GATEWAY_CHOICES is a JSON list, and optional: the models a person may pick in an
app's settings. The app names one with each call and it answers, whatever
GATEWAY_MODELS says. A call that names none keeps the gateway's own choice.

With GATEWAY_APPS unset the gateway is switched off and its paths answer 404.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from .prices import NAMES, PRICES
from .providers import ConfigError, FoundryConfig, GoogleConfig, OpenAIConfig, split_model

# Each logical name maps to ANTHROPIC_MODEL unless GATEWAY_MODELS (JSON,
# {"logical name": "model"}) says otherwise. Either can name any model with a
# price, from any lab (prices.py). The first setting is named for Anthropic
# because Claude was the only choice when it was made.
LOGICAL = re.compile(r"[a-z][a-z0-9-]{0,39}")
_APP_NAME = re.compile(r"[a-z][a-z0-9-]{0,29}")
_APP_ID = re.compile(r"[A-Z0-9]{10}\.[A-Za-z0-9.-]{1,155}")
_ACCOUNT = re.compile(r"[a-z0-9]{3,24}")
_TABLE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,62}")
_EXPERIMENT = re.compile(r"[0-9]{1,32}")
_GUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_PERMISSION = re.compile(r"[A-Za-z][A-Za-z.]{0,59}")

# What a tester is called in the counters, the log and the traces.
TESTER = "tester"
_TEST_LABS = {"test-gemini": "google", "test-openai": "openai"}

MICROS = 1_000_000


@dataclass(frozen=True)
class App:
    name: str
    app_id: str
    models: frozenset[str]
    day_cap: int  # micro-dollars
    experiment: str | None
    is_alpha: bool = False


@dataclass(frozen=True)
class Tester:
    """What a token must say, and what its holder may then use."""

    tenant_id: str
    audience: str
    client_id: str
    scope: str
    role: str
    app: App
    # Separate from phone models, credit routing and startup token requests.
    test_models: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Settings:
    apps: dict[str, App]
    models: dict[str, str]
    storage_account: str
    table: str
    install_day_cap: int
    install_month_cap: int
    provider_month_cap: int
    new_installs_per_day: int
    max_output_tokens: int
    max_body_bytes: int
    tester: Tester | None = None
    alpha_ids: dict[str, str] = field(default_factory=dict)
    # What answers when nobody chose, and what may be chosen, in the order shown.
    default_model: str = ""
    choices: tuple[str, ...] = ()

    @property
    def labs(self) -> set[str]:
        """The labs that the chosen models come from."""
        return {split_model(model)[0] for model in self.models.values()}

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings | None:
        """None when the gateway is switched off."""
        if not env.get("GATEWAY_APPS"):
            return None
        required = ["ANTHROPIC_MODEL", "SPEND_STORAGE_ACCOUNT", "SPEND_TABLE"]
        missing = [name for name in required if not env.get(name)]
        if missing:
            raise ConfigError(missing)
        invalid: list[str] = []

        def micros(name: str, default: str) -> int:
            value = _usd(env.get(name) or default)
            if value is None:
                invalid.append(name)
                return 0
            return value

        def whole(name: str, default: int, highest: int) -> int:
            text = env.get(name) or str(default)
            if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= highest:
                invalid.append(name)
                return default
            return int(text)

        app_day = micros("APP_DAY_USD", "5")
        apps = _apps(env["GATEWAY_APPS"], app_day, env.get("DATABRICKS_TRACE_EXPERIMENT_ID"))
        if not apps:
            invalid.append("GATEWAY_APPS")
        alpha_ids = _alpha_ids(env.get("GATEWAY_ALPHA_APPS", "{}"), apps)
        if alpha_ids is None:
            invalid.append("GATEWAY_ALPHA_APPS")
        logical = {name for app in apps.values() for name in app.models}
        models = dict.fromkeys(logical, env["ANTHROPIC_MODEL"])
        overrides = _json_object(env.get("GATEWAY_MODELS") or "{}")
        if overrides is None or not all(
            name in models and isinstance(model, str) for name, model in overrides.items()
        ):
            invalid.append("GATEWAY_MODELS")
        else:
            models.update(overrides)
        # A model with no price cannot be charged for, so it cannot be used.
        if env["ANTHROPIC_MODEL"] not in PRICES:
            invalid.append("ANTHROPIC_MODEL")
        elif any(model not in PRICES for model in models.values()):
            invalid.append("GATEWAY_MODELS")
        choices = _choices(env.get("GATEWAY_CHOICES") or "[]")
        if choices is None:
            invalid.append("GATEWAY_CHOICES")
        tester = _tester(env["GATEWAY_TESTER"], apps) if env.get("GATEWAY_TESTER") else None
        if env.get("GATEWAY_TESTER") and tester is None:
            invalid.append("GATEWAY_TESTER")
        if "GATEWAY_TESTER_MODELS" in env:
            extra = _test_models(env["GATEWAY_TESTER_MODELS"], logical)
            if not tester or not tester.app.experiment or not extra:
                invalid.append("GATEWAY_TESTER_MODELS")
            else:
                tester = replace(tester, test_models=extra)
        # Better found now than by the first person who asks.
        labs = {split_model(model)[0] for model in models.values() if isinstance(model, str)}
        if tester:
            labs.update(split_model(model)[0] for model in tester.test_models.values())
        labs.update(split_model(model)[0] for model in choices or ())
        if "openai" in labs:
            OpenAIConfig.from_env(env)
        if "foundry" in labs:
            FoundryConfig.from_env(env)
        if "google" in labs:
            GoogleConfig.from_env(env)
        if not _ACCOUNT.fullmatch(env["SPEND_STORAGE_ACCOUNT"]):
            invalid.append("SPEND_STORAGE_ACCOUNT")
        if not _TABLE.fullmatch(env["SPEND_TABLE"]):
            invalid.append("SPEND_TABLE")
        settings = cls(
            apps=apps,
            models=models,
            storage_account=env["SPEND_STORAGE_ACCOUNT"],
            table=env["SPEND_TABLE"],
            install_day_cap=micros("INSTALL_DAY_USD", "1"),
            install_month_cap=micros("INSTALL_MONTH_USD", "10"),
            # Below the US$100 limit set at the lab, so ours acts first.
            provider_month_cap=micros("PROVIDER_MONTH_USD", "90"),
            new_installs_per_day=whole("NEW_INSTALLS_PER_DAY", 20, 10_000),
            max_output_tokens=whole("MAX_OUTPUT_TOKENS", 16_000, 128_000),
            max_body_bytes=whole("MAX_BODY_BYTES", 8_000_000, 32_000_000),
            tester=tester,
            alpha_ids=alpha_ids or {},
            default_model=env["ANTHROPIC_MODEL"],
            choices=choices or (),
        )
        if invalid:
            raise ConfigError([], sorted(set(invalid)))
        return settings


def _usd(text: Any) -> int | None:
    try:
        value = Decimal(str(text))
    except InvalidOperation:
        return None
    # The first test is false for NaN and infinity too.
    if not value.is_finite() or not 0 < value <= 2000:
        return None
    return int(value * MICROS)


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _apps(text: str, default_day_cap: int, default_experiment: str | None) -> dict[str, App]:
    """The registry, or an empty one when anything in it is wrong."""
    apps: dict[str, App] = {}
    for name, entry in (_json_object(text) or {}).items():
        if not _APP_NAME.fullmatch(name) or not isinstance(entry, dict):
            return {}
        if set(entry) - {"app_id", "models", "day_usd", "trace_experiment"}:
            return {}
        app_id, models = entry.get("app_id"), entry.get("models")
        if not isinstance(app_id, str) or not _APP_ID.fullmatch(app_id):
            return {}
        if not isinstance(models, list) or not models:
            return {}
        if not all(isinstance(m, str) and LOGICAL.fullmatch(m) for m in models):
            return {}
        day_cap = _usd(entry["day_usd"]) if "day_usd" in entry else default_day_cap
        experiment = entry.get("trace_experiment", default_experiment) or None
        if day_cap is None:
            return {}
        if experiment is not None and not _EXPERIMENT.fullmatch(str(experiment)):
            return {}
        apps[name] = App(
            name, app_id, frozenset(models), day_cap, str(experiment) if experiment else None
        )
    if len({app.app_id for app in apps.values()}) != len(apps):
        return {}
    return apps


def _choices(text: str) -> tuple[str, ...] | None:
    """None when anything in it is wrong: every model needs a price and a name to show."""
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, list) or len(value) > 12:
        return None
    if not all(isinstance(model, str) and model in PRICES and model in NAMES for model in value):
        return None
    return tuple(value) if len(set(value)) == len(value) else None


def _unique_object(text: str) -> dict | None:
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError
        return dict(pairs)

    try:
        value = json.loads(text, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _alpha_ids(text: str, apps: dict[str, App]) -> dict[str, str] | None:
    ids = _unique_object(text)
    if ids is None:
        return None
    taken = {app.app_id for app in apps.values()}
    for name, identity in ids.items():
        app = apps.get(name)
        if (not app or not isinstance(identity, str) or not _APP_ID.fullmatch(identity)
                or identity in taken or identity.partition(".")[0] != app.app_id.partition(".")[0]):
            return None
        taken.add(identity)
    return ids


def _test_models(text: str, phone_names: set[str]) -> dict[str, str]:
    """Accept only explicit, unambiguous choices with a known price."""
    models = _unique_object(text)
    if not models or phone_names.intersection(models):
        return {}
    for name, model in models.items():
        if not isinstance(model, str) or model not in PRICES or split_model(model)[0] != _TEST_LABS.get(name):
            return {}
    return models


def _tester(text: str, apps: dict[str, App]) -> Tester | None:
    """None when anything in it is wrong."""
    entry = _json_object(text) or {}
    ids, words = ("tenant_id", "audience", "client_id"), ("scope", "role")
    if set(entry) != {*ids, *words, "app", "day_usd"}:
        return None
    if not all(isinstance(entry[n], str) and _GUID.fullmatch(entry[n]) for n in ids):
        return None
    if not all(isinstance(entry[n], str) and _PERMISSION.fullmatch(entry[n]) for n in words):
        return None
    app = apps.get(entry["app"]) if isinstance(entry["app"], str) else None
    day_cap = _usd(entry["day_usd"])
    # An app of the same name would share the tester's counter.
    if app is None or day_cap is None or TESTER in apps:
        return None
    return Tester(
        **{name: entry[name] for name in (*ids, *words)},
        # Not an iPhone app, so it has no Apple identity.
        app=replace(app, name=TESTER, app_id="", day_cap=day_cap),
    )
