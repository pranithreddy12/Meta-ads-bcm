"""What came of it. Each recommendation that was carried out is compared with what it promised,
and the client's week is put side by side with the one before.

Code only: no model is asked, and nothing here can change an ad (act.py ends the tests). Reads one
client at a time, under row security, like everything else: what one learned stays theirs.
"""

import json
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text

from core.contract import TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import funnel, optimiser
from products.meta_ads.meta.account import FORM_LEADS, LINK_CLICKS, MESSAGES, counted

Metric = Literal[
    "cost_per_lead",
    "cost_per_qualified",
    "qualified_leads",
    "click_rate",
    "form_rate",
    "qualified_rate",
    "booked_rate",
    "won_rate",
]
# The step of the path that has to settle before a metric can be read again.
SETTLES: dict[Metric, str] = {
    "cost_per_lead": "form",
    "cost_per_qualified": "qualified",
    "qualified_leads": "qualified",
    "click_rate": "click",
    "form_rate": "form",
    "qualified_rate": "qualified",
    "booked_rate": "booked",
    "won_rate": "won",
}
# Each as (what we got, out of what): more is always better. A cost is turned round, so that
# spending with no lead at all still counts.
PARTS: dict[Metric, tuple[str, str]] = {
    "cost_per_lead": ("leads", "spend"),
    "cost_per_qualified": ("qualified", "spend"),
    "qualified_leads": ("qualified", "days"),
    "click_rate": ("clicks", "impressions"),
    "form_rate": ("asked", "clicks"),
    "qualified_rate": ("qualified", "leads"),
    "booked_rate": ("booked", "qualified"),
    "won_rate": ("won", "booked"),
}
DAY = 1_000_000  # a day counts as many small chances, so that leads per day is a share as well
BY_HAND = ("fix_follow_up", "review_sales_calls")  # only the client can do these
# Which other changes make a comparison worthless. How good leads are talked to is not touched by
# budgets or ads.
AFTER_THE_LEAD: tuple[Metric, ...] = ("booked_rate", "won_rate")
MONEY: tuple[Metric, ...] = ("cost_per_lead", "cost_per_qualified", "qualified_leads")
OLDEST = timedelta(days=200)
REMEMBERED = 8

Side = Sequence[tuple[int, int, int]]  # (day, got, of), as funnel has them


# ---- comparing ----


@dataclass(frozen=True)
class Compared:
    before: tuple[int, int]
    after: tuple[int, int]
    change_pct: int | None  # of the metric itself: minus is a fall. None: there is no figure
    errors: float  # how sure, in standard errors. Above 0 is better, below 0 is worse


def compare(metric: Metric, before: Side, after: Side) -> Compared:
    then, now = funnel._sum(before), funnel._sum(after)
    if not then[1] or not now[1]:
        return Compared(then, now, None, 0)
    noise = funnel._noise([before, after])
    was, is_ = then[0] / then[1], now[0] / now[1]
    # The lower side is asked whether it could have come from the higher one by chance.
    (low, high), sign = ((then, now), 1) if is_ > was else ((now, then), -1)
    errors = funnel._errors((low[0] / noise, low[1] / noise), high[0] / high[1], high[1] / noise)
    old, new = (is_, was) if metric.startswith("cost") else (was, is_)
    pct = round(100 * (new / old - 1)) if old and new else None
    return Compared(then, now, pct, sign * max(errors, 0))


Parts = Mapping[tuple[str, date], Mapping[str, int]]  # (ad, day) -> what happened


