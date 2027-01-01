"""Carries out recommendations, on the pretend ad account or a real one switched on for it.

Supervised: the owner's click. Autopilot: by itself, except what needs the client (a new offer or
form, a higher cap) and what we are not sure of. The model's words choose nothing here: code reads
the stored action, checks it again against what is true now, and hands it to what already writes.
Budget changes and pauses go through the change queue. New ads go into an ad set that runs,
through the launcher's own gate, read-back and switch-on. Nobody but a person lets new words out:
autopilot has them written, and then waits for the click.

New ads that run beside the old ones are a test, if the budget can show a difference. What is
compared, for how much money and how long, is fixed before it starts. The side that clearly loses
is paused.

Whether the account may be acted on is asked twice: here, and again just before each write.
"""

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text

from core import ai, alerts, audit, brain, killswitch, niche, policy
from core.contract import ActionKind, ProposedAction, TenantContext
from core.db import Sessions, tenant_session
from core.mandates import Mode
from products.meta_ads import (
    advise,
    changes,
    funnel,
    ingest,
    launch,
    learn,
    optimiser,
    rules,
    sync,
)
from products.meta_ads.meta.client import AccountRestricted, Kind, MetaError, Status

log = logging.getLogger(__name__)

BUDGETS = ("scale", "cut", "move_budget")
NEW_ADS = ("refresh_creative", "change_offer", "change_form")
AUTO = ("pause", *BUDGETS, "refresh_creative")
FRESH = timedelta(days=8)  # an older look is no reason to act
WAIT_FOR_REVIEW = timedelta(days=7)  # for Meta to approve ads that replace others [A]
NEW_BATCH = timedelta(days=14)  # between batches that autopilot asks for
BATCH, MOST_ADS = 4, 10  # new ads at once, and running in one campaign [A]
CHANGES = {"refresh_creative": "message", "change_offer": "offer", "change_form": "form"}
# A test whose ads will never run ends before it began.
NO_TEST = text(
    "UPDATE experiments e SET status = 'dropped' FROM ad_additions a "
    "WHERE a.recommendation_id = e.recommendation_id AND e.status = 'planned' "
    "AND a.status IN ('rejected', 'blocked', 'failed')"
)
OPEN = "('writing', 'waiting', 'approved', 'replacing')"


class Refused(ValueError):
    """Codes, like the policy engine's. The screen has the words."""

    def __init__(self, *reasons: str) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = list(reasons)


async def mode(ctx: TenantContext) -> Mode | None:
    """None: recommendations are only written down. So it is for every real account that was
    not switched on."""
    conn = await ingest.connection(ctx)
    if conn is None or not launch.may_act(conn):
        return None
    found = policy.effective_mode(await policy.load_controls(ctx, "meta_ads", datetime.now(UTC)))
    return None if found == "shadow" else found


# ---- the approval ----


async def start(
    ctx: TenantContext,
    recommendation_id: UUID,
    by: str,
    offer: str | None = None,
    now: datetime | None = None,
    test: bool = False,
) -> None:
    """The owner's click, or autopilot. Refused says why not. LookupError: no such thing."""
    now, auto = now or datetime.now(UTC), by == "autopilot"
    row = (
        await ctx.session.execute(
            text(
                "SELECT r.id, r.action, r.content, r.created_at, r.acted_at, r.diagnosis_id = "
                "(SELECT id FROM diagnoses WHERE content IS NOT NULL ORDER BY created_at DESC "
                "LIMIT 1) AS newest FROM recommendations r WHERE r.id = :id FOR UPDATE"
            ),
            {"id": recommendation_id},
        )
    ).first()
    if row is None:
        raise LookupError
    allowed = await mode(ctx)
    if allowed is None or (auto and allowed != "autopilot"):
        raise Refused("mode:shadow")
    if row.acted_at:
        raise Refused("advice:done")
    if not row.newest or now - row.created_at > FRESH:
        raise Refused("advice:old")
    if auto and row.action not in AUTO:
        raise Refused("advice:needs_client")
    if row.action in ("pause", *BUDGETS):
        await _change(ctx, row, by, now)
    elif row.action in NEW_ADS:
        await _new_ads(ctx, row, by, offer, now, test)
    else:
        raise Refused("advice:by_hand")
    await ctx.session.execute(
        text(
            "UPDATE recommendations SET acted_at = :now, acted_by = :by, stopped = NULL "
            "WHERE id = :id"
        ),
        {"now": now, "by": by, "id": row.id},
    )
    if not auto:
        await advise.answer(ctx, row.id, True, by)
    await audit.record(
        ctx.session,
        ctx.tenant_id,
        by,
        "recommendation.approved",
        str(row.id),
        after={"reasons": f"Approved: {row.content['summary']}"},
    )


async def _queue(
    ctx: TenantContext,
    recommendation_id: UUID,
    action: ProposedAction,
    before: int | None,
    why: str,
    by: str,
    now: datetime,
    needs: UUID | None = None,
) -> UUID:
    account = await optimiser.account_row(ctx)
    auto = by == "autopilot"
    after = {"status": "PAUSED"} if before is None else {"daily_budget": action.daily_budget_minor}
    decision = await ctx.session.scalar(
        text(
            "INSERT INTO decisions (tenant_id, rule, target, day, inputs, before, after, reason, "
            "mandate_version, mode) VALUES (:t, 'recommendation', :target, :day, "
            "CAST(:inputs AS jsonb), CAST(:before AS jsonb), CAST(:after AS jsonb), :why, :v, "
            ":mode) ON CONFLICT (tenant_id, target, rule, day) DO NOTHING RETURNING id"
        ),
        {
            "t": ctx.tenant_id,
            "target": action.target,
            "day": now.astimezone(ZoneInfo(account.timezone)).date(),
            "inputs": json.dumps({"recommendation": str(recommendation_id)}),
            "before": json.dumps({"daily_budget": before} if before else None),
            "after": json.dumps(after),
            "why": why,
            "v": action.mandate_version,
            "mode": await mode(ctx),
        },
    )
    if decision is None:
        raise Refused("step:cooldown")  # one a day for each campaign and ad
    made = await changes.queue(
        ctx,
        decision,
        action,
        before,
        why,
        "autopilot" if auto else "supervised",
        now + timedelta(hours=rules.load_thresholds().approval_hours),
        recommendation_id,
        needs,
    )
    if made is None:
        raise Refused("rules:cut")
    if not auto:
        await changes.answer(ctx, made, True, by)
    return made


