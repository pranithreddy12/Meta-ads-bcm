"""Reading the ad account. Field names checked against Meta's Python SDK (adsinsights, adaccount,
campaign, adset, ad) and the ad account reference, read 2026-12-24.

Unverified until the first real read is compared with Ads Manager: daily_budget is taken to be in
minor units, spend to be a decimal string in major units."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

from core.vault import Secret
from products.meta_ads.meta.graph import Graph

HUNDREDTHS = {"AUD", "CAD", "EUR", "GBP", "INR", "NZD", "SGD", "USD", "AED"}


@dataclass(frozen=True)
class AccountInfo:
    status: int  # 1 active, 2 disabled, 7 pending risk review, ...
    currency: str
    timezone: str


@dataclass(frozen=True)
class AdObject:
    id: str
    kind: str  # campaign, ad_set, ad
    name: str
    status: str
    effective_status: str
    campaign_id: str | None = None
    daily_budget: int | None = None
    lifetime_budget: int | None = None


@dataclass(frozen=True)
class Insight:
    ad_id: str
    campaign_id: str
    date: date
    spend: int  # minor units
    impressions: int = 0
    frequency: Decimal = Decimal(0)
    actions: list[Mapping[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class Totals:
    """The whole account on one day."""

    spend: int  # minor units
    impressions: int = 0
    clicks: int = 0
    leads: int = 0


# Action names from Meta's Ads Action Stats reference, read 2026-12-26. The lead names overlap,
# so the first one present is used, never their sum. Unverified against a real account.
LINK_CLICKS = ("link_click",)
# 3-second views: the name is not in the SDK; unverified against a real account.
VIDEO_VIEWS = "video_view"
WATCHED = "video_avg_time_watched"
# Conversations an ad started on Messenger. The name is unverified against Meta's docs.
MESSAGES = ("onsite_conversion.messaging_conversation_started_7d",)
FORM_LEADS = ("onsite_conversion.lead_grouped", "leadgen_grouped", "lead")


def counted(actions: Sequence[Mapping[str, Any]], names: Sequence[str]) -> int:
    values = {a.get("action_type"): a.get("value", 0) for a in actions}
    return next((int(Decimal(str(values[n]))) for n in names if n in values), 0)


class AccountReader(Protocol):
    async def account(self, token: Secret, account_id: str) -> AccountInfo: ...

    async def objects(self, token: Secret, account_id: str) -> list[AdObject]: ...

    async def insights(
        self, token: Secret, account_id: str, since: date, until: date, currency: str
    ) -> list[Insight]: ...

    async def account_spend(
        self, token: Secret, account_id: str, since: date, until: date, currency: str
    ) -> dict[date, Totals]: ...

    async def period(
        self, token: Secret, account_id: str, since: date, until: date
    ) -> dict[str, tuple[int, int]]: ...


def act(account_id: str) -> str:
    number = account_id.removeprefix("act_")
    if not number.isdigit():  # it goes into the URL path
        raise ValueError("not an ad account id")
    return f"act_{number}"


def to_minor(spend: str, currency: str) -> int:
    if currency not in HUNDREDTHS:
        raise ValueError(f"add the minor unit of {currency} before reading its spend")
    return int((Decimal(spend) * 100).to_integral_value())


class LiveAccount(Graph):
    async def account(self, token: Secret, account_id: str) -> AccountInfo:
        data = await self.get(
            token, act(account_id), fields="account_status,currency,timezone_name"
        )
        return AccountInfo(int(data["account_status"]), data["currency"], data["timezone_name"])

    async def objects(self, token: Secret, account_id: str) -> list[AdObject]:
        found = []
        for kind, edge, fields in (
            ("campaign", "campaigns", "daily_budget,lifetime_budget"),
            ("ad_set", "adsets", "daily_budget,lifetime_budget,campaign_id"),
            ("ad", "ads", "campaign_id"),
        ):
            for o in await self.all(
                token,
                f"{act(account_id)}/{edge}",
                fields=f"id,name,status,effective_status,{fields}",
            ):
                found.append(
                    AdObject(
                        o["id"],
                        kind,
                        o["name"],
                        o["status"],
                        o["effective_status"],
                        o.get("campaign_id"),
                        int(o["daily_budget"]) if o.get("daily_budget") else None,
                        int(o["lifetime_budget"]) if int(o.get("lifetime_budget") or 0) else None,
                    )
                )
        return found

    async def insights(
        self, token: Secret, account_id: str, since: date, until: date, currency: str
    ) -> list[Insight]:
        rows = await self.all(
            token,
            f"{act(account_id)}/insights",
            level="ad",
            time_increment="1",
            time_range=json.dumps({"since": since.isoformat(), "until": until.isoformat()}),
            fields="ad_id,campaign_id,date_start,spend,impressions,frequency,actions,"
            "video_avg_time_watched_actions",
        )
        return [
            Insight(
                r["ad_id"],
                r["campaign_id"],
                date.fromisoformat(r["date_start"]),
                to_minor(r.get("spend", "0"), currency),
                int(r.get("impressions", 0)),
                Decimal(r.get("frequency", "0")),
                [
                    *r.get("actions", []),
                    *(  # seconds, kept beside the counts
                        {"action_type": WATCHED, "value": w.get("value", 0)}
                        for w in r.get("video_avg_time_watched_actions", [])
                    ),
                ],
            )
            for r in rows
        ]

    async def account_spend(
        self, token: Secret, account_id: str, since: date, until: date, currency: str
    ) -> dict[date, Totals]:
        """The account's own daily totals: they keep what deleted and archived ads did."""
        rows = await self.all(
            token,
            f"{act(account_id)}/insights",
            level="account",
            time_increment="1",
            time_range=json.dumps({"since": since.isoformat(), "until": until.isoformat()}),
            fields="date_start,spend,impressions,actions",
        )
        return {
            date.fromisoformat(r["date_start"]): Totals(
                to_minor(r.get("spend", "0"), currency),
                int(r.get("impressions", 0)),
                counted(r.get("actions", []), LINK_CLICKS),
                counted(r.get("actions", []), FORM_LEADS),
            )
            for r in rows
        }

    async def period(
        self, token: Secret, account_id: str, since: date, until: date
    ) -> dict[str, tuple[int, int]]:
        """(reach, clicks) by ad over the whole period. Reach counts people once, so daily
        rows cannot be added up: no time_increment here. Field names from Meta's SDK."""
        rows = await self.all(
            token,
            f"{act(account_id)}/insights",
            level="ad",
            time_range=json.dumps({"since": since.isoformat(), "until": until.isoformat()}),
            fields="ad_id,reach,clicks",
        )
        return {r["ad_id"]: (int(r.get("reach", 0)), int(r.get("clicks", 0))) for r in rows}
