"""Facebook Login for Business: a client connects their own business and we get a system user
token for it. From Meta's login, system user and Page webhook pages, read 2026-12-24.

Not verified until a real login: the raw dialog URL with these parameters, the exchange reply,
and that me/accounts returns Page tokens for this kind of token."""

from typing import Any, Protocol
from urllib.parse import urlencode

import httpx

from core.vault import Secret
from products.meta_ads.meta.graph import GRAPH

DIALOG = "https://www.facebook.com/v27.0/dialog/oauth"


class Login(Protocol):
    def url(self, redirect_uri: str, state: str) -> str: ...

    async def exchange(self, code: str, redirect_uri: str) -> Secret: ...

    async def pages(self, token: Secret) -> list[dict[str, str]]: ...

    async def subscribe(self, token: Secret, page_id: str) -> None: ...


class LiveLogin:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        config_id: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.app_id, self.app_secret, self.config_id = app_id, app_secret, config_id
        self.transport = transport

    def url(self, redirect_uri: str, state: str) -> str:
        return f"{DIALOG}?" + urlencode(
            {
                "client_id": self.app_id,
                "config_id": self.config_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "response_type": "code",
                "override_default_response_type": "true",
            }
        )

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        async with httpx.AsyncClient(transport=self.transport, timeout=20) as client:
            response = await client.request(method, f"{GRAPH}/{path}", **kwargs)
        # Never the URL or body in the message: they carry the app secret or a token.
        if not response.is_success:
            raise httpx.HTTPError(f"Meta answered {response.status_code} to {path}")
        body: dict[str, Any] = response.json()
        return body

    async def exchange(self, code: str, redirect_uri: str) -> Secret:
        body = await self._call(
            "GET",
            "oauth/access_token",
            params={
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
        return Secret(str(body["access_token"]))

    async def _accounts(self, token: Secret) -> list[dict[str, Any]]:
        # ponytail: one page of 100; follow cursors when a business grants more Pages.
        body = await self._call(
            "GET",
            "me/accounts",
            params={"fields": "id,name,access_token", "limit": "100"},
            headers={"Authorization": f"Bearer {token.reveal()}"},
        )
        rows: list[dict[str, Any]] = body["data"]
        return rows

    async def pages(self, token: Secret) -> list[dict[str, str]]:
        return [{"id": p["id"], "name": p.get("name", "")} for p in await self._accounts(token)]

    async def subscribe(self, token: Secret, page_id: str) -> None:
        """So new leads arrive at once. A write: the caller checks that writes are allowed."""
        page = next(p for p in await self._accounts(token) if p["id"] == page_id)
        body = await self._call(
            "POST",
            f"{int(page_id)}/subscribed_apps",
            data={"subscribed_fields": "leadgen"},
            headers={"Authorization": f"Bearer {page['access_token']}"},
        )
        if body.get("success") is not True:
            raise httpx.HTTPError("Meta did not confirm the Page subscription")