async def _change(ctx: TenantContext, row: Any, by: str, now: datetime) -> None:
    case, c = await advise.load(ctx, now), row.content
    places = {p.id: p for p in case.places.values()}
    moves: list[advise.Move] = []
    for b in c["budgets"] or [{"id": c["target"]["id"], "before": None, "after": None}]:
        place = places.get(b["id"])
        if place is None:
            raise Refused("target:gone")
        if b["before"] is not None and place.campaign.daily_budget != b["before"]:
            raise Refused("budget:changed")
        moves.append((place, b["before"], b["after"]))
    # A stop or cut of the rules' own is under way: theirs stands.
    if await ctx.session.scalar(
        text(
            f"SELECT 1 FROM changes WHERE status IN ('pending', 'approved') AND {changes.URGENT} "
            "AND action->>'target' = ANY(:ids) LIMIT 1"
        ),
        {"ids": [place.id for place, _, _ in moves]},
    ):
        raise Refused("rules:cut")
    reasons, _ = advise.weigh(case, case.state, moves)
    if reasons:
        raise Refused(*reasons)
    made = None
    for place, before, after in moves:  # in a move, the cut comes first
        action = advise._action(case, place, after)
        made = await _queue(ctx, row.id, action, before, c["summary"], by, now, needs=made)


# ---- new ads in an ad set that runs ----


async def _newest(ctx: TenantContext, launch_id: UUID) -> tuple[str, list[str]]:
    """The offer that launch's newest ads show, and the questions its newest form asks."""
    offer = await ctx.session.scalar(
        text(
            "SELECT coalesce((SELECT a.offer FROM ad_additions a WHERE a.launch_id = l.id AND "
            "a.status IN ('replacing', 'live') ORDER BY a.created_at DESC LIMIT 1), l.offer) "
            "FROM launches l WHERE l.id = :l"
        ),
        {"l": launch_id},
    )
    asked: Any = await ctx.session.scalar(
        text(
            "SELECT spec->'questions' FROM desired_objects WHERE launch_id = :l "
            "AND kind = 'lead_form' AND meta_id IS NOT NULL ORDER BY seq DESC LIMIT 1"
        ),
        {"l": launch_id},
    )
    return str(offer), [str(q["key"]) for q in asked or []]


async def _running(ctx: TenantContext) -> dict[str, UUID]:
    """Our own live campaigns, by their Meta id."""
    rows = await ctx.session.execute(
        text(
            "SELECT d.meta_id, l.id FROM launches l JOIN desired_objects d ON d.launch_id = l.id "
            "AND d.kind = 'campaign' AND d.meta_id IS NOT NULL WHERE l.status = 'live' "
            "ORDER BY l.created_at DESC"
        )
    )
    return {r.meta_id: r.id for r in rows}


async def _judge(
    ctx: TenantContext, launch_id: UUID, offer: str, creatives: Sequence[str], now: datetime
) -> dict[str, Any]:
    """What an approval of these ads covers, as a launch has it. Refused: it may not go ahead."""
    row = (
        await ctx.session.execute(
            text(
                "SELECT l.campaign_name, l.account_id, l.locations, l.area, o.meta_id, "
                "o.daily_budget "
                "FROM launches l JOIN desired_objects d ON d.launch_id = l.id "
                "AND d.kind = 'campaign' JOIN ad_objects o ON o.meta_id = d.meta_id "
                "WHERE l.id = :l"
            ),
            {"l": launch_id},
        )
    ).one()
    if row.daily_budget is None:
        raise Refused("budget:changed")
    already = await ctx.session.scalars(
        text(
            "SELECT spec->>'creative_id_of' FROM desired_objects WHERE launch_id = :l "
            "AND kind = 'ad' AND NOT spec ? 'dropped' ORDER BY seq"
        ),
        {"l": launch_id},
    )
    state = await optimiser.snapshot(ctx, now)
    covers = {
        "campaign_name": row.campaign_name,
        "account_id": row.account_id,
        "locations": row.locations,
        "area": row.area,
        "offer": offer,
        "mandate_version": state.mandate.version if state.mandate else None,
        "daily_budget": row.daily_budget,
    }
    action = launch.action(covers, [*already, *creatives])
    # Under its own name the campaign's budget would count twice.
    others = {k: v for k, v in (state.committed or {}).items() if k != row.meta_id}
    if state.committed is not None:
        state = replace(state, committed=others)
    if reasons := advise._policy(replace(state, launching=True), action):
        raise Refused(*reasons)
    return {**covers, "approved_hash": policy.action_hash(action)}


def _test(
    case: advise.Case, c: rules.Campaign, change: str
) -> tuple[learn.Metric, int, int] | None:
    """How new ads are compared: by what, for how much and for how long. None: this budget could
    not show even a large difference in time."""
    lim, target = funnel.load_limits().learn, case.k.target_now
    if not target or not c.daily_budget:
        return None
    # ponytail: half the budget is taken to reach the new ads. Meta decides, not us.
    most = c.daily_budget * lim.test_days // 2
    prices: dict[learn.Metric, int] = {
        "cost_per_qualified": round(target * 100 / case.k.target.qualified_pct)
    }
    if change == "message":
        prices["cost_per_lead"] = target
    # Another offer or form changes who asks, so cheap leads alone would prove nothing.
    for measure, price in prices.items():
        if (need := price * lim.test_leads) <= most:
            least = c.daily_budget * learn.shortest(measure) // 2
            return measure, max(need, least), lim.test_days
    return None


