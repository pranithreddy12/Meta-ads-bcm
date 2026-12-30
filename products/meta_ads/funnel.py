"""Where in the path from seeing an ad to buying are people being lost, and why. Code only: no
model is asked. Reads; never writes. No name, address or answer of a lead comes through here.

ponytail: the whole account is judged at once; split by campaign when clients run several."""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from math import asin, sqrt
from pathlib import Path
from statistics import median
from typing import Literal

import yaml
from pydantic import BaseModel
from sqlalchemy import text

from core import crm
from core.contract import TenantContext

Cause = Literal[
    "ad",
    "audience",
    "offer",
    "form",
    "follow_up",
    "sales_call",
    "tracking",
    "season",
    "none",
    "not_enough_data",
]
# Reasons that are about what was offered, not about who was asked or how.
ABOUT_OFFER = ("price", "competitor")
YEAR = timedelta(days=364)  # the same day of the week
# What people being lost at each step can mean.
POINTS_TO: dict[str, tuple[Cause, ...]] = {
    "click": ("ad", "offer", "season", "audience"),
    "form": ("form", "offer", "season", "audience"),
    "qualified": ("audience", "offer", "follow_up", "form"),
    "booked": ("follow_up", "sales_call", "offer"),
    "won": ("sales_call", "offer", "follow_up"),
}


class Step(BaseModel):
    settle: int
    normal: float


class PlanLimits(BaseModel):
    share_pct: int
    enough_sales: int
    enough_qualified: int


class LearnLimits(BaseModel):
    sure: float
    test_leads: int
    test_days: int
    test_min_days: int


class Limits(BaseModel):
    plan: PlanLimits
    learn: LearnLimits
    steps: dict[str, Step]
    look_back: int
    began: list[int]
    certainty: float
    supported: float
    real_drop: float
    visible_drop: float
    tired_frequency: float
    tired_rise: float
    slow_hours: float
    min_waits: int
    missing_leads: float
    last_year_share: float
    offer_reasons: float
    offer_reasons_normal: float


def load_limits(path: Path = Path("config/growth.yaml")) -> Limits:
    return Limits.model_validate(yaml.safe_load(path.read_text("utf-8")))


@dataclass(frozen=True)
class Day:
    """The account on one day, as Meta tells it."""

    date: date
    spend: int
    impressions: int
    clicks: int
    leads: int
    frequency: float | None = None  # times each person saw an ad in the 7 days up to then


@dataclass(frozen=True)
class Lead:
    """One lead, as our CRM has it."""

    date: date
    hours_to_person: float | None = None  # until a person first moved it on
    qualified: bool = False
    booked: bool = False
    won: bool = False
    lost_reason: str | None = None


@dataclass(frozen=True)
class Rate:
    """One step: (got, of) people went on, in the days since `began` days ago and before that."""

    recent: tuple[int, int]
    before: tuple[int, int]
    began: int | None  # None: it was always so, or nothing fell
    errors: float  # how sure the fall is, in standard errors
    kept: float  # what is left of the usual rate; 0.4 means 60% are being lost
    low: bool
    judged: bool  # enough data to have noticed a large fall


@dataclass(frozen=True)
class Diagnosis:
    cause: Cause
    step: str | None  # where people are lost
    why: str
    rates: dict[str, Rate] = field(default_factory=dict)
    not_judged: tuple[str, ...] = ()


Pair = tuple[float, float]  # (got, of)


def _errors(a: Pair, usual: float, n: float | None = None) -> float:
    """How many standard errors `a` sits below a usual rate, itself measured on n people (none:
    a fixed rate). Arcsine with Anscombe's small-count correction: without it, none out of
    twelve looks like proof."""
    got, of = a
    if of <= 0 or n == 0:
        return 0
    spread = sqrt(1 / (of + 0.5) + (1 / (n + 0.5) if n else 0))
    seen = min((got + 0.375) / (of + 0.75), 1)
    return 2 * (asin(sqrt(min(usual, 1))) - asin(sqrt(seen))) / spread


def _sum(rows: Iterable[tuple[int, int, int]]) -> tuple[int, int]:
    got = of = 0
    for _, g, o in rows:
        got, of = got + g, of + o
    return min(got, of), of


def _noise(parts: Sequence[Sequence[tuple[int, int, int]]]) -> float:
    """How much more the days differ than chance alone would make them: 1 means no more."""
    total, days = 0.0, 0
    for rows in parts:
        got, of = _sum(rows)
        if not 0 < got < of:
            continue
        p = got / of
        mine = [(g - o * p) ** 2 / (o * p * (1 - p)) for _, g, o in rows if o]
        total, days = total + sum(mine), days + len(mine) - 1
    return max(1.0, total / days) if days > 0 else 1.0


