"""Once a day: propose, ask the policy engine, record, and queue what may be done."""

import json
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text

from core import audit, policy
from core.contract import ActionKind, Allowed, ProposedAction, TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import funnel, rules
from products.meta_ads.settings import Settings

QUALIFIED = "('qualified', 'booked', 'won')"
LEADS = text(
    "SELECT ad_external_id AS ad, (created_at AT TIME ZONE :z)::date AS day, count(*) AS leads, "
    "count(*) FILTER (WHERE EXISTS (SELECT FROM lead_stages s WHERE s.lead_id = l.id "
    f"AND s.stage IN {QUALIFIED})) AS qualified, "
    "count(*) FILTER (WHERE (created_at AT TIME ZONE :z)::date > :settled "
    "AND NOT EXISTS (SELECT FROM lead_stages s WHERE s.lead_id = l.id "
    f"AND (s.stage IN {QUALIFIED} OR s.stage = 'lost'))) AS undecided FROM leads l "
    "WHERE ad_external_id IS NOT NULL GROUP BY 1, 2"
)


async def account_row(ctx: TenantContext) -> Any:
    return (
        await ctx.session.execute(
            text(
                "SELECT external_id, status, timezone, currency, last_synced_at, "
                "consecutive_errors, read_failed "
                "FROM ad_accounts ORDER BY last_synced_at DESC LIMIT 1"
            )
        )
    ).first()


OFF = "('PAUSED', 'DELETED', 'ARCHIVED')"


async def budgets(ctx: TenantContext) -> tuple[dict[str, int], dict[str, datetime]]:
    """Every budget that could be spent: anything not switched off, whatever Meta calls its
    state. A lifetime budget counts in full, since all of it could go in a day."""
    rows = (
        await ctx.session.execute(
            text(
                "SELECT o.meta_id, coalesce(o.daily_budget, o.lifetime_budget) AS budget, "
                "o.budget_changed_at FROM ad_objects o "
                "LEFT JOIN ad_objects c ON c.meta_id = o.campaign_id "
                "WHERE coalesce(o.daily_budget, o.lifetime_budget) IS NOT NULL "
                f"AND o.status NOT IN {OFF} AND o.effective_status <> 'GONE' AND "
                "(o.kind = 'campaign' OR (o.kind = 'ad_set' AND "
                f"c.status NOT IN {OFF} AND c.effective_status <> 'GONE'))"
            )
        )
    ).all()
    return (
        {r.meta_id: r.budget for r in rows},
        {r.meta_id: r.budget_changed_at for r in rows if r.budget_changed_at},
    )


async def snapshot(ctx: TenantContext, now: datetime) -> policy.Snapshot:
    base = await policy.load_controls(ctx, "meta_ads", now)
    account = await account_row(ctx)
    if account is None:
        return base
    today = now.astimezone(ZoneInfo(account.timezone)).date()
    periods = (
        "SELECT coalesce(sum(spend) FILTER (WHERE date = :d), 0), "
        "coalesce(sum(spend) FILTER (WHERE date >= :w), 0), "
        "coalesce(sum(spend) FILTER (WHERE date >= :m), 0) FROM {} WHERE date <= :d"
    )
    days = {"d": today, "w": today - timedelta(days=today.weekday()), "m": today.replace(day=1)}
    # The larger of the two: ad rows can miss deleted ads, account totals can lag.
    by_ad = (await ctx.session.execute(text(periods.format("insights_daily")), days)).one()
    whole = (await ctx.session.execute(text(periods.format("account_spend")), days)).one()
    spend = [max(int(a), int(b)) for a, b in zip(by_ad, whole, strict=True)]
    committed, changed = await budgets(ctx)
    ours = await ctx.session.scalar(text("SELECT currency FROM tenants"))
    since = await ctx.session.scalar(
        text(
            "SELECT created_at FROM connections "
            "WHERE provider = 'meta_business' AND status = 'active'"
        )
    )
    warmup = timedelta(days=policy.load_config().warmup_days)
    return replace(
        base,
        timezone=account.timezone,
        committed=committed,
        last_budget_change=changed,
        spend=None
        if account.read_failed
        else policy.Spend(spend[0], spend[1], spend[2], account.last_synced_at),
        account=policy.AccountState(
            active=account.status == 1,
            restricted=account.status in (2, 7),
            consecutive_errors=account.consecutive_errors,
            currency_differs=account.currency != ours,
            warming_up=since is None or now < since + warmup,
        ),
        writes_today=await ctx.session.scalar(
            text("SELECT count(*) FROM audit_log WHERE action = 'meta.write' AND created_at >= :d"),
            {"d": now.astimezone(ZoneInfo(account.timezone)).replace(hour=0, minute=0)},
        ),
    )