async def _new_ads(
    ctx: TenantContext, row: Any, by: str, offer: str | None, now: datetime, test: bool
) -> None:
    case, ours = await advise.load(ctx, now), await _running(ctx)
    asked_for = (row.content["target"] or {}).get("id")
    # ponytail: an offer or form change goes to the campaign that spends most, not to each.
    place = next(
        (
            p
            for p in case.places.values()
            if not p.ad and p.id in ours and asked_for in (None, p.id)
        ),
        None,
    )
    if place is None:
        raise Refused("campaign:not_ours")
    c, launch_id = place.campaign, ours[place.id]
    if rules.frozen(c, rules.load_thresholds()):
        raise Refused("learning")
    if await ctx.session.scalar(
        text(f"SELECT 1 FROM ad_additions WHERE launch_id = :l AND status IN {OPEN}"),
        {"l": launch_id},
    ):
        raise Refused("ads:under_way")
    if place.id in case.testing:
        raise Refused("test:running")
    old = (
        await ctx.session.execute(
            text(
                "SELECT meta_id, spec->>'creative_id_of' AS creative FROM desired_objects "
                "WHERE launch_id = :l AND kind = 'ad' AND meta_id = ANY(:ids) ORDER BY seq"
            ),
            {"l": launch_id, "ids": [a.id for a in c.ads if a.active]},
        )
    ).all()
    offer_now, asks_now = await _newest(ctx, launch_id)
    one: dict[str, str] | None = row.content.get("round")
    if one:  # compared with the one ad it is a copy of
        old = [o for o in old if o.creative == one["of"]]
        if not old:
            raise Refused("target:gone")
    questions: list[dict[str, Any]] | None = None
    if row.action == "change_offer":
        m = case.state.mandate
        if not offer or m is None or offer not in m.offers:
            raise Refused("mandate:offer")  # the client signs for it first
        if offer == offer_now:
            raise Refused("offer:same")
    elif row.action == "change_form":
        facts = await brain.confirmed_facts(ctx)
        pack = await niche.latest(ctx, str(facts.get("niche_pack", "")))
        if pack is None or not old:
            raise Refused("campaign:not_ours")
        questions = [q.model_dump() for q in launch.asked(pack, facts)]
        if [q["key"] for q in questions] == asks_now:
            raise Refused("form:same")
    else:
        if sum(a.active for a in c.ads) + (1 if one else BATCH) > MOST_ADS:
            raise Refused("ads:too_many")
        if by == "autopilot" and await ctx.session.scalar(
            text("SELECT 1 FROM ad_plans WHERE created_at > :since LIMIT 1"),
            {"since": now - NEW_BATCH},
        ):
            raise Refused("ads:recent")
    offer = offer if row.action == "change_offer" else offer_now
    change = CHANGES[row.action]
    how = _test(case, c, change) if old and (test or change == "message") else None
    if test and how is None:
        raise Refused("test:too_small")
    await _judge(ctx, launch_id, str(offer), [], now)  # before anything is paid for

    plan_id = None
    if questions is None:
        plan_id = await ctx.session.scalar(
            text(
                "INSERT INTO ad_plans (tenant_id, ads, brief) "
                "VALUES (:t, :n, CAST(:b AS jsonb)) RETURNING id"
            ),
            {
                "t": ctx.tenant_id,
                "n": 1 if one else BATCH,
                "b": json.dumps(
                    {"offer": offer, "idea": row.content["proposal"]}
                    | ({"round": one} if one else {})
                ),
            },
        )
    made = await ctx.session.scalar(
        text(
            "INSERT INTO ad_additions (tenant_id, recommendation_id, launch_id, plan_id, "
            "requested_by, offer, questions, replaces, status) VALUES (:t, :r, :l, :p, :by, "
            ":offer, CAST(:q AS jsonb), CAST(:old AS jsonb), 'writing') RETURNING id"
        ),
        {
            "t": ctx.tenant_id,
            "r": row.id,
            "l": launch_id,
            "p": plan_id,
            "by": by,
            "offer": offer,
            "q": json.dumps(questions) if questions else None,
            # In a test they stay on, until it is decided.
            "old": json.dumps([] if how or change == "message" else [o.meta_id for o in old]),
        },
    )
    if how:
        idea = row.content["proposal"] or row.content["summary"]
        await ctx.session.execute(
            text(
                "INSERT INTO experiments (tenant_id, recommendation_id, launch_id, hypothesis, "
                "change, measure, old_ads, budget, max_days) VALUES (:t, :r, :l, :h, :c, :m, "
                "CAST(:old AS jsonb), :b, :d)"
            ),
            {
                "t": ctx.tenant_id,
                "r": row.id,
                "l": launch_id,
                "h": f"This brings leads for less than the ads running now: {idea}",
                "c": change,
                "m": how[0],
                "old": json.dumps([o.meta_id for o in old]),
                "b": how[1],
                "d": how[2],
            },
        )
    if questions:  # the same ads with another form: nothing to write, or to look at first
        await _approve(ctx, made, [o.creative for o in old], by, now)


async def _approve(
    ctx: TenantContext, addition_id: UUID, creatives: Sequence[str], by: str, now: datetime
) -> None:
    """Covers exactly these ads, in this campaign, at its budget, for this offer."""
    row = (
        await ctx.session.execute(
            text("SELECT launch_id, offer FROM ad_additions WHERE id = :id"), {"id": addition_id}
        )
    ).one()
    covers = await _judge(ctx, row.launch_id, row.offer, creatives, now)
    await ctx.session.execute(
        text(
            "UPDATE ad_additions SET status = 'approved', creatives = CAST(:c AS jsonb), "
            "mandate_version = :v, daily_budget = :b, approved_hash = :h, approved_by = :by "
            "WHERE id = :id AND status IN ('writing', 'waiting')"  # not wanted any more: no
        ),
        {
            "c": json.dumps([str(x) for x in creatives]),
            "v": covers["mandate_version"],
            "b": covers["daily_budget"],
            "h": covers["approved_hash"],
            "by": by,
            "id": addition_id,
        },
    )