def series(
    parts: Parts, ads: Collection[str] | None, metric: Metric, first: date, last: date
) -> list[tuple[int, int, int]]:
    """Day by day, for these ads together (None: the whole account). Starts with the first day
    whose spend we have: leads from before that would look free."""
    got, of = PARTS[metric]
    known = [d for (ad, d), p in parts.items() if "spend" in p and (ads is None or ad in ads)]
    first = max(first, min(known, default=last + timedelta(days=1)))
    days = {first + timedelta(days=n): [0, 0] for n in range((last - first).days + 1)}
    for (ad, day), p in parts.items():
        if day in days and (ads is None or ad in ads):
            days[day][0] += p.get(got, 0)
            days[day][1] += p.get(of, 0)
    return [
        (day.toordinal(), g, DAY if of == "days" else o) for day, (g, o) in sorted(days.items())
    ]


async def load(ctx: TenantContext, zone: str, since: date, settle: int) -> Parts:
    """A lead counts as good, booked or won only if that was so within `settle` days. Otherwise
    older leads would look better just for having had more time."""
    parts: dict[tuple[str, date], Counter[str]] = {}
    for r in await ctx.session.execute(
        text(
            "SELECT ad_id, date, spend, impressions, actions FROM insights_daily "
            "WHERE date >= :since"
        ),
        {"since": since},
    ):
        parts[(r.ad_id, r.date)] = Counter(
            spend=r.spend,
            impressions=r.impressions,
            clicks=counted(r.actions, LINK_CLICKS),
            asked=counted(r.actions, FORM_LEADS),
        )
    for r in await ctx.session.execute(
        text(
            "SELECT ad, day, count(*) AS leads, count(*) FILTER (WHERE qualified) AS qualified, "
            "count(*) FILTER (WHERE booked) AS booked, count(*) FILTER (WHERE won) AS won FROM "
            "(SELECT coalesce(l.ad_external_id, '') AS ad, "
            "(l.created_at AT TIME ZONE :z)::date AS day, "
            "coalesce(bool_or(s.stage IN ('qualified', 'booked', 'won')), false) AS qualified, "
            "coalesce(bool_or(s.stage IN ('booked', 'won')), false) AS booked, "
            "coalesce(bool_or(s.stage = 'won'), false) AS won "
            "FROM leads l LEFT JOIN lead_stages s ON s.lead_id = l.id "
            "AND s.created_at < l.created_at + make_interval(days => :settle) "
            "WHERE l.source = 'meta' GROUP BY l.id) x WHERE day >= :since GROUP BY 1, 2"
        ),
        {"z": zone, "since": since, "settle": settle},
    ):
        parts.setdefault((r.ad, r.day), Counter()).update(
            leads=r.leads, qualified=r.qualified, booked=r.booked, won=r.won
        )
    return parts


# ---- a prediction against its result ----

# When it was carried out. Null: it was not, or not all of it, so there is nothing to compare.
# What only the client can do counts from "Good idea"; whether they did it we cannot see.
DONE = (
    f"CASE WHEN r.action IN {BY_HAND} THEN "
    "CASE WHEN r.answer = 'agree' THEN r.answered_at END "
    "WHEN a.id IS NOT NULL THEN a.live_at "
    "ELSE (SELECT CASE WHEN bool_and(c.status = 'applied') THEN max(c.applied_at) END "
    "FROM changes c WHERE c.recommendation_id = r.id) END"
)
CARRIED_OUT = (
    f"SELECT r.id, r.action, r.content, {DONE} AS done_at, d.meta_id AS campaign "
    "FROM recommendations r LEFT JOIN ad_additions a ON a.recommendation_id = r.id "
    "LEFT JOIN desired_objects d ON d.launch_id = a.launch_id AND d.kind = 'campaign' "
    "WHERE r.verdict IS NULL AND r.created_at > :oldest "
    # A test is a better comparison, with its own answer.
    "AND NOT EXISTS (SELECT FROM experiments e WHERE e.recommendation_id = r.id "
    "AND e.status <> 'dropped')"
)


