"""The client's numbers. Spend is Meta's; leads and qualified leads are our CRM's."""

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from core.contract import TenantContext
from products.meta_ads.optimiser import QUALIFIED, account_row


async def summary(ctx: TenantContext, days: int) -> dict[str, Any]:
    account = await account_row(ctx)
    zone = account.timezone if account else await ctx.session.scalar(
        text("SELECT timezone FROM tenants")
    )
    currency = account.currency if account else await ctx.session.scalar(
        text("SELECT currency FROM tenants")
    )
    since = datetime.now(UTC).astimezone(ZoneInfo(zone)).date() - timedelta(days=days - 1)
    window = {"since": since, "z": zone}

    spend = await ctx.session.scalar(
        text("SELECT coalesce(sum(spend), 0) FROM insights_daily WHERE date >= :since"), window
    )
    leads = (
        await ctx.session.execute(
            text(
                "SELECT count(*), "
                "count(*) FILTER (WHERE EXISTS (SELECT FROM lead_stages s WHERE s.lead_id = l.id "
                f"AND s.stage IN {QUALIFIED})), "
                "count(*) FILTER (WHERE EXISTS (SELECT FROM lead_stages s WHERE s.lead_id = l.id "
                "AND s.stage IN ('booked', 'won'))) "
                "FROM leads l WHERE source = 'meta' "
                "AND (created_at AT TIME ZONE :z)::date >= :since"
            ),
            window,
        )
    ).one()
    ads = await ctx.session.execute(
        text(
            "SELECT o.meta_id AS id, o.name, o.effective_status AS status, "
            "coalesce(i.spend, 0)::bigint AS spend, coalesce(i.impressions, 0)::bigint "
            "AS impressions, o.reach, o.clicks, coalesce(l.leads, 0) AS leads FROM ad_objects o "
            "LEFT JOIN (SELECT ad_id, sum(spend) AS spend, sum(impressions) AS impressions "
            "FROM insights_daily WHERE date >= :since GROUP BY ad_id) i ON i.ad_id = o.meta_id "
            "LEFT JOIN (SELECT ad_external_id, count(*) AS leads FROM leads "
            "WHERE (created_at AT TIME ZONE :z)::date >= :since GROUP BY 1) l "
            "ON l.ad_external_id = o.meta_id WHERE o.kind = 'ad' ORDER BY spend DESC, o.name"
        ),
        window,
    )
    activity = await ctx.session.execute(
        text(
            "SELECT created_at AS at, rule AS what, target, reason, mode "
            "FROM decisions WHERE created_at > now() - interval '7 days' "
            "UNION ALL SELECT created_at, action, target, "
            "coalesce(after->>'reasons', 'Changed in Ads Manager'), NULL FROM audit_log "
            "WHERE actor IN ('watchdog', 'meta', 'launcher', 'reconciler', 'optimiser', 'pause') "
            "AND action <> 'meta.write' AND created_at > now() - interval '7 days' "
            "ORDER BY at DESC LIMIT 50"
        )
    )
    total, qualified, bookings = leads
    return {
        "days": days,
        "currency": currency,
        "synced_at": account.last_synced_at if account else None,
        "account_status": account.status if account else None,
        "spend": int(spend),
        "leads": total,
        "qualified": qualified,
        "bookings": bookings,
        "cost_per_lead": round(spend / total) if total else None,
        "cost_per_qualified": round(spend / qualified) if qualified else None,
        # Reach and clicks are only read for the last 7 days.
        "ads": [
            dict(r._mapping) | ({} if days == 7 else {"reach": None, "clicks": None})
            for r in ads
        ],
        "activity": [dict(r._mapping) for r in activity],
    }
