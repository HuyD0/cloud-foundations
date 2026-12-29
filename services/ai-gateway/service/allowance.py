"""Shared arithmetic for the gateway, offline cost report and local billing reader."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

LABS = ("openai", "anthropic", "google", "foundry")


def moment(value: str) -> datetime:
    t = datetime.fromisoformat(value)
    if not t.tzinfo:
        raise ValueError
    return t.astimezone(UTC)


def amount(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError
    return value


@dataclass(frozen=True)
class Grant:
    expires: datetime
    remaining: int
    kind: str
    approved: bool

    @classmethod
    def parse(cls, item: dict) -> Grant:
        if not isinstance(item, dict) or set(item) != {
            "expires",
            "remaining_micros",
            "kind",
            "approved",
        }:
            raise ValueError
        kind, approved = item["kind"], item["approved"]
        if (
            kind not in ("promotion", "purchased", "unverified")
            or type(approved) is not bool
        ):
            raise ValueError
        if kind == "unverified" and approved:
            raise ValueError
        return cls(
            moment(item["expires"]), amount(item["remaining_micros"]), kind, approved
        )


@dataclass(frozen=True)
class Balance:
    checked: datetime
    included: int
    enabled: tuple[str, ...]
    grants: tuple[Grant, ...]

    @classmethod
    def parse(cls, item: dict) -> Balance:
        required = {"checked", "remaining_micros", "enabled_models"}
        fields = set(item) - {"included_spend_micros"}
        total = amount(item["remaining_micros"])
        if fields == required | {"expires"}:
            # The original single-allowance format already meant approved.
            grants = [Grant(moment(item["expires"]), total, "legacy", True)]
        elif fields == required | {"grants"}:
            rows = item["grants"]
            if not isinstance(rows, list) or len(rows) > 16:
                raise ValueError
            grants = [Grant.parse(row) for row in rows]
            # The statement total is an independent check, never an extra grant.
            if sum(g.remaining for g in grants) != total or len(set(grants)) != len(
                grants
            ):
                raise ValueError
        else:
            raise ValueError
        models = item["enabled_models"]
        if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
            raise ValueError
        return cls(
            moment(item["checked"]),
            amount(item.get("included_spend_micros", 0)),
            tuple(models),
            tuple(sorted(grants, key=lambda g: g.expires)),
        )

    @property
    def refresh(self) -> datetime:
        month = (self.checked.replace(day=1) + timedelta(days=32)).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        return min(month, self.checked + timedelta(days=1))

    def fresh(self, now: datetime) -> bool:
        return self.checked <= now < self.refresh

    def available(
        self, now: datetime, spent: int, through: datetime | None = None
    ) -> int:
        """The same monthly spend reduces every cumulative limit, exactly once."""
        if not self.fresh(now) or not self.enabled or spent < self.included:
            return 0
        total = sum(
            g.remaining
            for g in self.grants
            if g.approved
            and now < g.expires
            and (through is None or g.expires <= through)
        )
        return max(0, total - (spent - self.included))
