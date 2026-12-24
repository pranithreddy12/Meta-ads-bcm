"""The reads preflight needs. Ad account fields and the Page's is_published and
leadgen_tos_accepted are in Meta's Python SDK, read 2026-12-24. Not confirmed from a page we
could read: the permission entries' keys and `tasks` on /me/accounts. A wrong name there
fails the check, it does not pass it."""

import asyncio
import ipaddress
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from core.vault import Secret
from products.meta_ads.meta.account import act
from products.meta_ads.meta.graph import Graph


async def public_address(host: str) -> bool:
    found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return all(ipaddress.ip_address(entry[4][0]).is_global for entry in found)


class Checks:
    """Mixed into LiveMeta, which holds the token."""

    token: Secret
    graph: Graph
    transport: httpx.AsyncBaseTransport | None

    async def permissions(self) -> set[str]:
        rows = await self.graph.all(self.token, "me/permissions")
        return {r["permission"] for r in rows if r["status"] == "granted"}

    async def account_facts(self, account_id: str) -> dict[str, Any]:
        data = await self.graph.get(
            self.token,
            act(account_id),
            fields="account_status,disable_reason,funding_source,user_tasks,currency,"
            "timezone_name",
        )
        # Meta leaves funding_source out when there is none.
        return {"funding_source": None, **data}

    async def page_facts(self, page_id: str) -> dict[str, Any]:
        data = await self.graph.get(self.token, page_id, fields="is_published,leadgen_tos_accepted")
        pages = await self.graph.all(self.token, "me/accounts", fields="id,tasks")
        tasks: list[str] = next((p["tasks"] for p in pages if p["id"] == page_id), [])
        return {**data, "tasks": tasks}

    async def url_works(self, url: str) -> bool:
        """The client typed this address, so it must not reach into our own network."""
        # ponytail: resolved here and again by the request; pin the address if clients are untrusted
        async with httpx.AsyncClient(transport=self.transport, timeout=20) as client:
            for _ in range(4):
                parts = urlsplit(url)
                if parts.scheme != "https" or not await public_address(parts.hostname or ""):
                    return False
                response = await client.get(url)
                if not response.is_redirect:
                    return response.status_code == 200
                url = urljoin(url, response.headers["location"])
        return False
