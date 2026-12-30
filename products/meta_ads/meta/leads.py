"""Reading leads. Endpoints and field names are from Meta's lead ads docs, read 2026-12-24:
guides/lead-ads/retrieving and guides/lead-ads/create."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from core.vault import Secret
from products.meta_ads.meta.graph import Graph

FIELDS = "id,created_time,ad_id,form_id,field_data,custom_disclaimer_responses"


@dataclass(frozen=True)
class RawLead:
    id: str
    form_id: str
    answers: Mapping[str, str]
    checked: frozenset[str] = field(default_factory=frozenset)  # ticked disclaimer keys
    ad_id: str | None = None


class LeadSource(Protocol):
    async def get_lead(self, token: Secret, lead_id: str) -> RawLead: ...

    async def list_forms(self, token: Secret, page_id: str) -> list[str]: ...

    async def list_lead_ids(self, token: Secret, form_id: str, since: datetime) -> list[str]: ...


def parse_lead(data: Mapping[str, Any]) -> RawLead:
    return RawLead(
        id=str(data["id"]),
        ad_id=str(data["ad_id"]) if data.get("ad_id") else None,
        form_id=str(data.get("form_id", "")),
        answers={f["name"]: ", ".join(map(str, f["values"])) for f in data["field_data"]},
        checked=frozenset(
            r["checkbox_key"]
            for r in data.get("custom_disclaimer_responses", [])
            if str(r.get("is_checked")) == "1"
        ),
    )


class LiveLeads(Graph):
    """Read only. Built only when META_LIVE_READ=1, and only for allowlisted ad accounts."""

    async def get_lead(self, token: Secret, lead_id: str) -> RawLead:
        if not lead_id.isdigit():  # it goes into the URL path
            raise ValueError("not a lead id")
        return parse_lead(await self.get(token, lead_id, fields=FIELDS))

    async def list_forms(self, token: Secret, page_id: str) -> list[str]:
        forms = await self.all(token, f"{page_id}/leadgen_forms", fields="id,name")
        return [str(f["id"]) for f in forms]

    async def list_lead_ids(self, token: Secret, form_id: str, since: datetime) -> list[str]:
        where = [
            {"field": "time_created", "operator": "GREATER_THAN", "value": int(since.timestamp())}
        ]
        leads = await self.all(token, f"{form_id}/leads", fields="id", filtering=json.dumps(where))
        return [str(lead["id"]) for lead in leads]


def may_write_live(ad_account_id: str) -> bool:
    """Writing needs the write flag on top of everything reading needs."""
    return os.environ.get("META_LIVE_WRITE") == "1" and may_read_live(ad_account_id)


def may_claude_act_live(ad_account_id: str) -> bool:
    """A third switch, per account, for Claude to act on real money (docs/BRAIN.md). Set it only
    after docs/LIVE_TEST.md has passed."""
    allowed = os.environ.get("META_CLAUDE_AD_ACCOUNTS", "").split(",")
    return may_write_live(ad_account_id) and ad_account_id in allowed


def may_read_live(ad_account_id: str) -> bool:
    allowed = os.environ.get("META_LIVE_ALLOWED_AD_ACCOUNTS", "").split(",")
    return os.environ.get("META_LIVE_READ") == "1" and ad_account_id in allowed
