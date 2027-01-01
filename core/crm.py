"""Contacts, leads, consent and suppression. Shared by all products."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text

from core.contract import TenantContext
from core.events import emit

STAGES = ("new", "contacted", "qualified", "booked", "won", "lost")
LOST_REASONS = ("price", "timing", "no_reply", "not_a_fit", "competitor", "other")
# Stages these set say nothing about how fast a person answered.
AUTOMATIC = ("system", "followup")


@dataclass(frozen=True)
class Consent:
    channel: str
    text_shown: str


@dataclass(frozen=True)
class NewLead:
    source: str
    external_id: str
    name: str | None
    email: str | None
    phone: str | None
    answers: Mapping[str, str]
    consents: tuple[Consent, ...] = ()
    ad_id: str | None = None


def address_hash(address: str) -> str:
    return hashlib.sha256(address.strip().lower().encode()).hexdigest()


async def lead_exists(ctx: TenantContext, external_id: str) -> bool:
    found = await ctx.session.scalar(
        text("SELECT 1 FROM leads WHERE external_lead_id = :e"), {"e": external_id}
    )
    return found is not None


async def add_lead(ctx: TenantContext, lead: NewLead) -> UUID | None:
    """Idempotent on external_id: None means we already had it. Publishes lead.created."""
    if await lead_exists(ctx, lead.external_id):
        return None
    contact = {
        "t": ctx.tenant_id,
        "n": lead.name,
        "e": lead.email.strip().lower() if lead.email else None,
        "p": lead.phone,
    }
    contact_id = await ctx.session.scalar(
        text(
            "INSERT INTO contacts (tenant_id, name, email, phone) VALUES (:t, :n, :e, :p) "
            "ON CONFLICT (tenant_id, email) DO UPDATE SET "
            "name = coalesce(:n, contacts.name), phone = coalesce(:p, contacts.phone) RETURNING id"
        ),
        contact,
    )
    lead_id: UUID | None = await ctx.session.scalar(
        text(
            "INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers, "
            "ad_external_id) VALUES (:t, :c, :s, :x, CAST(:a AS jsonb), :ad) "
            "ON CONFLICT (tenant_id, external_lead_id) DO NOTHING RETURNING id"
        ),
        {
            "t": ctx.tenant_id,
            "c": contact_id,
            "s": lead.source,
            "x": lead.external_id,
            "a": json.dumps(dict(lead.answers)),
            "ad": lead.ad_id,
        },
    )
    if lead_id is None:
        return None
    for consent in lead.consents:
        await ctx.session.execute(
            text(
                "INSERT INTO consents (tenant_id, contact_id, channel, text_shown, source) "
                "VALUES (:t, :c, :ch, :x, :s) ON CONFLICT (contact_id, channel, source) DO NOTHING"
            ),
            {
                "t": ctx.tenant_id,
                "c": contact_id,
                "ch": consent.channel,
                "x": consent.text_shown,
                "s": f"{lead.source}:{lead.external_id}",
            },
        )
    await set_stage(ctx, lead_id, "new", "system", publish=False)
    await emit(ctx, "lead.created", {"lead_id": str(lead_id)}, f"lead.created:{lead_id}")
    return lead_id


async def get_lead(ctx: TenantContext, lead_id: UUID) -> dict[str, Any] | None:
    row = (
        await ctx.session.execute(
            text(
                "SELECT l.id, l.contact_id, l.answers, l.score, l.source, l.created_at, "
                "c.name, c.email, c.phone, (SELECT stage FROM lead_stages s "
                "WHERE s.lead_id = l.id ORDER BY created_at DESC, id LIMIT 1) AS stage "
                "FROM leads l JOIN contacts c ON c.id = l.contact_id WHERE l.id = :id"
            ),
            {"id": lead_id},
        )
    ).first()
    return None if row is None else dict(row._mapping)


async def set_stage(
    ctx: TenantContext,
    lead_id: UUID,
    stage: str,
    by: str,
    publish: bool = True,
    reason: str | None = None,
    value_minor: int | None = None,
) -> None:
    """`reason` goes with a lost lead, `value_minor` (what the sale was worth) with a won one."""
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage}")
    if reason is not None and (stage != "lost" or reason not in LOST_REASONS):
        raise ValueError("a reason is one of the known ones, for a lost lead")
    if value_minor is not None and (stage != "won" or value_minor <= 0):
        raise ValueError("a value is more than zero, for a won lead")
    stage_id = await ctx.session.scalar(
        text(
            "INSERT INTO lead_stages (tenant_id, lead_id, stage, set_by, created_at, reason, "
            "value_minor) VALUES (:t, :l, :s, :by, clock_timestamp(), :r, :v) RETURNING id"
        ),
        {
            "t": ctx.tenant_id,
            "l": lead_id,
            "s": stage,
            "by": by,
            "r": reason,
            "v": value_minor,
        },
    )
    if publish:
        payload = {"lead_id": str(lead_id), "stage": stage}
        await emit(ctx, "lead.stage_changed", payload, f"lead.stage:{stage_id}")


async def may_message(ctx: TenantContext, contact_id: UUID, channel: str, address: str) -> bool:
    """Consent on record and not suppressed."""
    allowed: bool = await ctx.session.scalar(
        text(
            "SELECT EXISTS (SELECT FROM consents WHERE contact_id = :c AND channel = :ch) "
            "AND NOT EXISTS (SELECT FROM suppressions WHERE channel = :ch AND address_hash = :h)"
        ),
        {"c": contact_id, "ch": channel, "h": address_hash(address)},
    )
    return allowed


async def suppress(ctx: TenantContext, channel: str, address: str, reason: str) -> None:
    await ctx.session.execute(
        text(
            "INSERT INTO suppressions (tenant_id, channel, address_hash, reason) "
            "VALUES (:t, :ch, :h, :r) ON CONFLICT (tenant_id, channel, address_hash) DO NOTHING"
        ),
        {"t": ctx.tenant_id, "ch": channel, "h": address_hash(address), "r": reason},
    )