async def _written(ctx: TenantContext, plan_id: UUID) -> list[str]:
    found = await ctx.session.scalars(
        text(
            "SELECT id::text FROM creatives WHERE plan_id = :p AND verdict = 'pass' "
            "ORDER BY created_at, id"
        ),
        {"p": plan_id},
    )
    return list(found)


async def publish(
    ctx: TenantContext, recommendation_id: UUID, user: str, now: datetime | None = None
) -> None:
    """The owner has seen the new ads and says: run them."""
    row = (
        await ctx.session.execute(
            text(
                "SELECT id, plan_id FROM ad_additions WHERE recommendation_id = :r "
                "AND status = 'waiting' FOR UPDATE"
            ),
            {"r": recommendation_id},
        )
    ).first()
    if row is None:
        raise LookupError
    if await mode(ctx) is None:
        raise Refused("mode:shadow")
    ads = await _written(ctx, row.plan_id)
    await _approve(ctx, row.id, ads, user, now or datetime.now(UTC))
    await audit.record(ctx.session, ctx.tenant_id, user, "ads.approved", str(row.id))


async def decline(ctx: TenantContext, recommendation_id: UUID) -> None:
    """New ads that do not run yet are dropped."""
    await ctx.session.execute(
        text(
            "UPDATE ad_additions SET status = 'rejected' "
            "WHERE recommendation_id = :r AND status IN ('writing', 'waiting')"
        ),
        {"r": recommendation_id},
    )
    await ctx.session.execute(NO_TEST)


# ---- rounds: the best ad against a copy with one thing changed ----

PARTS_TRIED = ("opening", "headline")  # a new offer is its own recommendation, with its own test
FAILED_WAIT = timedelta(days=3)  # a round that could not be written is tried again after this
WENT = {"better": "won", "worse": "lost", "unclear": "showed no clear difference"}
BEST_OF = timedelta(days=14)  # the figures a round picks its ad from


async def _best(ctx: TenantContext, launch_id: UUID, since: datetime) -> Any:
    """The running ad whose leads cost least, by our own count of them. None: no leads yet."""
    return (
        await ctx.session.execute(
            text(
                "SELECT d.spec->>'creative_id_of' AS creative, o.name, l.leads "
                "FROM desired_objects d JOIN ad_objects o ON o.meta_id = d.meta_id "
                "AND o.status = 'ACTIVE' AND o.effective_status = 'ACTIVE' "
                "JOIN (SELECT ad_id, sum(spend) AS spend FROM insights_daily "
                "WHERE date >= CAST(:since AS date) GROUP BY ad_id) i ON i.ad_id = d.meta_id "
                "JOIN (SELECT ad_external_id, count(*) AS leads FROM leads "
                "WHERE source = 'meta' AND created_at >= :since GROUP BY 1) l "
                "ON l.ad_external_id = d.meta_id WHERE d.launch_id = :l AND d.kind = 'ad' "
                # A discarded reel is not copied into another ad.
                "AND NOT EXISTS (SELECT 1 FROM creatives c WHERE c.id = "
                "CAST(d.spec->>'creative_id_of' AS uuid) AND c.video_key IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM reels r WHERE r.video_key = c.video_key "
                "AND r.status = 'approved')) "
                "ORDER BY i.spend::numeric / l.leads, o.name LIMIT 1"
            ),
            {"l": launch_id, "since": since},
        )
    ).first()


