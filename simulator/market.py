"""How Meta spends money, as its own model with its own ledger.

It imports nothing from core, apps or the optimiser, so it cannot inherit the cap check's
arithmetic (tests/test_boundaries.py holds that). What was really spent is in `truth`; what
the product is told can arrive late. DAY and WEEK are Meta's published allowances, typed here
again on purpose; a hostile market ignores them."""

import random
from dataclasses import dataclass
from datetime import date, timedelta

from products.meta_ads.meta.account import AdObject, Insight
from simulator.account import SimulatedAccount

DAY, WEEK = 1.75, 7  # up to 75% over a daily budget; 7 x the budget from Sunday to Saturday


@dataclass(frozen=True)
class Weather:
    overspend: float = DAY  # the most one day really spends, as a multiple of the budget
    weekly: float | None = WEEK
    report_lag_days: int = 0  # today's and recent spend not yet visible
    enforce_spend_cap: bool = True


class Market:
    def __init__(self, account: SimulatedAccount, weather: Weather, seed: int, pattern: str):
        self.account, self.weather, self.pattern = account, weather, pattern
        self.random = random.Random(seed)
        self.truth: dict[tuple[str, date], int] = {}  # campaign, day -> really spent
        self.ads: dict[tuple[str, str, date], int] = {}  # campaign, ad, day
        self.wanted: dict[tuple[str, date], float] = {}

    def spent(self, since: date, until: date) -> int:
        return sum(v for (_, d), v in self.truth.items() if since <= d <= until)

    def running(self) -> list[tuple[AdObject, list[AdObject]]]:
        things = self.account.things.values()
        ads = [
            a
            for a in things
            if a.kind == "ad" and a.status == "ACTIVE" and a.effective_status != "DISAPPROVED"
        ]
        return [
            (c, mine)
            for c in things
            if c.kind == "campaign"
            and c.status == "ACTIVE"
            and (mine := [a for a in ads if a.campaign_id == c.id])
        ]

    def _appetite(self, day: date) -> float:
        """How much of a budget Meta wants to spend that day."""
        top = self.weather.overspend
        if self.pattern == "late":  # nothing early in the week, everything after
            return 0.0 if day.weekday() in (6, 0, 1) else top
        if self.pattern == "early":
            return top
        return self.random.uniform(0.6, top)

    def deliver(self, day: date, part: float, spend_caps: dict[str, int]) -> dict[str, int]:
        """Spend `part` of one day. Returns what each ad spent in it."""
        done: dict[str, int] = {}
        for campaign, ads in self.running():
            if campaign.daily_budget is None:
                continue
            key = (campaign.id, day)
            budget = campaign.daily_budget
            want = self.wanted.setdefault(key, self._appetite(day))
            spend = int(budget * want * part)
            spend = min(spend, int(budget * self.weather.overspend) - self.truth.get(key, 0))
            if self.weather.weekly is not None:
                sunday = day - timedelta(days=(day.weekday() + 1) % 7)
                used = sum(
                    v for (c, d), v in self.truth.items() if c == campaign.id and sunday <= d <= day
                )
                spend = min(spend, int(budget * self.weather.weekly) - used)
            limit = spend_caps.get(campaign.id)
            if limit is not None and self.weather.enforce_spend_cap:  # for the life of the campaign
                spend = min(
                    spend, limit - sum(v for (c, _), v in self.truth.items() if c == campaign.id)
                )
            share = max(spend, 0) // len(ads)
            for ad in ads:
                done[ad.id] = share
                spot = (campaign.id, ad.id, day)
                self.ads[spot] = self.ads.get(spot, 0) + share
            self.truth[key] = self.truth.get(key, 0) + share * len(ads)
        return done

    def report(self, today: date) -> None:
        """What the product can see now."""
        newest = today - timedelta(days=self.weather.report_lag_days)
        total: dict[str, int] = {}
        for (campaign, _, day), spend in self.ads.items():
            if day <= newest:
                total[campaign] = total.get(campaign, 0) + spend
        self.account.lifetime = total
        self.account.rows = [
            Insight(ad, campaign, day, spend, spend // 2)
            for (campaign, ad, day), spend in self.ads.items()
            if day <= newest and day > today - timedelta(days=45)
        ]