def weeks(check_after: int, settle: int) -> int:
    """How many days to compare: whole weeks, so weekends weigh the same on both sides."""
    return max((check_after - settle) // 7, 1) * 7


def against(metric: str, effect: Mapping[str, Any], change_pct: int | None) -> str | None:
    """The change beside the range that was promised. None: it was about something else."""
    if change_pct is None or effect["metric"] != metric:
        return None
    low, high = effect["low_pct"], effect["high_pct"]
    if low <= change_pct <= high:
        return "as_expected"
    if change_pct * (low + high) <= 0:
        return "opposite"
    return "more" if abs(change_pct) > max(abs(low), abs(high)) else "less"


async def _campaigns(ctx: TenantContext) -> dict[str, str]:
    """Ad -> its campaign, ads that are gone included."""
    rows = await ctx.session.execute(
        text(
            "SELECT meta_id AS ad, campaign_id FROM ad_objects WHERE kind = 'ad' "
            "UNION SELECT DISTINCT ad_id, campaign_id FROM insights_daily"
        )
    )
    return {r.ad: r.campaign_id for r in rows}


async def _something_else(
    ctx: TenantContext,
    own: UUID,
    metric: Metric,
    targets: Collection[str] | None,
    campaigns: Collection[str] | None,
    first: date,
    last: date,
    zone: str,
) -> bool:
    """Did anything else change here in that time? Then nobody can say what did it."""
    if metric in AFTER_THE_LEAD:
        kinds = ["new ads"]
    elif metric in MONEY:
        kinds = ["ad", "budget", "stop", "new ads"]
    else:
        kinds = ["ad", "stop", "new ads"]
    return bool(
        await ctx.session.scalar(
            text(
                "SELECT 1 FROM (SELECT CASE WHEN action->>'name' = 'pause' THEN 'ad' "
                "ELSE 'budget' END AS kind, action->>'target' AS target, applied_at AS at "
                "FROM changes WHERE status = 'applied' AND recommendation_id IS DISTINCT FROM :own "
                "UNION ALL SELECT CASE WHEN before->>'status' IS DISTINCT FROM after->>'status' "
                "THEN 'ad' ELSE 'budget' END, target, created_at FROM audit_log "
                "WHERE action = 'meta.changed' "  # by hand, in Ads Manager
                "UNION ALL SELECT 'ad', target, created_at FROM audit_log "
                "WHERE action = 'reconcile.drift' "  # the same, on what we made
                "UNION ALL SELECT 'new ads', d.meta_id, l.created_at FROM audit_log l "
                "JOIN desired_objects d ON d.launch_id::text = l.target AND d.kind = 'campaign' "
                "WHERE l.action = 'launch.live' "
                "UNION ALL SELECT 'stop', NULL, created_at FROM audit_log "
                "WHERE action IN ('watchdog.paused', 'pause.confirmed') "
                "UNION ALL SELECT 'new ads', d.meta_id, a.live_at FROM ad_additions a "
                "JOIN desired_objects d ON d.launch_id = a.launch_id AND d.kind = 'campaign' "
                "WHERE a.recommendation_id <> :own) x "
                "WHERE kind = ANY(:kinds) AND (at AT TIME ZONE :z)::date BETWEEN :first AND :last "
                "AND (CAST(:everywhere AS boolean) OR target IS NULL OR target = ANY(:targets)) "
                "LIMIT 1"
            ),
            {
                "own": own,
                "kinds": kinds,
                "z": zone,
                "first": first,
                "last": last,
                "everywhere": targets is None,
                "targets": [*(targets or ()), *(campaigns or ())],
            },
        )
    )


async def save(
    ctx: TenantContext, recommendation_id: UUID, verdict: str, result: Mapping[str, Any], day: date
) -> None:
    await ctx.session.execute(
        text(
            "UPDATE recommendations SET verdict = :v, result = CAST(:r AS jsonb), "
            "judged_on = :d WHERE id = :id"
        ),
        {"v": verdict, "r": json.dumps(result), "d": day, "id": recommendation_id},
    )


async def fresh(ctx: TenantContext, now: datetime) -> tuple[date, str] | None:
    """The account's day and time zone, once its figures up to yesterday are in."""
    account = await optimiser.account_row(ctx)
    if account is None or account.read_failed:
        return None
    zone = ZoneInfo(account.timezone)
    today = now.astimezone(zone).date()
    if account.last_synced_at.astimezone(zone).date() < today:
        return None
    return today, account.timezone


async def judge(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    """The same number of days before and after, once the leads of those days have settled."""
    now, lim = now or datetime.now(UTC), funnel.load_limits()
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        if (known := await fresh(ctx, now)) is None:
            return
        today, zone = known
        rows = (await session.execute(text(CARRIED_OUT), {"oldest": now - OLDEST})).all()
        due = []
        for r in rows:
            if r.done_at is None or r.action == "wait":
                continue
            done = r.done_at.astimezone(ZoneInfo(zone)).date()
            if today > done + timedelta(days=r.content["expected_effect"]["check_after_days"]):
                due.append((r, done))
        if not due:
            return
        campaign_of = await _campaigns(ctx)
        for r, done in due:
            effect = r.content["expected_effect"]
            metric: Metric = effect["metric"]
            settle = lim.steps[SETTLES[metric]].settle
            span = timedelta(days=weeks(effect["check_after_days"], settle))
            campaigns: set[str] | None = None
            if r.action not in BY_HAND:
                target = (r.content["target"] or {}).get("id", "")
                campaigns = {b["id"] for b in r.content["budgets"]} or {
                    r.campaign or campaign_of.get(target, target)
                }
            ads = (
                None
                if campaigns is None
                else {ad for ad, its in campaign_of.items() if its in campaigns}
            )
            parts = await load(ctx, zone, done - span, settle)
            day = timedelta(days=1)  # the day itself is part old, part new
            before = series(parts, ads, metric, done - span, done - day)
            after = series(parts, ads, metric, done + day, done + span)
            found = compare(metric, before, after)
            verdict, why = "unclear", None
            if await _something_else(
                ctx, r.id, metric, ads, campaigns, done - span, done + span, zone
            ):
                why = "something_else"
            elif abs(found.errors) >= lim.learn.sure:
                verdict = "better" if found.errors > 0 else "worse"
            else:
                why = "chance"
            result = {
                "metric": metric,
                "before": found.before,
                "after": found.after,
                "days": span.days,
                "change_pct": found.change_pct,
                "expected": against(metric, effect, found.change_pct),
                "why": why,
                "done_on": done.isoformat(),
            }
            await save(ctx, r.id, verdict, result, today)


# ---- a test of new ads beside the old ones ----


def shortest(measure: Metric) -> int:
    """Days before a test may end for its budget: enough of them, with leads that settled."""
    lim = funnel.load_limits()
    return lim.learn.test_min_days + lim.steps[SETTLES[measure]].settle


def decide(
    measure: Metric, old: Side, new: Side, over: bool, lim: funnel.Limits
) -> tuple[Literal["new", "old", "none"], Compared] | None:
    """None: keep going. Looking every day finds a winner by luck sooner or later, so ending
    early takes much more proof than the look at the end."""
    # Only days on which both ran, so that both met the same market.
    both = {d for d, _, of in old if of} & {d for d, _, of in new if of}
    a, b = ([r for r in side if r[0] in both] for side in (old, new))
    found = compare(measure, a, b)
    enough = lim.learn.sure if over else lim.certainty
    if len(both) >= lim.learn.test_min_days and abs(found.errors) >= enough:
        return ("new" if found.errors > 0 else "old"), found
    return ("none", found) if over else None


# ---- what is remembered ----

DID = {
    "pause": "after pausing an ad",
    "scale": "after raising a budget",
    "cut": "after lowering a budget",
    "move_budget": "after moving budget",
    "refresh_creative": "with new ads",
    "change_offer": "with another offer",
    "change_form": "with another form",
    "fix_follow_up": "after advice to answer leads sooner (we cannot see if it was followed)",
    "review_sales_calls": "after advice on sales calls (we cannot see if it was followed)",
}
MEASURED = {
    "cost_per_lead": "cost per lead",
    "cost_per_qualified": "cost per good lead",
    "qualified_leads": "good leads per day",
    "click_rate": "share of people who click",
    "form_rate": "share of clicks that become leads",
    "qualified_rate": "share of leads who are a good fit",
    "booked_rate": "share of good leads who book",
    "won_rate": "share of booked leads who buy",
}


async def record(ctx: TenantContext) -> list[dict[str, Any]]:
    """What worked for this client and what did not, newest first."""
    rows = await ctx.session.execute(
        text(
            "SELECT id, action, verdict, result, judged_on, content->>'summary' AS summary, "
            "content->'expected_effect' AS expected, content ? 'round' AS round "
            "FROM recommendations "
            "WHERE verdict IS NOT NULL ORDER BY judged_on DESC, created_at DESC LIMIT 30"
        )
    )
    return [dict(r._mapping) for r in rows]


def _advice(past: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Without the rounds: one new headline losing says nothing about new ads in general."""
    return [p for p in past if not p.get("round")]


def remembered(past: Iterable[Mapping[str, Any]]) -> dict[str, tuple[str, str]]:
    """id -> (what it is, how it went), as figures the model can cite."""
    found = {}
    for i, p in enumerate(_advice(past)[:REMEMBERED], 1):
        pct = p["result"]["change_pct"]
        moved = "no figure" if pct is None else f"{pct:+d}%"
        shown = "no clear change" if p["verdict"] == "unclear" else f"{moved} ({p['verdict']})"
        found[f"past_{i}"] = f"{MEASURED[p['result']['metric']]} {DID[p['action']]}", shown
    return found


def went_wrong(past: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    """Actions that made things worse here the last time it was clear."""
    last: dict[str, str] = {}
    for p in _advice(past):
        if p["verdict"] != "unclear":
            last.setdefault(p["action"], p["verdict"])
    return frozenset(a for a, v in last.items() if v == "worse")


# ---- the weekly review ----


async def week(ctx: TenantContext, now: datetime) -> dict[str, Any]:
    """The seven days up to yesterday beside the seven before. A lead counts as good or booked in
    both if that was known on the last evening, so the older week gets no head start."""
    account = await optimiser.account_row(ctx)
    zone = account.timezone
    end = now.astimezone(ZoneInfo(zone)).date() - timedelta(days=1)

    async def figures(last: date) -> dict[str, int]:
        days = {"first": last - timedelta(days=6), "last": last, "z": zone}
        spend = await ctx.session.scalar(
            text(
                "SELECT coalesce(sum(spend), 0)::bigint FROM insights_daily "
                "WHERE date BETWEEN :first AND :last"
            ),
            {k: v for k, v in days.items() if k != "z"},
        )
        row = (
            await ctx.session.execute(
                text(
                    "SELECT count(*) AS leads, count(*) FILTER (WHERE qualified) AS qualified, "
                    "count(*) FILTER (WHERE booked) AS booked FROM (SELECT "
                    "bool_or(s.stage IN ('qualified', 'booked', 'won')) AS qualified, "
                    "bool_or(s.stage IN ('booked', 'won')) AS booked FROM leads l "
                    "LEFT JOIN lead_stages s ON s.lead_id = l.id "
                    "AND (s.created_at AT TIME ZONE :z)::date <= :last WHERE l.source = 'meta' "
                    "AND (l.created_at AT TIME ZONE :z)::date BETWEEN :first AND :last "
                    "GROUP BY l.id) x"
                ),
                days,
            )
        ).one()
        actions = await ctx.session.scalars(
            text("SELECT actions FROM insights_daily WHERE date BETWEEN :first AND :last"),
            {k: v for k, v in days.items() if k != "z"},
        )
        messages = sum(counted(a, MESSAGES) for a in actions)
        return {"spend": spend, "messages": messages, **row._mapping}

    first = end - timedelta(days=6)
    happened = await ctx.session.execute(
        text(
            "SELECT * FROM (SELECT c.applied_at AS at, 'change' AS kind, "
            "coalesce(o.name, c.action->>'target') AS name, c.before, "
            "(c.action->>'daily_budget_minor')::bigint AS after, c.summary AS why "
            "FROM changes c LEFT JOIN ad_objects o ON o.meta_id = c.action->>'target' "
            "WHERE c.status = 'applied' "
            "UNION ALL SELECT live_at, 'new_ads', offer, NULL, NULL, NULL FROM ad_additions "
            "UNION ALL SELECT a.created_at, 'by_hand', coalesce(o.name, a.target), "
            "(a.before->>'daily_budget')::bigint, (a.after->>'daily_budget')::bigint, "
            "a.after->>'status' FROM audit_log a LEFT JOIN ad_objects o ON o.meta_id = a.target "
            "WHERE a.action IN ('meta.changed', 'reconcile.drift') "
            "UNION ALL SELECT created_at, 'stopped', NULL, NULL, NULL, NULL FROM audit_log "
            "WHERE action IN ('watchdog.paused', 'pause.confirmed')) x "
            "WHERE (at AT TIME ZONE :z)::date BETWEEN :first AND :last ORDER BY at LIMIT 30"
        ),
        {"z": zone, "first": first, "last": end},
    )
    return {
        "first": first.isoformat(),
        "last": end.isoformat(),
        "now": await figures(end),
        "before": await figures(first - timedelta(days=1)),
        "happened": [{**r._mapping, "at": r.at.isoformat()} for r in happened],
    }


async def tests(ctx: TenantContext) -> list[dict[str, Any]]:
    rows = await ctx.session.execute(
        text(
            "SELECT e.id, e.recommendation_id, e.hypothesis, e.change, e.measure, e.budget, "
            "e.max_days, e.status, e.started_on, e.ended_on, e.winner, e.result, "
            "l.campaign_name AS campaign FROM experiments e JOIN launches l ON l.id = e.launch_id "
            "WHERE e.status <> 'dropped' ORDER BY e.created_at DESC LIMIT 20"
        )
    )
    return [dict(r._mapping) for r in rows]


async def review(ctx: TenantContext) -> dict[str, Any]:
    """What happened, why, and what happens next."""
    looks = await ctx.session.execute(
        text(
            "SELECT id, week, code_cause, cause, content->>'code_why' AS code_why, "
            "content->>'explanation' AS explanation, content->>'currency' AS currency, "
            "content->'week' AS figures FROM diagnoses WHERE content ? 'week' "
            "ORDER BY created_at DESC LIMIT 8"
        )
    )
    found = [dict(r._mapping) for r in looks]
    open_ = await ctx.session.execute(
        text(
            "SELECT r.id, r.content->>'summary' AS summary, a.id IS NOT NULL AS ads_ready "
            "FROM recommendations r LEFT JOIN ad_additions a ON a.recommendation_id = r.id "
            "AND a.status = 'waiting' WHERE a.id IS NOT NULL "
            "OR r.diagnosis_id = :d AND r.acted_at IS NULL AND r.answer IS NULL "
            "ORDER BY r.created_at"
        ),
        {"d": found[0]["id"] if found else None},
    )
    waiting = await ctx.session.execute(
        text(f"{CARRIED_OUT} ORDER BY r.created_at"), {"oldest": datetime.now(UTC) - OLDEST}
    )
    return {
        "weeks": found,
        "open": [dict(r._mapping) for r in open_],
        "checks": [
            {
                "id": r.id,
                "summary": r.content["summary"],
                "on": r.done_at
                + timedelta(days=r.content["expected_effect"]["check_after_days"] + 1),
            }
            for r in waiting
            if r.done_at and r.action != "wait"
        ],
        "tests": await tests(ctx),
        "record": await record(ctx),
    }