async def propose(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    """Starts the next round: has the new words written. They run only once the owner says so."""
    now = now or datetime.now(UTC)
    if ai.backend is None:  # nothing could write the new words
        return
    try:
        async with tenant_session(app, tenant_id) as session:
            await _round(TenantContext(tenant_id, session), now)
    except Refused as why:  # nothing was written down; it is looked at again tomorrow
        log.info("no new round for tenant %s: %s", tenant_id, why)


async def round_due(ctx: TenantContext, now: datetime | None = None) -> tuple[Any, ...] | None:
    """(campaign, launch, its best ad, the look it hangs on) when a new round may start."""
    now = now or datetime.now(UTC)
    if await mode(ctx) is None or await killswitch.active(ctx):
        return None
    ours = await _running(ctx)
    seen = await ctx.session.scalar(
        text("SELECT id FROM diagnoses WHERE content IS NOT NULL ORDER BY created_at DESC LIMIT 1")
    )
    if not ours or not seen or await learn.fresh(ctx, now) is None:
        return None
    # One thing at a time: nothing else being written or tested, and two weeks between rounds.
    if await ctx.session.scalar(
        text(
            f"SELECT 1 FROM ad_additions WHERE status IN {OPEN} OR created_at > :retry "
            "OR (created_at > :since AND status <> 'failed') "
            "UNION ALL SELECT 1 FROM experiments WHERE status IN ('planned', 'running') LIMIT 1"
        ),
        {"since": now - NEW_BATCH, "retry": now - FAILED_WAIT},
    ):
        return None
    campaign, launch_id = next(iter(ours.items()))
    ad = await _best(ctx, launch_id, now - BEST_OF)
    if ad is None:
        return None
    return campaign, launch_id, ad, seen


async def _round(ctx: TenantContext, now: datetime) -> None:
    due = await round_due(ctx, now)
    if due is None:
        return
    campaign, launch_id, ad, seen = due
    last = (
        await ctx.session.execute(
            text(
                "SELECT content->'round'->>'field' AS field, verdict FROM recommendations r "
                "WHERE content ? 'round' AND NOT EXISTS (SELECT 1 FROM ad_additions a "
                "WHERE a.recommendation_id = r.id AND a.status = 'failed') "
                "ORDER BY created_at DESC LIMIT 1"
            )
        )
    ).first()
    field = PARTS_TRIED[0]
    why = f"It copies {ad.name}, your ad with the cheapest leads ({ad.leads} in two weeks)."
    if last:
        field = PARTS_TRIED[(PARTS_TRIED.index(last.field) + 1) % len(PARTS_TRIED)]
        if last.verdict:
            why += f" Last round the new {last.field} {WENT[last.verdict]}, so now the {field}."
    content = {
        "round": {"field": field, "of": ad.creative, "why": why},
        "cause": "",
        "target": {"id": campaign, "name": ad.name},
        "budgets": [],
        "stopped_by": [],
        "needs_client": False,
        "summary": f"Try a new {field} on your best ad",
        "proposal": f"The same ad with only its {field} changed.",
        "why": why,
        "evidence": [],
        "findings": {},
        "expected_effect": {
            "metric": "cost_per_lead",
            "low_pct": -20,
            "high_pct": 0,
            "check_after_days": funnel.load_limits().learn.test_days,
        },
        "confidence": "low",
        "risk": "The new words may do worse. The test then pauses them.",
        "undo": "Pause the new ad.",
    }
    row = (
        await ctx.session.execute(
            text(
                "INSERT INTO recommendations (tenant_id, diagnosis_id, action, content) "
                "VALUES (:t, :d, 'refresh_creative', CAST(:c AS jsonb)) RETURNING id, action, "
                "content"
            ),
            {"t": ctx.tenant_id, "d": seen, "c": json.dumps(content)},
        )
    ).one()
    await _new_ads(ctx, row, "rounds", None, now, True)  # Refused undoes the row above
    await ctx.session.execute(
        text("UPDATE recommendations SET acted_at = :now, acted_by = 'rounds' WHERE id = :id"),
        {"now": now, "id": row.id},
    )


# ---- the job ----


async def _by_itself(app: Sessions, tenant_id: UUID, now: datetime) -> None:
    async with tenant_session(app, tenant_id) as session:
        if await mode(TenantContext(tenant_id, session)) != "autopilot":
            return
        found = await session.scalars(
            text(
                "SELECT id FROM recommendations WHERE diagnosis_id = (SELECT id FROM diagnoses "
                "WHERE content IS NOT NULL ORDER BY created_at DESC LIMIT 1) "
                "AND acted_at IS NULL AND stopped IS NULL AND action = ANY(:auto) "
                "AND content->>'confidence' <> 'low' AND allowed IS NOT FALSE "
                "AND answer IS DISTINCT FROM 'disagree' "
                "ORDER BY action NOT IN ('pause', 'cut'), created_at"
            ),
            {"auto": list(AUTO)},
        )
        ids = list(found)
    for one in ids:
        try:
            async with tenant_session(app, tenant_id) as session:
                await start(TenantContext(tenant_id, session), one, "autopilot", now=now)
        except Refused as why:
            async with tenant_session(app, tenant_id) as session:
                await session.execute(
                    text("UPDATE recommendations SET stopped = CAST(:s AS jsonb) WHERE id = :id"),
                    {"s": json.dumps(why.reasons), "id": one},
                )


async def _finish(
    app: Sessions,
    tenant_id: UUID,
    now: datetime,
    addition_id: UUID,
    status: str,
    error: str | None = None,
) -> None:
    async with tenant_session(app, tenant_id) as session:
        done = await session.scalar(
            text(
                "UPDATE ad_additions SET status = :s, error = :e, "
                "live_at = CAST(:at AS timestamptz) "
                "WHERE id = :id AND status <> 'rejected' RETURNING id"
            ),
            {
                "s": status,
                "e": error,
                "at": now if status == "live" else None,
                "id": addition_id,
            },
        )
        if done is None:
            return
        if status in ("blocked", "failed"):  # what was never made must not hold up later ads
            await session.execute(
                text(
                    "UPDATE desired_objects SET spec = spec || '{\"dropped\": true}' "
                    "WHERE spec->>'added_by' = :a AND meta_id IS NULL"
                ),
                {"a": str(addition_id)},
            )
            await session.execute(NO_TEST)
        said = {"live": "Your new ads are running.", "waiting": "Your new ads are ready to see."}
        if status != "replacing":
            await audit.record(
                session,
                tenant_id,
                "launcher",
                f"new_ads.{status}",
                str(addition_id),
                after={"reasons": error or said.get(status, status)},
            )


async def _look_at_written(app: Sessions, tenant_id: UUID, now: datetime) -> None:
    """Whoever asked for them, a person sees them before they run."""
    async with tenant_session(app, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    "SELECT a.id, a.plan_id, a.replaces, p.status, p.error "
                    "FROM ad_additions a JOIN ad_plans p ON p.id = a.plan_id "
                    "WHERE a.status = 'writing' AND p.status IN ('ready', 'failed')"
                )
            )
        ).all()
    for row in rows:
        if row.status == "failed":
            await _finish(app, tenant_id, now, row.id, "failed", row.error)
            continue
        async with tenant_session(app, tenant_id) as session:
            ads = await _written(TenantContext(tenant_id, session), row.plan_id)
        if len(ads) >= max(1, min(2, len(row.replaces))):
            await _finish(app, tenant_id, now, row.id, "waiting")
        else:
            why_not = "too few of the new ads passed our checks"
            await _finish(app, tenant_id, now, row.id, "failed", why_not)


