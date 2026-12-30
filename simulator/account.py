"""Fake ad account for reads and for the watchdog. Tests set what it holds."""

from dataclasses import astuple, replace
from datetime import date

from core.vault import Secret
from products.meta_ads.meta.account import (
    FORM_LEADS,
    LINK_CLICKS,
    AccountInfo,
    AdObject,
    Insight,
    Totals,
    counted,
)


class SimulatedAccount:
    def __init__(self, currency: str = "AUD", timezone: str = "Australia/Sydney") -> None:
        self.info = AccountInfo(1, currency, timezone)
        self.things: dict[str, AdObject] = {}
        self.rows: list[Insight] = []
        self.reached: dict[str, tuple[int, int]] = {}  # ad id: (reach, clicks)
        self.lifetime: dict[str, int] = {}  # per campaign, where rows do not go back far
        self.hidden: list[tuple[date, int]] = []  # spent by ads since deleted or archived

    def put(self, *objects: AdObject) -> None:
        self.things |= {o.id: o for o in objects}

    async def account(self, token: Secret, account_id: str) -> AccountInfo:
        return self.info

    async def objects(self, token: Secret, account_id: str) -> list[AdObject]:
        return list(self.things.values())

    async def insights(
        self, token: Secret, account_id: str, since: date, until: date, currency: str
    ) -> list[Insight]:
        return [r for r in self.rows if since <= r.date <= until]

    async def account_spend(
        self, token: Secret, account_id: str, since: date, until: date, currency: str
    ) -> dict[date, Totals]:
        found = [
            (
                r.date,
                r.spend,
                r.impressions,
                counted(r.actions, LINK_CLICKS),
                counted(r.actions, FORM_LEADS),
            )
            for r in self.rows
        ] + [(day, amount, 0, 0, 0) for day, amount in self.hidden]
        totals: dict[date, Totals] = {}
        for day, *numbers in found:
            if since <= day <= until:
                before = astuple(totals.get(day, Totals(0)))
                totals[day] = Totals(*(a + b for a, b in zip(before, numbers, strict=True)))
        return totals

    async def period(
        self, token: Secret, account_id: str, since: date, until: date
    ) -> dict[str, tuple[int, int]]:
        return dict(self.reached)

    # the watchdog's view
    async def timezone(self, token: Secret, account_id: str) -> str:
        return self.info.timezone

    async def spend(self, token: Secret, account_id: str, since: date, until: date) -> int:
        totals = await self.account_spend(token, account_id, since, until, "")
        return sum(t.spend for t in totals.values())

    async def active_campaigns(self, token: Secret, account_id: str) -> list[str]:
        return [o.id for o in self.things.values() if o.kind == "campaign" and o.status == "ACTIVE"]

    async def daily_budgets(self, token: Secret, account_id: str) -> int:
        on = {o.id: o for o in self.things.values() if o.status == "ACTIVE"}
        return sum(
            o.daily_budget or 0
            for o in on.values()
            if o.kind == "campaign"
            or (o.kind == "ad_set" and (c := on.get(o.campaign_id or "")) and not c.daily_budget)
        )

    async def daily_spend(
        self, token: Secret, account_id: str, since: date, until: date
    ) -> dict[str, dict[date, int]]:
        found: dict[str, dict[date, int]] = {}
        for r in self.rows:
            if since <= r.date <= until:
                days = found.setdefault(r.campaign_id, {})
                days[r.date] = days.get(r.date, 0) + r.spend
        return found

    async def pause(self, token: Secret, campaign_id: str) -> None:
        self.things[campaign_id] = replace(
            self.things[campaign_id], status="PAUSED", effective_status="PAUSED"
        )
