"""Fake ad account for reads and for the watchdog. Tests set what it holds."""

from dataclasses import replace
from datetime import date

from core.vault import Secret
from products.meta_ads.meta.account import AccountInfo, AdObject, Insight


class SimulatedAccount:
    def __init__(self, currency: str = "AUD", timezone: str = "Australia/Sydney") -> None:
        self.info = AccountInfo(1, currency, timezone)
        self.things: dict[str, AdObject] = {}
        self.rows: list[Insight] = []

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

    # the watchdog's view
    async def timezone(self, token: Secret, account_id: str) -> str:
        return self.info.timezone

    async def spend(self, token: Secret, account_id: str, since: date, until: date) -> int:
        return sum(r.spend for r in self.rows if since <= r.date <= until)

    async def active_campaigns(self, token: Secret, account_id: str) -> list[str]:
        return [
            o.id for o in self.things.values() if o.kind == "campaign" and o.status == "ACTIVE"
        ]

    async def pause(self, token: Secret, campaign_id: str) -> None:
        self.things[campaign_id] = replace(
            self.things[campaign_id], status="PAUSED", effective_status="PAUSED"
        )
