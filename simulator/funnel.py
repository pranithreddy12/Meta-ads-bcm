"""Accounts with one known fault, to test the diagnosis against.

Its own model of how people click, ask, get called and buy. From the product it takes only the
two plain records it fills in, so it cannot lean on the diagnosis's thresholds
(tests/test_boundaries.py holds that). Every number here is an assumption, not a measurement."""

import random
from dataclasses import dataclass
from datetime import date, timedelta
from math import exp, log, sin

from products.meta_ads.funnel import Day, Lead

TODAY = date(2027, 3, 15)
DAYS = 150
# The fault, and the answer a good marketer would give.
CASES = {
    "tired_creative": "ad",
    "bad_form": "form",
    "slow_follow_up": "follow_up",
    "weak_offer": "offer",
    "broken_tracking": "tracking",
    "seasonal_dip": "season",
    "too_little_data": "not_enough_data",
    # Not asked for, but the diagnosis can answer them, so they are tested too.
    "wrong_audience": "audience",
    "weak_sales_call": "sales_call",
    "healthy": "none",
}


@dataclass(frozen=True)
class Account:
    case: str
    answer: str
    today: date
    connected: date
    days: list[Day]
    leads: list[Lead]
    daily_budget: int


def _count(r: random.Random, n: int, p: float) -> int:
    """Binomial, by its normal shape when large."""
    p = min(max(p, 0), 1)
    if n < 60:
        return sum(r.random() < p for _ in range(n))
    return min(n, max(0, round(r.gauss(n * p, (n * p * (1 - p)) ** 0.5))))