def _rate(rows: Sequence[tuple[int, int, int]], normal: float, lim: Limits) -> Rate:
    """`rows`: (days ago, got, of), one a day."""
    best: Rate | None = None
    everyone = _sum(rows)
    judged = False
    for began in lim.began:
        parts = [r for r in rows if r[0] < began], [r for r in rows if r[0] >= began]
        now, then = _sum(parts[0]), _sum(parts[1])
        if not now[1] or not then[0]:
            continue
        noise = _noise(parts)
        a, n = (now[0] / noise, now[1] / noise), then[1] / noise
        usual = then[0] / then[1]
        errors, kept = _errors(a, usual, n), now[0] / now[1] / usual
        judged |= _errors((a[1] * usual * lim.visible_drop, a[1]), usual, n) >= lim.certainty
        low = errors >= lim.certainty and kept <= lim.real_drop
        if best is None or errors > best.errors:
            best = Rate(now, then, began, errors, kept, low, False)
    if everyone[1]:  # bad from the start: nothing better to compare with than what is normal
        noise = _noise([rows])
        a, share = (everyone[0] / noise, everyone[1] / noise), everyone[0] / everyone[1]
        errors, kept = _errors(a, normal), share / normal
        low = errors >= lim.certainty and kept <= lim.real_drop
        if best is None or (low and not best.low):
            best = Rate(everyone, (0, 0), None, errors, kept, low, False)
    if best is None:
        return Rate((0, 0), (0, 0), None, 0, 1, False, False)
    return replace(best, judged=judged or best.low)


def path(
    today: date, days: Sequence[Day], leads: Sequence[Lead], lim: Limits
) -> dict[str, list[tuple[int, int, int]]]:
    """For each step, day by day: (days ago, people who went on, people who could have)."""
    crm_days: dict[int, list[Lead]] = {}
    for x in leads:
        crm_days.setdefault((today - x.date).days, []).append(x)
    ads = [((today - d.date).days, d) for d in days]
    found = {
        "click": [(ago, d.clicks, d.impressions) for ago, d in ads],
        "form": [(ago, d.leads, d.clicks) for ago, d in ads],
        "qualified": [(k, sum(x.qualified for x in v), len(v)) for k, v in crm_days.items()],
        "booked": [
            (k, sum(x.booked for x in v), sum(x.qualified for x in v)) for k, v in crm_days.items()
        ],
        "won": [(k, sum(x.won for x in v), sum(x.booked for x in v)) for k, v in crm_days.items()],
    }
    return {
        k: [r for r in rows if lim.steps[k].settle <= r[0] < lim.look_back]
        for k, rows in found.items()
    }


def _missing(
    today: date, days: Sequence[Day], leads: Sequence[Lead], connected: date, lim: Limits
) -> tuple[int, int] | None:
    """(ours, Meta's) if clearly fewer leads reached us than Meta counted. Today and yesterday
    are left out: Meta's count and ours do not land at the same hour."""
    first, last = max(connected, today - timedelta(days=16)), today - timedelta(days=2)
    theirs = sum(d.leads for d in days if first < d.date <= last)
    ours = sum(first < x.date <= last for x in leads)
    few = theirs > 0 and ours <= lim.missing_leads * theirs
    # At 1 the test has no room, so it is made against a little under everything arriving.
    return (ours, theirs) if few and _errors((ours, theirs), 0.95) >= lim.certainty else None


def _seasonal(days: Sequence[Day], today: date, began: int, lim: Limits) -> bool:
    """Leads per view fell this year, and in the same weeks last year by a comparable share."""

    def fell(end: date) -> tuple[float, float]:
        rows = [((end - d.date).days, d.leads, d.impressions) for d in days]
        parts = (
            [r for r in rows if 0 <= r[0] < began],
            [r for r in rows if began <= r[0] < began + 45],
        )
        (now, seen), (then, seen_then) = _sum(parts[0]), _sum(parts[1])
        if not then or not seen:
            return 0, 0
        noise, usual = _noise(parts), then / seen_then
        sure = _errors((now / noise, seen / noise), usual, seen_then / noise)
        return 1 - now / seen / usual, sure

    (share, _), (last, sure) = fell(today), fell(today - YEAR)
    return last >= lim.last_year_share * share and sure >= lim.supported


def _often(today: date, days: Sequence[Day], began: int) -> tuple[float, float] | None:
    """How often a person sees an ad in a week: (now, before the fall)."""
    known = [((today - d.date).days, d.frequency) for d in days if d.frequency]
    now = [f for ago, f in known if 0 <= ago < 7]
    then = [f for ago, f in known if began <= ago < began + 45]
    return (sum(now) / len(now), sum(then) / len(then)) if now and then else None


