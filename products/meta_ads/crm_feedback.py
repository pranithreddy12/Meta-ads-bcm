"""Every CRM stage of a Meta lead goes back to Meta through the Conversions API, so it can
learn which leads turned into something (DESIGN section 9). Meta's lead id is all that is sent.

Payload from Meta's conversion leads pages, read 2026-12-24: an event may be at most 7 days old,
and one refused event discards its whole batch."""

import asyncio
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text

from core import alerts, audit, policy
from core.contract import Event, TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import ingest, launch, optimiser
from products.meta_ads.meta.client import AccountRestricted, MetaError

log = logging.getLogger(__name__)

MAX_AGE = timedelta(days=7)
BATCH = 1000
# Calls a run. If nothing at all is accepted the fault is ours or the whole dataset's, so stop
# early; once something is, go on until the refused events are alone.
MAX_CALLS = 40
HARD_CALLS = 500  # about 17 minutes at the write pace; the rest go next hour
# Meta's guidelines for optimising for lead quality [V]; the name of that goal in the API is not
# confirmed, so a person switches it.
MONTHLY_LEADS = 250
QUALIFIED_RATE = (0.01, 0.40)


async def queue(ctx: TenantContext, event: Event) -> None:
    """A new lead or a new stage, once each. Sent later: no network call inside a delivery."""
    await ctx.session.execute(
        text(
            "INSERT INTO crm_events (tenant_id, lead_id, meta_lead_id, stage, event_time) "
            "SELECT l.tenant_id, l.id, l.external_lead_id, s.stage, s.created_at "
            "FROM leads l JOIN lead_stages s ON s.lead_id = l.id AND s.stage = :stage "
            "WHERE l.id = :lead AND l.source = 'meta' AND l.external_lead_id ~ '^[0-9]+$' "
            "ORDER BY s.created_at LIMIT 1 ON CONFLICT (tenant_id, lead_id, stage) DO NOTHING"
        ),
        {"lead": event.payload["lead_id"], "stage": event.payload.get("stage", "new")},
    )


def _event(row: Any) -> dict[str, Any]:
    return {
        "event_name": row.stage,
        "event_time": int(row.event_time.timestamp()),
        "event_id": str(row.id),
        "action_source": "system_generated",
        "user_data": {"lead_id": int(row.meta_lead_id)},
        "custom_data": {"event_source": "crm", "lead_event_source": "Autopilot CRM"},
    }


async def _may_send(ctx: TenantContext, now: datetime) -> bool:
    """The same things that stop other writes: shadow mode, restriction, warm-up and any kill
    switch."""
    state = await optimiser.snapshot(ctx, now)
    a = state.account
    if state.operator_mode in (None, "shadow") or state.kill_switches:
        return False
    return a is not None and not a.restricted and not a.warming_up