async def campaigns(ctx: TenantContext, today: date, zone: str) -> list[rules.Campaign]:
    objects = (
        await ctx.session.execute(
            text(
                "SELECT meta_id, kind, campaign_id, effective_status, daily_budget "
                "FROM ad_objects WHERE effective_status <> 'GONE'"
            )
        )
    ).all()
    insights = (
        await ctx.session.execute(
            text(
                "SELECT ad_id, campaign_id, date, spend, impressions, frequency FROM insights_daily"
            )
        )
    ).all()
    settled = today - timedelta(days=funnel.load_limits().steps["qualified"].settle)
    leads = (await ctx.session.execute(LEADS, {"z": zone, "settled": settled})).all()

    week, previous = today - timedelta(days=6), today - timedelta(days=13)
    found = []
    for c in objects:
        if c.kind != "campaign" or c.effective_status != "ACTIVE":
            continue
        rows = [r for r in insights if r.campaign_id == c.meta_id]
        ads = [o for o in objects if o.kind == "ad" and o.campaign_id == c.meta_id]
        ids = {a.meta_id for a in ads} | {r.ad_id for r in rows}
        mine = [x for x in leads if x.ad in ids]

        def window(start: date, end: date, rows: Any = rows, mine: Any = mine) -> rules.Window:
            inside = [r for r in rows if start <= r.date <= end]
            seen = [x for x in mine if start <= x.day <= end]
            shown = sum(r.impressions for r in inside)
            return rules.Window(
                sum(r.spend for r in inside),
                sum(x.leads for x in seen),
                sum(x.qualified for x in seen),
                float(sum(r.frequency * r.impressions for r in inside) / shown) if shown else 0,
            )

        daily: dict[date, int] = {}
        for r in rows:
            daily[r.date] = daily.get(r.date, 0) + r.spend
        spending = [d for d, spend in daily.items() if spend]
        found.append(
            rules.Campaign(
                id=c.meta_id,
                daily_budget=c.daily_budget,
                age_days=(today - min(spending)).days if spending else 0,
                leads_total=sum(x.leads for x in mine),
                last7=window(week, today),
                previous7=window(previous, week - timedelta(days=1)),
                ads=[
                    rules.Ad(
                        a.meta_id,
                        a.effective_status == "ACTIVE",
                        sum(r.spend for r in rows if r.ad_id == a.meta_id),
                        sum(x.leads for x in mine if x.ad == a.meta_id),
                        sum(x.qualified for x in mine if x.ad == a.meta_id),
                        sum(x.undecided for x in mine if x.ad == a.meta_id),
                    )
                    for a in ads
                ],
            )
        )
    return found


async def new_batch(ctx: TenantContext) -> None:
    """Tired ads get new ones written. At most one batch in 14 days; launching it stays a click."""
    made = await ctx.session.scalar(
        text(
            "INSERT INTO ad_plans (tenant_id, ads) SELECT :t, 4 WHERE NOT EXISTS (SELECT FROM "
            "ad_plans WHERE status IN ('requested', 'working') "
            "OR created_at > now() - interval '14 days') RETURNING id"
        ),
        {"t": ctx.tenant_id},
    )
    if made:
        await audit.record(ctx.session, ctx.tenant_id, "optimiser", "ads.requested", str(made))


async def areas(ctx: TenantContext) -> dict[str, dict[str, Any]]:
    """Where each campaign we launched shows its ads, when that is less than the country. Of a
    campaign that is not ours we do not know, so a signed area stops us spending more on it."""
    rows = await ctx.session.execute(
        text(
            "SELECT d.meta_id, l.area FROM launches l JOIN desired_objects d "
            "ON d.launch_id = l.id AND d.kind = 'campaign' AND d.meta_id IS NOT NULL "
            "WHERE l.area IS NOT NULL"
        )
    )
    return {r.meta_id: r.area for r in rows}