def _leaning(rate: Rate, lim: Limits) -> bool:
    """Down, though not by enough to say so without another sign."""
    return rate.errors >= lim.supported and rate.kept < 0.9


def possible(d: Diagnosis, lim: Limits) -> tuple[Cause, ...]:
    """Every cause the figures leave open, code's own answer first. Anything else is a guess."""
    if d.cause == "tracking":  # every figure after it is wrong too
        return ("tracking",)
    found: dict[Cause, None] = {d.cause: None}
    for step, causes in POINTS_TO.items():
        if _leaning(d.rates[step], lim):
            found |= dict.fromkeys(causes)
    if not any(r.low for r in d.rates.values()):
        found[d.cause if d.cause == "not_enough_data" else "none"] = None
    if d.not_judged:
        found["not_enough_data"] = None
    return tuple(found)


def signs(
    today: date, days: Sequence[Day], leads: Sequence[Lead], connected: date, d: Diagnosis
) -> dict[str, tuple[str, str]]:
    """What else there is to judge by, beside the rates: id -> (what it is, the figure)."""
    found: dict[str, tuple[str, str]] = {}
    if often := _often(today, days, d.rates["click"].began or 14):
        found["times_seen"] = "times a person sees an ad in a week, now", f"{often[0]:.1f}"
        found["times_seen_before"] = "times a person saw an ad in a week, before", f"{often[1]:.1f}"
    waits = [
        x.hours_to_person
        for x in leads
        if x.hours_to_person is not None and 0 <= (today - x.date).days < 56
    ]
    if waits:
        found["hours_to_answer"] = (
            "hours a new lead usually waits for a person",
            f"{median(waits):.0f}",
        )
    reasons = Counter(x.lost_reason for x in leads if x.lost_reason and (today - x.date).days < 90)
    if reasons:
        found["lost_reasons"] = (
            "why leads were lost in the last 90 days",
            ", ".join(f"{k} {n}" for k, n in reasons.most_common()),
        )
    first, last = max(connected, today - timedelta(days=16)), today - timedelta(days=2)
    if theirs := sum(x.leads for x in days if first < x.date <= last):
        ours = sum(first < x.date <= last for x in leads)
        found["leads_received"] = (
            "leads that reached us, of those Meta counted, in two weeks",
            f"{ours} of {theirs}",
        )
    return found


def diagnose(
    today: date, days: Sequence[Day], leads: Sequence[Lead], connected: date, lim: Limits
) -> Diagnosis:
    """`connected`: leads from before that day never came to us, so they are not missing."""
    steps = path(today, days, leads, lim)
    found = {k: _rate(rows, lim.steps[k].normal, lim) for k, rows in steps.items()}
    low = {k: r for k, r in found.items() if r.low}
    unseen = tuple(k for k, r in found.items() if not r.judged)

    def answer(cause: Cause, step: str | None, why: str) -> Diagnosis:
        return Diagnosis(cause, step, why, found, unseen)

    def leaning(name: str) -> bool:
        return _leaning(found[name], lim)

    if lost := _missing(today, days, leads, connected, lim):
        return answer(
            "tracking", "form", f"Meta counted {lost[1]} leads and only {lost[0]} reached us."
        )

    # First the faults something other than a rate points to.
    top = {k: found[k] for k in ("click", "form") if k in low}
    for rate in top.values():
        if rate.began and _seasonal(days, today, rate.began, lim):
            return answer(
                "season",
                min(top, key=lambda k: top[k].kept),
                "The same weeks last year fell in the same way.",
            )

    click = found["click"]
    often = _often(today, days, click.began or lim.began[0])
    tired = often and often[0] >= lim.tired_frequency and often[0] >= lim.tired_rise * often[1]
    if tired and leaning("click") and "form" not in low:
        assert often
        return answer(
            "ad",
            "click",
            f"People now see an ad {often[0]:.1f} times a week, up from {often[1]:.1f}, "
            "and click less.",
        )

    reasons = [
        x.lost_reason
        for x in leads
        if x.lost_reason and x.lost_reason != "other" and (today - x.date).days < 90
    ]
    named = sum(r in ABOUT_OFFER for r in reasons)
    # Turned round (the share who named something else), so the same one-sided test serves.
    others = len(reasons) - named, len(reasons)
    if named >= lim.offer_reasons * max(len(reasons), 1) and _errors(
        others, 1 - lim.offer_reasons_normal
    ) >= (lim.supported if low else lim.certainty):
        return answer(
            "offer",
            min(low, key=lambda k: low[k].kept) if low else None,
            f"{named} of {len(reasons)} lost leads named the price or a competitor.",
        )

    # People reached late are lost at either step, so the two are looked at together.
    reached = {k: g for k, g, _ in steps["booked"]}
    both = _rate(
        [(k, reached[k], of) for k, _, of in steps["qualified"] if k in reached],
        lim.steps["qualified"].normal * lim.steps["booked"].normal,
        lim,
    )
    waits = [
        x.hours_to_person
        for x in leads
        if x.hours_to_person is not None and 5 <= (today - x.date).days < (both.began or 56)
    ]
    if len(waits) >= lim.min_waits and median(waits) > lim.slow_hours and not top:
        # Slow answers cost bookings. If only the first step fell, the leads were wrong.
        fits = "qualified" not in low or leaning("booked")
        if both.errors >= lim.supported and both.kept < 0.9 and fits:
            return answer(
                "follow_up",
                "qualified" if "qualified" in low else "booked",
                f"New leads usually wait {median(waits):.0f} hours for a person, and fewer book.",
            )

    if not low:
        if unseen:
            return answer(
                "not_enough_data", None, f"Too few people yet to judge: {', '.join(unseen)}."
            )
        return answer("none", None, "Every step is in its usual range.")

    if len(top) == 2 or (top and leaning("click") and leaning("form")):
        return answer(
            "offer",
            min(top, key=lambda k: top[k].kept),
            "People click less, and fewer of those who click ask for it.",
        )
    worst = min(low, key=lambda k: low[k].kept)
    kept = f"only {low[worst].kept:.0%} of the usual share go on"
    if worst == "click":
        return answer("ad", worst, f"The ads get few clicks: {kept}.")
    if worst == "form":
        return answer("form", worst, f"People click but do not finish the form: {kept}.")
    if worst == "qualified":
        return answer("audience", worst, f"The leads are the wrong people: {kept}.")
    return answer("sales_call", worst, f"Good leads are lost when you talk to them: {kept}.")