async def _plan(ctx: TenantContext, row: Mapping[str, Any]) -> None:
    """Writes the new form, creatives and ads into the desired state, once."""
    if await ctx.session.scalar(
        text("SELECT 1 FROM desired_objects WHERE spec->>'added_by' = :a LIMIT 1"),
        {"a": str(row["id"])},
    ):
        return  # carry on with it
    objects: list[tuple[Kind, dict[str, Any]]] = []
    if row["questions"]:
        form: Any = await ctx.session.scalar(
            text("SELECT spec FROM desired_objects WHERE launch_id = :l AND seq = 0"),
            {"l": row["launch_id"]},
        )
        objects.append((Kind.LEAD_FORM, {**form, "questions": row["questions"]}))
    for creative in row["creatives"]:
        ad = (
            await ctx.session.execute(
                text("SELECT content, image_key, video_key FROM creatives WHERE id = :id"),
                {"id": creative},
            )
        ).one()
        words = {k: ad.content[k] for k in ("primary_text", "headline", "description")}
        media = {"video_key": ad.video_key} if ad.video_key else {"image_key": ad.image_key}
        objects.append((Kind.CREATIVE, {**words, **media}))
        # Until it is switched on, off is how it should be.
        objects.append((Kind.AD, {"creative_id_of": creative, "status": "PAUSED"}))
    last = await ctx.session.scalar(
        text("SELECT max(seq) FROM desired_objects WHERE launch_id = :l"), {"l": row["launch_id"]}
    )
    for seq, (kind, spec) in enumerate(objects, last + 1):
        await ctx.session.execute(
            text(
                "INSERT INTO desired_objects (tenant_id, launch_id, seq, kind, name, spec) "
                "VALUES (:t, :l, :s, :k, :n, CAST(:spec AS jsonb))"
            ),
            {
                "t": ctx.tenant_id,
                "l": row["launch_id"],
                "s": seq,
                "k": kind.value,
                "n": f"{str(ctx.tenant_id)[:8]}_new_{kind.value}_{uuid4().hex}",
                "spec": json.dumps({**spec, "added_by": str(row["id"])}),
            },
        )


async def _make(
    app: Sessions, tenant_id: UUID, row: Mapping[str, Any], conn: ingest.Connection
) -> None:
    if not launch.may_act(conn):
        raise launch.Blocked("recommendations may not act on this ad account")
    await sync.sync(app, tenant_id)
    async with tenant_session(app, tenant_id) as session:
        found = await session.execute(
            text("SELECT * FROM launches WHERE id = :id"), {"id": row["launch_id"]}
        )
        started = dict(found.one()._mapping)
        await _plan(TenantContext(tenant_id, session), row)
    approved = ("offer", "mandate_version", "daily_budget", "approved_hash")
    client = launch.client_for(conn)
    work = launch.Run(app, tenant_id, {**started, **{k: row[k] for k in approved}}, client)
    await work.load()
    # The client may have stopped the campaign by hand. New ads must not be their surprise.
    campaign = await client.get(Kind.CAMPAIGN, str(work.meta_id(1)))
    if campaign.status is not Status.ACTIVE:
        raise launch.Blocked("the campaign is switched off")
    new = [o for o in work.objects if o["spec"].get("added_by") == str(row["id"])]
    for obj in new:
        await work.ensure(obj)
    await work.verify(new)
    await work.activate(new)
    for obj in new:
        if obj["kind"] == Kind.AD:
            await work.keep(obj, "status", "ACTIVE")


async def _put_live(app: Sessions, tenant_id: UUID, now: datetime) -> None:
    """One addition at a time. It stays 'approved' until it is done, so a crash resumes."""
    async with tenant_session(app, tenant_id) as session:
        found = (
            await session.execute(
                text(
                    "SELECT a.*, l.account_id FROM ad_additions a JOIN launches l "
                    "ON l.id = a.launch_id WHERE a.status = 'approved' AND a.not_before <= :now "
                    "ORDER BY a.created_at LIMIT 1"
                ),
                {"now": now},
            )
        ).first()
        if found is None:
            return
        conn = await ingest.connection(TenantContext(tenant_id, session))
    row = dict(found._mapping)
    account: str = row["account_id"]
    # The launcher's one-writer-per-account lock.
    async with app() as lock, lock.begin():
        if not await lock.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:a, 2))"), {"a": account}
        ):
            return
        status, why = "blocked", None
        try:
            if conn is None or conn.ids.get("ad_account_id") != account:
                raise launch.Blocked("the ad account is no longer connected")
            await _make(app, tenant_id, row, conn)
            status = "replacing" if row["replaces"] else "live"
        except launch.Processing as error:
            if not error.late:
                async with tenant_session(app, tenant_id) as session:
                    await session.execute(
                        text("UPDATE ad_additions SET not_before = :next WHERE id = :id"),
                        {"id": row["id"], "next": now + timedelta(minutes=1)},
                    )
                return
            status, why = "failed", str(error)
        except (launch.Blocked, ingest.NotAllowed) as error:
            why = str(error)
        except launch.Mismatch as error:
            status, why = "failed", str(error)
            await alerts.operator(
                "Read-back mismatch, new ads stopped", f"Tenant {tenant_id}: {error}"
            )
        except AccountRestricted:
            await launch.freeze(app, tenant_id, account)
            why = "the ad account is restricted"
        except (MetaError, httpx.HTTPError) as error:
            if not await launch.failed_write(app, tenant_id, account):
                log.warning("new ads will retry for tenant %s: %s", tenant_id, error)
                async with tenant_session(app, tenant_id) as session:
                    await session.execute(
                        text("UPDATE ad_additions SET not_before = :next WHERE id = :id"),
                        {"id": row["id"], "next": now + timedelta(minutes=1)},
                    )
                return
            status, why = "failed", str(error)
        except Exception:
            log.exception("new ads failed for tenant %s", tenant_id)
            status, why = "failed", "something went wrong on our side"
        await _finish(app, tenant_id, now, row["id"], status, why)