async def optimise(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    from products.meta_ads import changes  # it needs snapshot() from here

    now = now or datetime.now(UTC)
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        account = await account_row(ctx)
        if account is None:
            return
        stored = await session.scalar(
            text("SELECT settings FROM product_installs WHERE product_key = 'meta_ads'")
        )
        settings = Settings.model_validate(stored or {})
        state = await snapshot(ctx, now)
        config, thresholds = policy.load_config(), rules.load_thresholds()
        today = now.astimezone(ZoneInfo(account.timezone)).date()
        mode = policy.effective_mode(state)
        if state.mandate:  # never propose a bigger step than the client signed for
            step = min(thresholds.step_pct, state.mandate.max_step_pct)
            thresholds = thresholds.model_copy(update={"step_pct": step})
        from products.meta_ads import launch  # it imports this module

        driven, shown_in = await launch.brain_drives(ctx), await areas(ctx)
        for campaign in await campaigns(ctx, today, account.timezone):
            for p in rules.propose(campaign, settings.target_cpl_minor, thresholds):
                verdict, queued = None, None
                if p.action:
                    action = ProposedAction(
                        name=p.action,
                        kind=ActionKind.REDUCE_RISK if p.action == "pause" else ActionKind.SPEND,
                        target=p.target,
                        account_id=account.external_id,
                        mandate_version=state.mandate.version if state.mandate else None,
                        daily_budget_minor=p.new_budget,
                        offer=settings.offer,
                        locations=tuple(settings.locations),
                        area=shown_in.get(p.target),
                    )
                    # Would it pass if clicked? Only then is it worth asking for a click.
                    clicked = replace(state, approved_hash=policy.action_hash(action))
                    answer = policy.evaluate(action, clicked, config)
                    changes_something = p.action == "pause" or p.new_budget != campaign.daily_budget
                    # Where Claude decides, only it raises: two deciders would pull apart.
                    raises = (p.new_budget or 0) > (campaign.daily_budget or 0)
                    wanted = (
                        isinstance(answer, Allowed)
                        and changes_something
                        and not (driven and raises)
                    )
                    if wanted and mode in ("supervised", "autopilot"):
                        queued = action
                    verdict = {
                        "allowed": isinstance(answer, Allowed),
                        **asdict(answer),
                    }
                before = campaign.daily_budget if p.action == "set_budget" else None
                decision_id = await session.scalar(
                    text(
                        "INSERT INTO decisions (tenant_id, rule, target, day, inputs, before, "
                        "after, reason, verdict, mandate_version, mode) VALUES (:t, :rule, "
                        ":target, :day, CAST(:inputs AS jsonb), CAST(:before AS jsonb), "
                        "CAST(:after AS jsonb), :reason, CAST(:verdict AS jsonb), :v, :mode) "
                        "ON CONFLICT (tenant_id, target, rule, day) DO NOTHING RETURNING id"
                    ),
                    {
                        "t": tenant_id,
                        "rule": p.rule,
                        "target": p.target,
                        "day": today,
                        "inputs": json.dumps(p.inputs),
                        "before": json.dumps({"daily_budget": before} if before else None),
                        "after": json.dumps(
                            {"daily_budget": p.new_budget}
                            if p.new_budget
                            else {"status": "PAUSED"}
                            if p.action == "pause"
                            else None
                        ),
                        "reason": p.reason,
                        "verdict": json.dumps(verdict, default=str),
                        "v": state.mandate.version if state.mandate else None,
                        "mode": mode,
                    },
                )
                # Shadow writes nothing, not even a request for new copy (it costs AI budget).
                if p.rule == "fatigue" and decision_id and mode in ("supervised", "autopilot"):
                    await new_batch(ctx)
                if queued and decision_id:
                    assert mode
                    expires = now + timedelta(hours=thresholds.approval_hours)
                    await changes.queue(ctx, decision_id, queued, before, p.reason, mode, expires)
