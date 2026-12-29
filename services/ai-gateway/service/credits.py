"""Optional model order per feature. An allowance is an estimate, never a billing guarantee."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .prices import PRICES
from .providers import ConfigError, split_model


@dataclass(frozen=True)
class Offer:
    model: str
    checked: datetime
    expires: datetime
    ceiling: int  # Conservative ceiling on *all* gateway spending at this lab this UTC month.
    available: bool
    included: int  # This month's settled spend already reflected in the balance.

    def current(self, now: datetime) -> bool:
        now = now.astimezone(UTC)
        return (
            self.available
            and self.checked.strftime("%Y-%m") == now.strftime("%Y-%m")
            and self.checked
            <= now
            < min(self.expires, self.checked + timedelta(days=1))
        )


def read(text: str, models: dict[str, str]) -> dict[str, tuple[list[Offer], bool]]:
    if not text:
        return {}
    try:
        data = json.loads(text)
        if not isinstance(data, dict) or set(data) != {"balances", "routes"}:
            raise ValueError
        routes = {}
        for feature, route in data["routes"].items():
            if feature not in models or set(route) != {"order", "allow_standard"}:
                raise ValueError
            order, fallback = route["order"], route["allow_standard"]
            if (
                type(fallback) is not bool
                or not isinstance(order, list)
                or not 1 <= len(order) <= 8
            ):
                raise ValueError
            offers = []
            for model in order:
                if model not in PRICES:
                    raise ValueError
                entry = data["balances"][split_model(model)[0]]
                if set(entry) - {"included_spend_micros"} != {
                    "checked",
                    "expires",
                    "remaining_micros",
                    "enabled_models",
                }:
                    raise ValueError
                checked, expires = (
                    datetime.fromisoformat(entry[k]) for k in ("checked", "expires")
                )
                included = entry.get("included_spend_micros", 0)
                cap, enabled = entry["remaining_micros"], entry["enabled_models"]
                if (
                    not checked.tzinfo
                    or not expires.tzinfo
                    or type(included) is not int
                    or included < 0
                    or type(cap) is not int
                    or cap < 0
                    or not isinstance(enabled, list)
                ):
                    raise ValueError
                offers.append(
                    Offer(
                        model,
                        checked.astimezone(UTC),
                        expires.astimezone(UTC),
                        cap + included,
                        model in enabled,
                        included,
                    )
                )
            # Use the owner's order to break ties between equally urgent credits.
            offers.sort(key=lambda offer: offer.expires)
            routes[feature] = (offers, fallback)
        return routes
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        raise ConfigError([], ["GATEWAY_CREDITS"]) from None
