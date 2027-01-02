"""Optional model order per feature. An allowance is an estimate, never a billing guarantee."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

from .allowance import Balance, LABS
from .prices import PRICES
from .providers import ConfigError, split_model


@dataclass(frozen=True)
class Offer:
    model: str
    expires: datetime
    balance: Balance

    @property
    def ceiling(self) -> int:
        # Upper bound at statement time. Reservations always recheck the actual time.
        b = self.balance
        return b.included + b.available(b.checked, b.included, self.expires)

    def current(self, now: datetime) -> bool:
        return (
            self.model in self.balance.enabled
            and now < self.expires
            and self.balance.available(now, self.balance.included, self.expires) > 0
        )

    def covers(self, now: datetime, spent: int, cost: int) -> bool:
        return (
            self.current(now)
            and self.balance.available(now, spent, self.expires) >= cost
        )


def read(text: str, models: dict[str, str]) -> dict[str, tuple[list[Offer], bool]]:
    if not text:
        return {}
    try:
        data = json.loads(text)
        if not isinstance(data, dict) or set(data) != {"balances", "routes"}:
            raise ValueError
        balances = {k: Balance.parse(v) for k, v in data["balances"].items()}
        if set(balances) - set(LABS):
            raise ValueError
        routes = {}
        for feature, route in data["routes"].items():
            # BotLane says which model answers, so nothing may send its requests to another.
            if feature.startswith("botlane-"):
                raise ValueError
            if feature not in models or set(route) != {"order", "allow_standard"}:
                raise ValueError
            order, fallback = route["order"], route["allow_standard"]
            if (
                type(fallback) is not bool
                or not isinstance(order, list)
                or not 1 <= len(order) <= 8
                or len(set(order)) != len(order)
            ):
                raise ValueError
            offers = []
            for model in order:
                if model not in PRICES:
                    raise ValueError
                entry = balances[split_model(model)[0]]
                # Revisit a provider at its next expiry only after more urgent
                # choices. Each threshold still shares the same atomic counter.
                dates = {g.expires for g in entry.grants if g.approved and g.remaining}
                offers.extend(Offer(model, end, entry) for end in sorted(dates))
            if len(offers) > 16:
                raise ValueError
            offers.sort(key=lambda offer: offer.expires)
            routes[feature] = (offers, fallback)
        return routes
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        raise ConfigError([], ["GATEWAY_CREDITS"]) from None