async def load(ctx: TenantContext, today: date, zone: str) -> tuple[list[Day], list[Lead], date]:
    """What diagnose() needs, from the synced account and the CRM."""
    days = await ctx.session.execute(
        text(
            "SELECT s.date, s.spend, s.impressions, s.clicks, s.leads, i.frequency "
            "FROM (SELECT date, sum(spend)::bigint AS spend, sum(impressions)::bigint AS "
            "impressions, sum(clicks)::bigint AS clicks, sum(leads)::bigint AS leads "
            "FROM account_spend WHERE impressions IS NOT NULL GROUP BY date) s "
            # Views and people of the ads we have a weekly reach for, over the same ads.
            "LEFT JOIN LATERAL (SELECT (SELECT sum(w.impressions) FROM insights_daily w "
            "WHERE w.date > s.date - 7 AND w.date <= s.date AND w.ad_id IN (SELECT ad_id FROM "
            "insights_daily r WHERE r.date = s.date AND r.reach7 > 0))::float "
            "/ nullif(sum(d.reach7), 0) AS frequency FROM insights_daily d "
            "WHERE d.date = s.date AND d.reach7 > 0) i ON true ORDER BY s.date"
        )
    )
    leads = await ctx.session.execute(
        text(
            "SELECT (l.created_at AT TIME ZONE :z)::date AS date, "
            "extract(epoch FROM min(s.created_at) FILTER (WHERE s.set_by <> ALL(:auto)) "
            "- l.created_at)::float / 3600 AS hours_to_person, "
            "coalesce(bool_or(s.stage IN ('qualified', 'booked', 'won')), false) AS qualified, "
            "coalesce(bool_or(s.stage IN ('booked', 'won')), false) AS booked, "
            "coalesce(bool_or(s.stage = 'won'), false) AS won, "
            "(array_agg(s.reason ORDER BY s.created_at DESC) "
            "FILTER (WHERE s.reason IS NOT NULL))[1] AS lost_reason "
            "FROM leads l LEFT JOIN lead_stages s ON s.lead_id = l.id "
            "WHERE l.source = 'meta' GROUP BY l.id ORDER BY l.created_at"
        ),
        {"z": zone, "auto": list(crm.AUTOMATIC)},
    )
    connected = await ctx.session.scalar(
        text(
            "SELECT (created_at AT TIME ZONE :z)::date FROM connections "
            "WHERE provider = 'meta_business' AND status = 'active'"
        ),
        {"z": zone},
    )
    return (
        [Day(**r._mapping) for r in days],
        [Lead(**r._mapping) for r in leads],
        connected or today,
    )
