"""Copy the ad account into our tables. Changes made by hand in Ads Manager are recorded."""

import json
import logging
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text

from core import alerts, audit
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.vault import Secret
from products.meta_ads import ingest
from products.meta_ads.meta.account import AccountReader, LiveAccount, Totals
from products.meta_ads.meta.leads import may_read_live

log = logging.getLogger(__name__)
DAYS = 28
# Read once, so a fall can be compared with the same weeks last year and those before them.
HISTORY_DAYS = 470

# Set by the process entry point, like ingest.simulated_source.
simulated_account: AccountReader | None = None

UPSERT_OBJECT = text(
    "INSERT INTO ad_objects (tenant_id, account_id, kind, meta_id, name, campaign_id, status, "
    "effective_status, daily_budget, lifetime_budget) VALUES (:t, :a, :kind, :id, :name, "
    ":campaign_id, :status, :effective_status, :daily_budget, :lifetime_budget) "
    "ON CONFLICT (tenant_id, meta_id) DO UPDATE SET "
    "name = :name, status = :status, effective_status = :effective_status, "
    "lifetime_budget = :lifetime_budget, daily_budget = :daily_budget, "
    "budget_changed_at = CASE WHEN ad_objects.daily_budget "
    "IS DISTINCT FROM :daily_budget THEN :now ELSE ad_objects.budget_changed_at END"
)
UPSERT_INSIGHT = text(
    "INSERT INTO insights_daily (tenant_id, account_id, ad_id, campaign_id, date, spend, "
    "impressions, frequency, actions) VALUES (:t, :a, :ad_id, :campaign_id, :date, :spend, "
    ":impressions, :frequency, CAST(:actions AS jsonb)) ON CONFLICT (tenant_id, ad_id, date) "
    "DO UPDATE SET spend = :spend, impressions = :impressions, frequency = :frequency, "
    "actions = CAST(:actions AS jsonb)"
)


async def _unreadable(app: Sessions, tenant_id: UUID, account_id: str) -> None:
    """Until a read works again the policy treats spend as unknown. Alerts on the change."""
    async with tenant_session(app, tenant_id) as session:
        newly = await session.scalar(
            text(
                "UPDATE ad_accounts SET read_failed = true WHERE external_id = :a "
                "AND NOT read_failed RETURNING true"
            ),
            {"a": account_id},
        )
    if newly:
        await alerts.operator(
            "Spend cannot be read",
            f"Tenant {tenant_id}, account {account_id}: budget increases are blocked.",
        )


async def _history(
    reader: AccountReader, token: Secret, account_id: str, today: date, currency: str
) -> dict[date, Totals] | None:
    """The year before. Nice to have: if Meta refuses it, the daily read still counts, and it
    is asked for again next time."""
    try:
        first, last = today - timedelta(days=HISTORY_DAYS), today - timedelta(days=DAYS)
        return await reader.account_spend(token, account_id, first, last, currency)
    except Exception:
        log.warning("the year's history could not be read; trying again next sync", exc_info=True)
        return None