def account(case: str, seed: int) -> Account:
    r = random.Random(f"{case}:{seed}")
    small = case == "too_little_data"
    budget = int(exp(r.uniform(log(300), log(1000)) if small else r.uniform(log(5000), log(30000))))
    age = r.randint(4, 20) if small and r.random() < 0.5 else DAYS
    per_view = r.uniform(1.5, 4.0)  # minor units
    click, form = r.uniform(0.007, 0.017), r.uniform(0.065, 0.14)
    good, book, win = r.uniform(0.33, 0.6), r.uniform(0.45, 0.75), r.uniform(0.2, 0.45)
    wait = exp(r.uniform(log(0.5), log(14)))  # hours, the usual one
    seen = r.uniform(1.2, 2.0)
    drift = r.uniform(0.95, 1.3)  # healthy accounts see frequency creep up as well
    untouched = r.uniform(0.05, 0.3)  # leads nobody ever updates
    # Some teams answer at once but only update the CRM now and then. That looks slow and is not.
    marked_late = r.uniform(24, 110) if r.random() < 0.12 else 0
    explains = r.uniform(0.3, 0.8)  # how often a lost lead gets a reason
    # Weak offers, bad forms, slow teams and poor targeting are often there from the first day.
    from_start = case not in ("tired_creative", "broken_tracking", "seasonal_dip")
    from_start = from_start and r.random() < 0.5
    onset = 10_000 if from_start else r.randint(20, 60)
    if case == "seasonal_dip":
        onset = r.randint(12, 35)
    if case == "broken_tracking":
        onset = r.randint(7, 40)
    # A year of history, unless the account is new. A seasonal fall cannot be known without it.
    past = case == "seasonal_dip" or (not small and r.random() < 0.7)

    # How strong the fault is.
    f = {
        k: r.uniform(*v)
        for k, v in {
            "tired": (0.4, 0.65),
            "tired_seen": (1.8, 2.8),
            "form": (0.3, 0.55),
            "slow_good": (0.6, 0.85),
            "slow_book": (0.35, 0.6),
            "slow_wait": (40, 120),
            "offer_click": (0.6, 0.85),
            "offer_form": (0.5, 0.75),
            "offer_book": (0.7, 0.9),
            "offer_win": (0.4, 0.7),
            "arrive": (0.0, 0.55),
            "season_click": (0.65, 0.85),
            "season_form": (0.6, 0.85),
            "season_cost": (1.05, 1.4),
            "audience": (0.25, 0.5),
            "call": (0.15, 0.4),
        }.items()
    }
    same_again = r.uniform(0.8, 1.2)  # last year's season was a little different
    wave = r.uniform(0, 6)

    days: list[Day] = []
    leads: list[Lead] = []

    def one_day(ago: int, last_year: bool) -> None:
        day = TODAY - timedelta(days=ago + (364 if last_year else 0))
        on = ago < onset and (not last_year or case == "seasonal_dip")
        c, q, cost, often = click, form, per_view, seen
        g, b, w, hours, arrive = good, book, win, wait, 1.0
        often *= 1 + (drift - 1) * (DAYS - ago) / DAYS
        c *= 1 + 0.06 * sin(ago / 9 + wave)  # slow movements nobody caused
        if on and case == "tired_creative":  # wears out over about three weeks
            worn = min(1, (onset - ago) / 21)
            c *= 1 - (1 - f["tired"]) * worn
            often *= 1 + (f["tired_seen"] - 1) * worn
        elif on and case == "bad_form":
            q *= f["form"]
        elif on and case == "slow_follow_up":
            hours, g, b = f["slow_wait"], g * f["slow_good"], b * f["slow_book"]
        elif on and case == "weak_offer":
            c, q = c * f["offer_click"], q * f["offer_form"]
            b, w = b * f["offer_book"], w * f["offer_win"]
        elif on and case == "broken_tracking":
            arrive = f["arrive"]
        elif on and case == "seasonal_dip":
            again = same_again if last_year else 1
            c *= 1 - (1 - f["season_click"]) * again
            q *= 1 - (1 - f["season_form"]) * again
            cost *= f["season_cost"]
        elif on and case == "wrong_audience":
            g *= f["audience"]
        elif on and case == "weak_sales_call":
            w *= f["call"]

        spend = int(budget * r.uniform(0.75, 1.2))
        views = int(spend / (cost * exp(r.gauss(0, 0.12))))
        clicks = _count(r, views, c * exp(r.gauss(0, 0.12)))
        asked = _count(r, clicks, q * exp(r.gauss(0, 0.12)))
        # Weekly reach is only kept from the day we connected.
        frequency = None if last_year else round(often * exp(r.gauss(0, 0.05)), 2)
        days.append(Day(day, spend, views, clicks, asked, frequency))
        if last_year:
            return
        for _ in range(asked):
            if r.random() >= arrive:
                continue
            if r.random() < untouched:
                leads.append(Lead(day))
                continue
            first = hours * exp(r.gauss(0, 0.8)) + marked_late * r.random() * 2
            # What has not happened yet cannot be in the CRM.
            is_good = r.random() < g and first / 24 + r.uniform(0, 3) <= ago
            booked = is_good and r.random() < b and first / 24 + r.uniform(1, 8) <= ago
            won = booked and r.random() < w and first / 24 + r.uniform(5, 24) <= ago
            waited = first if first <= ago * 24 else None
            reason = None
            if waited is not None and not won and ago > 10 and r.random() < explains:
                chances = {
                    "price": 2,
                    "competitor": 1,
                    "timing": 3,
                    "no_reply": 3,
                    "not_a_fit": 3,
                    "other": 2,
                }
                if on and case == "weak_offer":
                    chances |= {"price": 9, "competitor": 5}
                if on and case == "wrong_audience":
                    chances["not_a_fit"] = 12
                if on and case == "slow_follow_up":
                    chances |= {"no_reply": 9, "competitor": 3}
                reason = r.choices(list(chances), list(chances.values()))[0]
            leads.append(Lead(day, waited, is_good, booked, won, reason))

    if past:
        for ago in range(80, -1, -1):
            one_day(ago, last_year=True)
    for ago in range(age - 1, -1, -1):
        one_day(ago, last_year=False)
    connected = TODAY - timedelta(days=age)
    return Account(case, CASES[case], TODAY, connected, days, leads, budget)
