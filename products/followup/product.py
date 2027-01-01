"""First reply to a new lead. The consumer only queues; a job sends, so a rolled-back
transaction can never have sent anything."""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import text

from core import alerts, crm, email, killswitch, niche
from core.contract import (
    Action,
    CheckResult,
    Event,
    EventHandler,
    Health,
    JobSpec,
    TenantContext,
)
from core.db import Sessions, tenant_session
from core.registry import load_manifest
from products.followup.scoring import safe_first_name, score

NEEDED = ("offer", "booking_link", "contact_email", "niche_pack")
mailer: email.Mailer | None = None  # tests replace it; otherwise chosen from the environment


class Settings(BaseModel):
    pass


async def facts(ctx: TenantContext) -> dict[str, Any]:
    """Only facts the client confirmed."""
    rows = await ctx.session.execute(
        text("SELECT key, value FROM brain_facts WHERE confirmed_at IS NOT NULL")
    )
    return {key: value for key, value in rows}


async def on_lead(ctx: TenantContext, event: Event) -> None:
    lead = await crm.get_lead(ctx, UUID(event.payload["lead_id"]))
    if lead is None:
        return
    known = await facts(ctx)
    pack = await niche.latest(ctx, str(known.get("niche_pack", "")))
    if pack:
        await ctx.session.execute(
            text("UPDATE leads SET score = :s WHERE id = :id"),
            {"s": score(lead["answers"], pack), "id": lead["id"]},
        )
    if not (pack and lead["email"] and all(k in known for k in NEEDED)):
        return
    if not await crm.may_message(ctx, lead["contact_id"], "email", lead["email"]):
        return
    words = {
        "first_name": safe_first_name(lead["name"]),
        "offer": known["offer"],
        "booking_link": known["booking_link"],
    }
    conversation = await ctx.session.scalar(
        text(
            "INSERT INTO conversations (tenant_id, lead_id, channel) VALUES (:t, :l, 'email') "
            "ON CONFLICT (lead_id, channel) DO UPDATE SET channel = 'email' RETURNING id"
        ),
        {"t": ctx.tenant_id, "l": lead["id"]},
    )
    await ctx.session.execute(
        text(
            "INSERT INTO messages (tenant_id, conversation_id, direction, subject, body, "
            "idempotency_key, status) VALUES (:t, :c, 'out', :s, :b, :k, 'queued') "
            "ON CONFLICT (tenant_id, idempotency_key) DO NOTHING"
        ),
        {
            "t": ctx.tenant_id,
            "c": conversation,
            "s": f"Your enquiry about {words['offer']}",
            "b": pack.follow_up_copy["first_email"].format_map(words),
            "k": f"first:{lead['id']}",
        },
    )


async def _claim(app: Sessions, tenant_id: UUID) -> tuple[UUID, UUID, email.Email | str] | None:
    """Mark one queued message as sending, after re-checking that it may still go. A word in place
    of the email is why it may not."""
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        if any(k.matches("followup", "") for k in await killswitch.active(ctx)):
            return None
        row = (
            await session.execute(
                text(
                    "SELECT m.id, m.subject, m.body, m.created_at < now() - interval '24 hours' "
                    "AS stale, v.lead_id FROM messages m "
                    "JOIN conversations v ON v.id = m.conversation_id "
                    "WHERE m.status = 'queued' ORDER BY m.created_at LIMIT 1 "
                    "FOR UPDATE OF m SKIP LOCKED"
                )
            )
        ).first()
        if row is None:
            return None
        lead = await crm.get_lead(ctx, row.lead_id)
        known = await facts(ctx)
        sender = await session.scalar(text("SELECT legal_name FROM tenants"))
        status = "sending"
        if row.stale:
            status = "expired"
        elif not lead or not await crm.may_message(ctx, lead["contact_id"], "email", lead["email"]):
            status = "suppressed"
        elif not sender or "contact_email" not in known:
            return None  # no sender identity: stays queued
        await session.execute(
            text("UPDATE messages SET status = :s WHERE id = :id"), {"s": status, "id": row.id}
        )
        if status != "sending":
            return row.id, row.lead_id, status
        assert lead
        return (
            row.id,
            row.lead_id,
            email.Email(
                to=lead["email"],
                sender_name=sender,
                reply_to=str(known["contact_email"]),
                subject=row.subject,
                body=row.body,
                unsubscribe_url=email.unsubscribe_url(tenant_id, lead["contact_id"]),
            ),
        )


async def send_queued(app: Sessions, tenant_id: UUID) -> None:
    """At most once: a crash mid-send leaves 'sending' for the operator, never a second email.
    While the mail server cannot be reached messages wait, for a day."""

    async def unanswered(lead_id: UUID, why: str) -> None:
        text_ = f"Tenant {tenant_id}, lead {lead_id}: {why}. Ask the client to reply by hand."
        await alerts.operator("A new lead got no reply", text_)

    sender = mailer or email.mailer_from_env()
    for _ in range(50):
        claimed = await _claim(app, tenant_id)
        if claimed is None:
            return
        message_id, lead_id, outgoing = claimed
        if isinstance(outgoing, str):
            if outgoing == "expired":
                await unanswered(lead_id, "the first email could not be sent for a day")
            continue
        try:
            await sender.send(outgoing)
            status = sender.status
        except email.NotSent:
            status = "queued"
            raise
        except Exception:
            status = "failed"
            await unanswered(lead_id, "the mail server refused the email or broke off")
            raise
        finally:
            async with tenant_session(app, tenant_id) as session:
                await session.execute(
                    text(
                        "UPDATE messages SET status = :s, sent_at = CASE WHEN :ok THEN now() END "
                        "WHERE id = :id"
                    ),
                    {"s": status, "ok": status == sender.status, "id": message_id},
                )
                if status == sender.status:
                    await crm.set_stage(
                        TenantContext(tenant_id, session), lead_id, "contacted", "followup"
                    )


class Followup:
    manifest = load_manifest(Path(__file__).parent)
    settings_model = Settings

    def actions(self) -> Sequence[Action]:
        return []

    def jobs(self) -> Sequence[JobSpec]:
        return [JobSpec("send", timedelta(seconds=5), send_queued)]

    def consumers(self) -> Mapping[str, EventHandler]:
        return {"lead.created": on_lead}

    async def preflight(self, ctx: TenantContext) -> Sequence[CheckResult]:
        known = await facts(ctx)
        sender = await ctx.session.scalar(text("SELECT legal_name FROM tenants"))
        return [
            CheckResult("legal_name", bool(sender), "Set your business's legal name"),
            *[CheckResult(k, k in known, f"Fill in {k}") for k in NEEDED],
        ]

    async def health(self, ctx: TenantContext) -> Health:
        ok = all(c.ok for c in await self.preflight(ctx))
        return Health.GREEN if ok else Health.AMBER


product = Followup()