async def sync(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    clock = now or datetime.now(UTC)
    async with tenant_session(app, tenant_id) as session:
        conn = await ingest.connection(TenantContext(tenant_id, session))
        if conn is None:
            return
        account_id = conn.ids["ad_account_id"]
        has_history = await session.scalar(
            text("SELECT history_read FROM ad_accounts WHERE external_id = :a"),
            {"a": account_id},
        )
    reader = LiveAccount() if may_read_live(account_id) else simulated_account
    if reader is None:
        raise ingest.NotAllowed("no account reader: live reads are off for this ad account")

    # All network reads happen before the transaction.
    try:
        info = await reader.account(conn.token, account_id)
        today = clock.astimezone(ZoneInfo(info.timezone)).date()
        since = today - timedelta(days=DAYS - 1)
        objects = await reader.objects(conn.token, account_id)
        insights = await reader.insights(conn.token, account_id, since, today, info.currency)
        totals = await reader.account_spend(conn.token, account_id, since, today, info.currency)
        week = await reader.period(conn.token, account_id, today - timedelta(days=6), today)
        past = (
            None
            if has_history
            else await _history(reader, conn.token, account_id, today, info.currency)
        )
    except Exception:
        await _unreadable(app, tenant_id, account_id)
        raise

    async with tenant_session(app, tenant_id) as session:
        before = await session.scalar(
            text("SELECT status FROM ad_accounts WHERE external_id = :a"), {"a": account_id}
        )
        await session.execute(
            text(
                "INSERT INTO ad_accounts (tenant_id, external_id, status, timezone, currency, "
                "last_synced_at) VALUES (:t, :a, :s, :z, :c, :now) "
                "ON CONFLICT (tenant_id, external_id) DO UPDATE SET status = :s, "
                "timezone = :z, currency = :c, last_synced_at = :now, read_failed = false"
            ),
            {
                "t": tenant_id,
                "a": account_id,
                "s": info.status,
                "z": info.timezone,
                "c": info.currency,
                "now": clock,
            },
        )
        known = {
            row.meta_id: {"status": row.status, "daily_budget": row.daily_budget}
            for row in await session.execute(
                text("SELECT meta_id, status, daily_budget FROM ad_objects WHERE account_id = :a"),
                {"a": account_id},
            )
        }
        # While a launch is being built or runs, the launcher and reconciler answer for it.
        ours = set(
            await session.scalars(
                text(
                    "SELECT d.meta_id FROM desired_objects d JOIN launches l "
                    "ON l.id = d.launch_id WHERE l.status IN ('requested', 'live') "
                    "UNION SELECT action->>'target' FROM changes WHERE status = 'approved'"
                )
            )
        )
        for o in objects:
            seen = {"status": o.status, "daily_budget": o.daily_budget}
            if o.id in known and known[o.id] != seen and o.id not in ours:
                # Not from a launch of ours, so someone else made the change.
                await audit.record(
                    session, tenant_id, "meta", "meta.changed", o.id, known[o.id], seen
                )
            await session.execute(
                UPSERT_OBJECT,
                {
                    "t": tenant_id,
                    "a": account_id,
                    "kind": o.kind,
                    "now": clock,
                    "id": o.id,
                    "name": o.name,
                    "campaign_id": o.campaign_id,
                    **seen,
                    "effective_status": o.effective_status,
                    "lifetime_budget": o.lifetime_budget,
                },
            )
        for gone in known.keys() - {o.id for o in objects}:
            await session.execute(
                text("UPDATE ad_objects SET effective_status = 'GONE' WHERE meta_id = :id"),
                {"id": gone},
            )
        await session.execute(
            text(
                "UPDATE ad_objects SET reach = 0, clicks = 0 WHERE account_id = :a "
                "AND (reach, clicks) IS DISTINCT FROM (0, 0)"  # untouched rows stay untouched
            ),
            {"a": account_id},
        )
        for ad_id, (reach, clicks) in week.items():
            await session.execute(
                text("UPDATE ad_objects SET reach = :r, clicks = :c WHERE meta_id = :id"),
                {"r": reach, "c": clicks, "id": ad_id},
            )
        for day, total in ((past or {}) | totals).items():
            await session.execute(
                text(
                    "INSERT INTO account_spend (tenant_id, account_id, date, spend, "
                    "impressions, clicks, leads) VALUES (:t, :a, :d, :spend, :impressions, "
                    ":clicks, :leads) ON CONFLICT (tenant_id, account_id, date) "
                    "DO UPDATE SET spend = :spend, impressions = :impressions, "
                    "clicks = :clicks, leads = :leads"
                ),
                {"t": tenant_id, "a": account_id, "d": day, **asdict(total)},
            )
        for row in insights:
            await session.execute(
                UPSERT_INSIGHT,
                {
                    "t": tenant_id,
                    "a": account_id,
                    "ad_id": row.ad_id,
                    "campaign_id": row.campaign_id,
                    "date": row.date,
                    "spend": row.spend,
                    "impressions": row.impressions,
                    "frequency": row.frequency,
                    "actions": json.dumps(row.actions),
                },
            )
        if past is not None:
            await session.execute(
                text("UPDATE ad_accounts SET history_read = true WHERE external_id = :a"),
                {"a": account_id},
            )
        for ad_id, (reach, _) in week.items():
            await session.execute(  # kept by day, so a rise in how often people see it shows
                text("UPDATE insights_daily SET reach7 = :r WHERE ad_id = :id AND date = :d"),
                {"r": reach, "id": ad_id, "d": today},
            )
    if info.status != 1 and info.status != before:
        await alerts.operator(
            "Ad account not active",
            f"Tenant {tenant_id}, account {account_id}: status {info.status}. It may be "
            "restricted.",
        )
