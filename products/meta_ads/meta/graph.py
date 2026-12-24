"""GET requests to the Graph API with cursor paging. Read only: there is no POST here."""

import asyncio
import json
import logging
from typing import Any

import httpx

from core.vault import Secret

GRAPH = "https://graph.facebook.com/v27.0"
SLOW_AT_PCT = 75
log = logging.getLogger(__name__)


def usage_pct(headers: httpx.Headers) -> float:
    """Highest percentage in X-Business-Use-Case-Usage (Graph rate limiting docs)."""
    try:
        usage = json.loads(headers.get("x-business-use-case-usage", "{}"))
        return max(
            (
                float(row[key])
                for rows in usage.values()
                for row in rows
                for key in ("call_count", "total_cputime", "total_time")
            ),
            default=0,
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0


class Graph:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    async def get(self, token: Secret, path: str, **params: str) -> dict[str, Any]:
        async with httpx.AsyncClient(transport=self.transport, timeout=20) as client:
            response = await client.get(
                f"{GRAPH}/{path}",
                params=params,
                headers={"Authorization": f"Bearer {token.reveal()}"},
            )
        response.raise_for_status()
        if usage_pct(response.headers) >= SLOW_AT_PCT:
            log.warning("Meta usage is high, slowing down")
            await asyncio.sleep(30)
        body: dict[str, Any] = response.json()
        return body

    async def all(self, token: Secret, path: str, **params: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        after = None
        for _ in range(100):  # a cursor that never ends must not loop forever
            page = await self.get(token, path, **params, **({"after": after} if after else {}))
            found += page["data"]
            next_after = page.get("paging", {}).get("cursors", {}).get("after")
            if not page["data"] or not next_after or next_after == after:
                break
            after = next_after
        else:  # a short list could make the launcher create a duplicate
            raise httpx.HTTPError(f"too many pages from {path}")
        return found
