"""The watchdog's own Meta client: read spend, pause a campaign, nothing else. It deliberately
shares no code with the optimiser or the product's Meta client.

Endpoints as in Meta's insights docs and the Python SDK (campaign status PAUSED), read
2026-12-24."""

import json
import os
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

import httpx

from core.vault import Secret

GRAPH = "https://graph.facebook.com/v27.0"


class Guard(Protocol):
    async def timezone(self, token: Secret, account_id: str) -> str: ...

    async def spend(self, token: Secret, account_id: str, since: date, until: date) -> int: ...

    async def active_campaigns(self, token: Secret, account_id: str) -> list[str]: ...

    async def daily_budgets(self, token: Secret, account_id: str) -> int: ...

    async def daily_spend(
        self, token: Secret, account_id: str, since: date, until: date
    ) -> dict[str, dict[date, int]]: ...

    async def pause(self, token: Secret, campaign_id: str) -> None: ...


def _act(account_id: str) -> str:
    number = account_id.removeprefix("act_")
    if not number.isdigit():
        raise ValueError("not an ad account id")
    return f"act_{number}"


class LiveGuard:
    """Currencies with two decimal places only, like the product's reader."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    async def _call(
        self, method: str, token: Secret, path: str, **params: str
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(transport=self.transport, timeout=20) as client:
            response = await client.request(
                method,
                f"{GRAPH}/{path}",
                params=params,
                headers={"Authorization": f"Bearer {token.reveal()}"},
            )
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        return body

    async def timezone(self, token: Secret, account_id: str) -> str:
        data = await self._call("GET", token, _act(account_id), fields="timezone_name")
        return str(data["timezone_name"])

    async def spend(self, token: Secret, account_id: str, since: date, until: date) -> int:
        data = await self._call(
            "GET",
            token,
            f"{_act(account_id)}/insights",
            fields="spend",
            time_range=json.dumps({"since": since.isoformat(), "until": until.isoformat()}),
        )
        return int(sum(Decimal(r["spend"]) for r in data["data"]) * 100)

    async def _list(self, token: Secret, path: str, fields: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        after = ""
        for _ in range(50):
            data = await self._call(
                "GET", token, path, fields=fields, **({"after": after} if after else {})
            )
            found += data["data"]
            cursor = data.get("paging", {}).get("cursors", {}).get("after", "")
            if not data["data"] or not cursor or cursor == after:
                return found
            after = cursor
        # A short list must not read as "everything is paused".
        raise httpx.HTTPError("too many pages")

    async def active_campaigns(self, token: Secret, account_id: str) -> list[str]:
        found = await self._list(token, f"{_act(account_id)}/campaigns", "id,status")
        return [c["id"] for c in found if c["status"] == "ACTIVE"]

    async def daily_budgets(self, token: Secret, account_id: str) -> int:
        """What is running may spend each day. A budget sits on the campaign or its ad sets."""
        # ponytail: lifetime budgets have no daily figure and are not reserved for.
        campaigns = await self._list(
            token, f"{_act(account_id)}/campaigns", "id,status,daily_budget"
        )
        running = {c["id"]: c.get("daily_budget") for c in campaigns if c["status"] == "ACTIVE"}
        total = sum(int(budget) for budget in running.values() if budget)
        if all(running.values()):
            return total
        ad_sets = await self._list(
            token, f"{_act(account_id)}/adsets", "id,status,campaign_id,daily_budget"
        )
        return total + sum(
            int(a["daily_budget"])
            for a in ad_sets
            if a["status"] == "ACTIVE" and a.get("daily_budget")
            and a["campaign_id"] in running and not running[a["campaign_id"]]
        )

    async def daily_spend(
        self, token: Secret, account_id: str, since: date, until: date
    ) -> dict[str, dict[date, int]]:
        found: dict[str, dict[date, int]] = {}
        after = ""
        for _ in range(50):
            data = await self._call(
                "GET",
                token,
                f"{_act(account_id)}/insights",
                level="campaign",
                time_increment="1",
                fields="campaign_id,date_start,spend",
                time_range=json.dumps({"since": since.isoformat(), "until": until.isoformat()}),
                **({"after": after} if after else {}),
            )
            for r in data["data"]:
                day = date.fromisoformat(r["date_start"])
                found.setdefault(r["campaign_id"], {})[day] = int(Decimal(r["spend"]) * 100)
            cursor = data.get("paging", {}).get("cursors", {}).get("after", "")
            if not data["data"] or not cursor or cursor == after:
                break
            after = cursor
        else:
            raise httpx.HTTPError("too many pages of spend")
        return found

    async def pause(self, token: Secret, campaign_id: str) -> None:
        if not campaign_id.isdigit():
            raise ValueError("not a campaign id")
        await self._call("POST", token, campaign_id, status="PAUSED")


def may_write_live(account_id: str) -> bool:
    """Writing needs the read flag, the write flag and the allowlist."""
    allowed = os.environ.get("META_LIVE_ALLOWED_AD_ACCOUNTS", "").split(",")
    return (
        os.environ.get("META_LIVE_READ") == "1"
        and os.environ.get("META_LIVE_WRITE") == "1"
        and account_id in allowed
    )