async def _replace(app: Sessions, tenant_id: UUID, now: datetime) -> None:
    """Pause the old ads, but only once enough of the new ones run."""
    async with tenant_session(app, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    "SELECT a.*, l.account_id, a.created_at < :late AS late, "
                    "(SELECT count(*) FROM desired_objects d JOIN ad_objects o "
                    "ON o.meta_id = d.meta_id AND o.effective_status = 'ACTIVE' "
                    "WHERE d.launch_id = a.launch_id AND d.kind = 'ad' "
                    "AND (d.spec->>'added_by' = a.id::text OR d.spec->>'fix_of' IN "  # rewritten
                    "(SELECT meta_id FROM desired_objects WHERE spec->>'added_by' = a.id::text))"
                    ") AS running FROM ad_additions a JOIN launches l ON l.id = a.launch_id "
                    "WHERE a.status = 'replacing'"
                ),
                {"late": now - WAIT_FOR_REVIEW},
            )
        ).all()
    for row in rows:
        if row.running < min(2, len(row.replaces)):
            if row.late:
                why = "Meta did not approve enough of the new ads, so the old ones stay on"
                await _finish(app, tenant_id, now, row.id, "failed", why)
            continue
        try:
            async with tenant_session(app, tenant_id) as session:
                ctx = TenantContext(tenant_id, session)
                still_on = await session.scalars(
                    text(
                        "SELECT meta_id FROM ad_objects WHERE meta_id = ANY(:ids) "
                        "AND status = 'ACTIVE' AND meta_id NOT IN (SELECT action->>'target' "
                        "FROM changes WHERE status IN ('pending', 'approved') "
                        "AND action->>'name' = 'pause')"
                    ),
                    {"ids": row.replaces},
                )
                for ad in list(still_on):
                    action = ProposedAction(
                        name="pause",
                        kind=ActionKind.REDUCE_RISK,
                        target=ad,
                        account_id=row.account_id,
                        mandate_version=row.mandate_version,
                    )
                    why = "Replaced by your new ads."
                    await _queue(
                        ctx, row.recommendation_id, action, None, why, row.approved_by, now
                    )
        except Refused:  # one of them was tried and stopped today already
            continue
        await _finish(app, tenant_id, now, row.id, "live")


# ---- tests ----


async def _with_rewrites(ctx: TenantContext, launch_id: UUID, ads: Sequence[str]) -> list[str]:
    """These ads and those that took the place of a rejected one."""
    more = await ctx.session.scalars(
        text(
            "SELECT meta_id FROM desired_objects WHERE launch_id = :l AND kind = 'ad' "
            "AND meta_id IS NOT NULL AND spec->>'fix_of' = ANY(:ids)"
        ),
        {"l": launch_id, "ids": list(ads)},
    )
    return [*ads, *more]


async def _on(ctx: TenantContext, ads: Sequence[str]) -> tuple[list[str], int]:
    """Those switched on, and how many of them Meta really shows."""
    rows = await ctx.session.execute(
        text(
            "SELECT meta_id, effective_status = 'ACTIVE' AS shown FROM ad_objects "
            "WHERE meta_id = ANY(:ids) AND status = 'ACTIVE' AND effective_status <> 'GONE'"
        ),
        {"ids": list(ads)},
    )
    found = rows.all()
    return [r.meta_id for r in found], sum(r.shown for r in found)


async def _look_at_test(ctx: TenantContext, e: Any, today: date, zone: str, now: datetime) -> None:
    lim = funnel.load_limits()
    if (days := (today - e.started_on).days) < 2:
        return  # no whole day yet, and the new ads may not have been read back
    made = await ctx.session.scalars(
        text(
            "SELECT meta_id FROM desired_objects WHERE launch_id = :l AND kind = 'ad' "
            "AND meta_id IS NOT NULL AND spec->>'added_by' = :a"
        ),
        {"l": e.launch_id, "a": str(e.addition_id)},
    )
    new = await _with_rewrites(ctx, e.launch_id, list(made))
    old = await _with_rewrites(ctx, e.launch_id, e.old_ads)
    first, yesterday = e.started_on + timedelta(days=1), today - timedelta(days=1)

    async def sides(metric: learn.Metric) -> tuple[learn.Side, learn.Side]:
        """Only days whose leads have had time to turn out good."""
        settle = lim.steps[learn.SETTLES[metric]].settle
        parts = await learn.load(ctx, zone, first, settle)
        last = yesterday - timedelta(days=settle)
        return (
            learn.series(parts, old, metric, first, last),
            learn.series(parts, new, metric, first, last),
        )

    spent = funnel._sum(learn.series(
        await learn.load(ctx, zone, first, 0), new, "cost_per_lead", first, yesterday
    ))[1]  # fmt: skip
    (old_on, old_shown), (new_on, new_shown) = await _on(ctx, old), await _on(ctx, new)
    ended = (
        "budget" if spent >= e.budget and days > learn.shortest(e.measure)
        else "days" if days >= e.max_days
        else "one_side" if not old_on or not new_on
        else None
    )  # fmt: skip
    found = learn.decide(e.measure, *await sides(e.measure), ended is not None, lim)
    if found is None:
        return
    winner, seen = found
    if winner != "none" and e.measure == "cost_per_lead":
        # Cheap leads of the wrong kind are no win.
        good = learn.compare("cost_per_qualified", *await sides("cost_per_qualified")).errors
        if (good if winner == "old" else -good) >= lim.supported:
            winner, ended = "none", "quality"
    # Nothing proven: new words may stay beside the old ones, another offer or form may not.
    loses = "old" if winner == "new" else "new" if winner == "old" or e.change != "message" else ""
    off, left = {"old": (old_on, new_shown), "new": (new_on, old_shown), "": ([], 0)}[loses]
    kept_on = bool(off) and left < min(2, len(e.old_ads))
    if not kept_on:
        why = "It did worse than your other ads in the test."
        if winner == "none":
            why = "The test showed no clear difference, so what you had stays."
        account = await optimiser.account_row(ctx)
        waiting = await ctx.session.scalars(
            text(
                "SELECT action->>'target' FROM changes WHERE status IN ('pending', 'approved') "
                "AND action->>'name' = 'pause'"
            )
        )
        for ad in set(off) - set(waiting):
            action = ProposedAction(
                name="pause",
                kind=ActionKind.REDUCE_RISK,
                target=ad,
                account_id=account.external_id,
                mandate_version=e.mandate_version,
            )
            await _queue(ctx, e.recommendation_id, action, None, why, e.approved_by, now)
    result = {
        "metric": e.measure,
        "before": seen.before,
        "after": seen.after,
        "days": days - 1,
        "change_pct": seen.change_pct,
        "expected": learn.against(e.measure, e.effect, seen.change_pct),
        "why": "chance" if winner == "none" and ended != "quality" else ended,
        "spent": spent,
        "paused": loses if off and not kept_on else None,
        "test": True,
    }
    await ctx.session.execute(
        text(
            "UPDATE experiments SET status = 'done', ended_on = :d, winner = :w, "
            "result = CAST(:r AS jsonb) WHERE id = :id"
        ),
        {"d": today, "w": winner, "r": json.dumps(result), "id": e.id},
    )
    verdict = {"new": "better", "old": "worse", "none": "unclear"}[winner]
    await learn.save(ctx, e.recommendation_id, verdict, result, today)
    said = {"new": "The new ads won.", "old": "The old ads won.", "none": "No clear winner."}
    await audit.record(
        ctx.session,
        ctx.tenant_id,
        "launcher",
        "test.done",
        str(e.id),
        after={"reasons": f"Your test has ended. {said[winner]}"},
    )


