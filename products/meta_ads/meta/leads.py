"""Reading leads. Endpoints and field names are from Meta's lead ads docs, read 2026-12-24:
guides/lead-ads/retrieving and guides/lead-ads/create."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx

from core.vault import Secret

GRAPH = "https://graph.facebook.com/v27.0"
FIELDS = "id,created_time,ad_id,form_id,field_data,custom_disclaimer_responses"


@dataclass(frozen=True)
class RawLead:
    id: str
    form_id: str
    answers: Mapping[str, str]
    checked: frozenset[str] = field(default_factory=frozenset)  # ticked disclaimer keys


class LeadSource(Protocol):
    async def get_lead(self, token: Secret, lead_id: str) -> RawLead: ...

    async def list_forms(self, token: Secret, page_id: str) -> list[str]: ...

    async def list_lead_ids(self, token: Secret, form_id: str, since: datetime) -> list[str]: ...


def parse_lead(data: Mapping[str, Any]) -> RawLead:
    return RawLead(
        id=str(data["id"]),
        form_id=str(data.get("form_id", "")),
        answers={f["name"]: ", ".join(map(str, f["values"])) for f in data["field_data"]},
        checked=frozenset(
            r["checkbox_key"]
            for r in data.get("custom_disclaimer_responses", [])
            if str(r.get("is_checked")) == "1"
        ),
    )


class LiveLeads:
    """Read only. Built only when META_LIVE_READ=1, and only for allowlisted ad accounts."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    async def _get(self, token: Secret, path: str, **params: str) -> dict[str, Any]:
        async with httpx.AsyncClient(transport=self.transport, timeout=20) as client:
            response = await client.get(
                f"{GRAPH}/{path}", params={**params, "access_token": token.reveal()}
            )
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        return body

    async def _all(self, token: Secret, path: str, **params: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        after = None
        for _ in range(100):  # a cursor that never ends must not loop forever
            page = await self._get(token, path, **params, **({"after": after} if after else {}))
            found += page["data"]
            next_after = page.get("paging", {}).get("cursors", {}).get("after")
            if not page["data"] or not next_after or next_after == after:
                break
            after = next_after
        return found

    async def get_lead(self, token: Secret, lead_id: str) -> RawLead:
        if not lead_id.isdigit():  # it goes into the URL path
            raise ValueError("not a lead id")
        return parse_lead(await self._get(token, lead_id, fields=FIELDS))

    async def list_forms(self, token: Secret, page_id: str) -> list[str]:
        forms = await self._all(token, f"{page_id}/leadgen_forms", fields="id,name")
        return [str(f["id"]) for f in forms]

    async def list_lead_ids(self, token: Secret, form_id: str, since: datetime) -> list[str]:
        where = [{"field": "time_created", "operator": "GREATER_THAN",
                  "value": int(since.timestamp())}]
        leads = await self._all(
            token, f"{form_id}/leads", fields="id", filtering=json.dumps(where)
        )
        return [str(lead["id"]) for lead in leads]


def may_read_live(ad_account_id: str) -> bool:
    allowed = os.environ.get("META_LIVE_ALLOWED_AD_ACCOUNTS", "").split(",")
    return os.environ.get("META_LIVE_READ") == "1" and ad_account_id in allowed