async def run(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        conn = await ingest.connection(ctx)
        dataset = conn.ids.get("dataset_id") if conn else None
        if conn is None or not dataset:
            return
        dropped = (
            await session.execute(
                text(
                    "UPDATE crm_events SET status = 'expired' "
                    "WHERE status = 'pending' AND event_time < :old RETURNING id"
                ),
                {"old": now - MAX_AGE},
            )
        ).all()
        rows = (
            await session.execute(
                text(
                    "SELECT id, meta_lead_id, stage, event_time, refused FROM crm_events "
                    "WHERE status = 'pending' ORDER BY refused, event_time, id LIMIT :n"
                ),
                {"n": BATCH},
            )
        ).all()
        may_send = await _may_send(ctx, now)
        # In shadow mode nothing is meant to be sent, so ageing out is no news.
        shadow = await session.scalar(
            text("SELECT mode = 'shadow' FROM product_installs WHERE product_key = 'meta_ads'")
        )
        qualifies = await _newly_qualifies(ctx, now)
    if dropped and not shadow:
        await alerts.operator(
            "CRM events never reached Meta",
            f"Tenant {tenant_id}: {len(dropped)} were over 7 days old and are dropped.",
        )
    if qualifies:
        await alerts.operator(
            "Account qualifies for Conversion Leads",
            f"Tenant {tenant_id}: switch the ad set's performance goal to Conversion Leads "
            "in Ads Manager.",
        )
    if rows and may_send:
        await _send(app, tenant_id, conn, dataset, rows)


async def _send(
    app: Sessions, tenant_id: UUID, conn: ingest.Connection, dataset: str, rows: Sequence[Any]
) -> None:
    test_code = os.environ.get("META_TEST_EVENT_CODE")
    sent: list[UUID] = []
    errors: list[str] = []
    refused: list[UUID] = []
    try:
        client = launch.client_for(conn)
        # One refused event discards its batch, so halve it until the bad ones are alone.
        # A stack, last first: new events before ones refused earlier, newer half first.
        again, fresh = [r for r in rows if r.refused], [r for r in rows if not r.refused]
        parts, calls = [p for p in (again, fresh) if p], 0
        pace = policy.load_config().write_pace_seconds
        while parts and calls < (HARD_CALLS if sent else MAX_CALLS):
            part = parts.pop()
            if calls:
                await asyncio.sleep(pace)
            calls += 1
            try:
                await client.send_events(dataset, [_event(r) for r in part], test_code)
                sent += [r.id for r in part]
            except AccountRestricted:
                raise
            except MetaError as error:
                if len(part) == 1:
                    errors.append(str(error))
                    refused.append(part[0].id)
                else:
                    half = len(part) // 2
                    parts += [part[:half], part[half:]]
        if parts and not errors:
            errors.append("Meta refused events; the rest are tried next hour")
    except AccountRestricted:
        account = conn.ids["ad_account_id"]
        await launch.freeze(app, tenant_id, account)
    except ingest.NotAllowed:
        return  # live writes are off: they wait
    except (httpx.HTTPError, TimeoutError) as error:
        errors.append(str(error))
    async with tenant_session(app, tenant_id) as session:
        for event_id in sent:
            await session.execute(
                text("UPDATE crm_events SET status = 'sent' WHERE id = :id"), {"id": event_id}
            )
        for event_id in refused:
            await session.execute(
                text("UPDATE crm_events SET refused = refused + 1 WHERE id = :id"),
                {"id": event_id},
            )
        if not errors:
            return
        told = await session.scalar(
            text(
                "SELECT 1 FROM audit_log WHERE action = 'crm.failed' "
                "AND created_at > now() - interval '1 day' LIMIT 1"
            )
        )
        why = errors[0]
        await audit.record(
            session,
            tenant_id,
            "launcher",
            "crm.failed",
            dataset,
            after={"events": len(rows) - len(sent), "reason": why},
        )
    log.error("CRM events of tenant %s not sent: %s", tenant_id, why)
    if not told:
        await alerts.operator(
            "CRM events not accepted by Meta",
            f"Tenant {tenant_id}: {len(rows) - len(sent)} waiting. {why}",
        )


async def _newly_qualifies(ctx: TenantContext, now: datetime) -> bool:
    """True the first time: enough leads a month, and of those old enough to judge (28 days),
    a share that reached 'qualified' inside Meta's range."""
    if await ctx.session.scalar(text("SELECT 1 FROM audit_log WHERE action = 'crm.qualifies'")):
        return False
    month, cohort, qualified = (
        await ctx.session.execute(
            text(
                "SELECT count(*) FILTER (WHERE l.created_at >= :month), "
                "count(*) FILTER (WHERE l.created_at < :month AND l.created_at >= :before), "
                "count(*) FILTER (WHERE l.created_at < :month AND l.created_at >= :before "
                "AND EXISTS (SELECT FROM lead_stages s WHERE s.lead_id = l.id "
                "AND s.stage IN ('qualified', 'booked', 'won') "
                "AND s.created_at <= l.created_at + interval '28 days')) "
                "FROM leads l WHERE l.source = 'meta'"
            ),
            {"month": now - timedelta(days=30), "before": now - timedelta(days=58)},
        )
    ).one()
    low, high = QUALIFIED_RATE
    if month < MONTHLY_LEADS or not cohort or not low <= qualified / cohort <= high:
        return False
    await audit.record(
        ctx.session,
        ctx.tenant_id,
        "launcher",
        "crm.qualifies",
        "conversion_leads",
        after={"leads_28_days": month, "qualified": qualified, "of": cohort},
    )
    return True