async def results(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    """Start, look at and end tests, and compare what was done with what it promised."""
    now = now or datetime.now(UTC)
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        account = await optimiser.account_row(ctx)
        if account is None:
            return
        await session.execute(
            text(
                "UPDATE experiments e SET status = 'running', "
                "started_on = (a.live_at AT TIME ZONE :z)::date FROM ad_additions a "
                "WHERE a.recommendation_id = e.recommendation_id AND e.status = 'planned' "
                "AND a.status = 'live'"
            ),
            {"z": account.timezone},
        )
        known = await learn.fresh(ctx, now)
        # Stopped or in shadow, a test waits.
        may = await mode(ctx) is not None and not await killswitch.active(ctx)
        running = (
            await session.execute(
                text(
                    "SELECT e.*, a.id AS addition_id, a.approved_by, a.mandate_version, "
                    "r.content->'expected_effect' AS effect FROM experiments e "
                    "JOIN ad_additions a ON a.recommendation_id = e.recommendation_id "
                    "JOIN recommendations r ON r.id = e.recommendation_id "
                    "WHERE e.status = 'running'"
                )
            )
        ).all()
    for e in running:
        if known is None or not may:
            break
        try:
            async with tenant_session(app, tenant_id) as session:
                await _look_at_test(TenantContext(tenant_id, session), e, *known, now)
        except Refused:  # one of its ads was tried and stopped today already
            continue
    await learn.judge(app, tenant_id, now)


async def run(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    await _by_itself(app, tenant_id, now)
    await _look_at_written(app, tenant_id, now)
    await _put_live(app, tenant_id, now)
    await _replace(app, tenant_id, now)


# ---- the screen ----


async def still_open(ctx: TenantContext) -> list[Any]:
    """What the last check advised that can be carried out, has not been and was not turned
    down: rows of id, summary and confidence."""
    rows = await ctx.session.execute(
        text(
            "SELECT id, coalesce(content->>'summary', action) AS summary, "
            "content->>'confidence' AS confidence FROM recommendations "
            "WHERE acted_at IS NULL AND answer IS DISTINCT FROM 'disagree' "
            "AND allowed IS NOT FALSE AND action = ANY(:can) "
            "AND diagnosis_id = (SELECT id FROM diagnoses WHERE status = 'ready' "
            "ORDER BY created_at DESC LIMIT 1) ORDER BY created_at, id"
        ),
        {"can": [*AUTO, *NEW_ADS]},
    )
    return list(rows)


async def waiting_ads(ctx: TenantContext) -> list[UUID]:
    """The advice whose new ads are written and not yet let out."""
    found = await ctx.session.scalars(
        text("SELECT recommendation_id FROM ad_additions WHERE status = 'waiting'")
    )
    return list(found)


async def shown(ctx: TenantContext) -> dict[str, Any]:
    """What became of each recommendation, and what the client can choose from."""
    allowed = await mode(ctx)
    conn = await ingest.connection(ctx)
    real = bool(allowed and conn and not launch.simulated(conn))
    done: dict[str, dict[str, Any]] = {}
    for r in await ctx.session.execute(
        text(
            "SELECT id::text AS id, acted_by, stopped FROM recommendations "
            "WHERE acted_at IS NOT NULL OR stopped IS NOT NULL ORDER BY created_at DESC LIMIT 30"
        )
    ):
        done[r.id] = {
            "by": r.acted_by,
            "stopped": r.stopped,
            "changes": [],
            "new_ads": None,
            "test": None,
        }
    for c in await ctx.session.execute(
        text(
            "SELECT c.recommendation_id::text AS r, c.status, c.error, c.before, "
            "(c.action->>'daily_budget_minor')::bigint AS after, "
            "coalesce(o.name, c.action->>'target') AS name FROM changes c "
            "LEFT JOIN ad_objects o ON o.meta_id = c.action->>'target' "
            "WHERE c.recommendation_id IS NOT NULL ORDER BY c.created_at, c.needs NULLS FIRST"
        )
    ):
        if c.r in done:
            done[c.r]["changes"].append({k: v for k, v in c._mapping.items() if k != "r"})
    for a in await ctx.session.execute(
        text(
            "SELECT a.recommendation_id::text AS r, a.status, a.error, a.offer, a.questions, "
            "jsonb_array_length(a.replaces) AS replaces, coalesce((SELECT jsonb_agg("
            "jsonb_build_object('id', c.id, 'content', c.content) ORDER BY c.created_at, c.id) "
            "FROM creatives c WHERE c.plan_id = a.plan_id AND c.verdict = 'pass'), '[]') AS ads "
            "FROM ad_additions a"
        )
    ):
        if a.r in done:
            done[a.r]["new_ads"] = {k: v for k, v in a._mapping.items() if k != "r"}
    for test in await learn.tests(ctx):
        if (key := str(test["recommendation_id"])) in done:
            done[key]["test"] = test
    offers: list[str] = []
    if allowed and (ours := await _running(ctx)):
        # ponytail: judged by the newest campaign; start() checks the one it goes to.
        now_shown, _ = await _newest(ctx, next(iter(ours.values())))
        signed = await policy.load_controls(ctx, "meta_ads", datetime.now(UTC))
        offers = [o for o in (signed.mandate.offers if signed.mandate else []) if o != now_shown]
    return {"mode": allowed, "real": real, "done": done, "offers": offers}
