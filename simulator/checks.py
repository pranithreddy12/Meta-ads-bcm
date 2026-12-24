"""What the simulated Meta answers to preflight. `broken` overrides one part of it."""

from typing import Any

from simulator.account import SimulatedAccount


class SimulatedChecks:
    account: SimulatedAccount | None
    broken: dict[str, Any]

    async def permissions(self) -> set[str]:
        from products.meta_ads.preflight import PERMISSIONS

        return set(self.broken.get("permissions", PERMISSIONS))

    async def account_facts(self, account_id: str) -> dict[str, Any]:
        info = (self.account or SimulatedAccount()).info
        return {
            "account_status": info.status,
            "disable_reason": 0,
            "funding_source": "card",
            "user_tasks": ["ADVERTISE"],
            "currency": info.currency,
            "timezone_name": info.timezone,
            **self.broken.get("account", {}),
        }

    async def page_facts(self, page_id: str) -> dict[str, Any]:
        return {
            "is_published": True,
            "leadgen_tos_accepted": True,
            "tasks": ["ADVERTISE"],
            **self.broken.get("page", {}),
        }

    async def url_works(self, url: str) -> bool:
        return bool(self.broken.get("url", True))
