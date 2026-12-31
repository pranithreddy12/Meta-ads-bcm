"""DESIGN.md section 8 as pure functions. Proposes; never writes."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel


class Thresholds(BaseModel):
    dead_ad_t: float
    weak_ad_spend_t: float
    weak_ad_cpl_t: float
    freeze_days: int
    freeze_leads: int
    freeze_max_days: int
    scale_up_below_t: float
    scale_down_above_t: float
    step_pct: int
    fatigue_rise: float
    quality_drop: float
    quality_min_leads: int
    rank_min_qualified: int
    approval_hours: int = 24


def load_thresholds(path: Path = Path("config/optimiser.yaml")) -> Thresholds:
    return Thresholds.model_validate(yaml.safe_load(path.read_text("utf-8")))


@dataclass(frozen=True)
class Window:
    spend: int = 0
    leads: int = 0
    qualified: int = 0
    frequency: float = 0

    @property
    def cpl(self) -> float | None:
        return self.spend / self.leads if self.leads else None


@dataclass(frozen=True)
class Ad:
    id: str
    active: bool
    spend: int
    leads: int
    qualified: int = 0
    undecided: int = 0  # new leads nobody has marked as good or lost yet


@dataclass(frozen=True)
class Campaign:
    id: str
    daily_budget: int | None  # None: budgets sit on ad sets, so no scaling here
    age_days: int
    leads_total: int
    last7: Window = Window()
    previous7: Window = Window()
    ads: Sequence[Ad] = field(default_factory=tuple)


@dataclass(frozen=True)
class Proposal:
    rule: str
    target: str
    action: str | None  # "pause", "set_budget", or None for advice
    reason: str
    inputs: dict[str, Any]
    new_budget: int | None = None


def _money(minor: float) -> str:
    return f"{minor / 100:,.2f}"


def frozen(c: Campaign, th: Thresholds) -> bool:
    return c.age_days < th.freeze_days or (
        c.leads_total < th.freeze_leads and c.age_days < th.freeze_max_days
    )


def quality_fell(c: Campaign, th: Thresholds) -> bool:
    new, old = c.last7, c.previous7
    if min(new.leads, old.leads) < th.quality_min_leads:
        return False
    return new.qualified / new.leads < th.quality_drop * (old.qualified / old.leads)


def propose(c: Campaign, target_cpl: int | None, th: Thresholds) -> list[Proposal]:
    inputs = {**asdict(c), "target_cpl": target_cpl}
    found: list[Proposal] = []

    def add(
        rule: str, target: str, action: str | None, reason: str, budget: int | None = None
    ) -> None:
        found.append(Proposal(rule, target, action, reason, inputs, budget))

    # Stops apply during the learning freeze too.
    if target_cpl is None:
        return found

    remaining = sum(a.active for a in c.ads)
    # With enough qualified leads, ads are ranked by what a qualified one costs.
    qualified = sum(a.qualified for a in c.ads)
    typical = (
        sum(a.spend for a in c.ads) / qualified if qualified >= th.rank_min_qualified else None
    )

    def cost(ad: Ad) -> float:
        per = ad.qualified if typical else ad.leads
        return ad.spend / per if per else float("inf")

    for ad in sorted(c.ads, key=cost, reverse=True):  # the worst first: two ads must stay
        if not ad.active:
            continue
        if ad.leads == 0 and ad.spend >= th.dead_ad_t * target_cpl:
            add("dead_ad", ad.id, "pause", f"Spent {_money(ad.spend)} with no leads.")
            remaining -= 1
            continue
        if ad.spend < th.weak_ad_spend_t * target_cpl or remaining - 1 < 2:
            continue
        if typical and ad.leads >= th.quality_min_leads:
            # Judged as if every undecided lead will turn out good: an ad is not paused only
            # because nobody has got to its leads.
            best = ad.qualified + ad.undecided
            if best and ad.spend / best <= th.weak_ad_cpl_t * typical:
                continue
            why = f"{ad.qualified} of {ad.leads} leads qualified, far fewer than other ads get."
        else:
            if not ad.leads or ad.spend / ad.leads <= th.weak_ad_cpl_t * target_cpl:
                continue
            why = f"Each lead cost {_money(ad.spend / ad.leads)}."
        add("weak_ad", ad.id, "pause", why)
        remaining -= 1

    if frozen(c, th):
        return found
    cpl, before = c.last7.cpl, c.previous7.cpl
    if (
        cpl
        and before
        and cpl > th.fatigue_rise * before
        and (c.last7.frequency > c.previous7.frequency)
    ):
        add(
            "fatigue",
            c.id,
            None,
            "Leads cost more and people are seeing the ads more often: time for new creative.",
        )
    fell = quality_fell(c, th)
    if fell:
        add("quality_guard", c.id, None, "Fewer leads are qualified: tighten the form.")
    if c.daily_budget is None:
        return found
    step = c.daily_budget * th.step_pct // 100
    over = th.scale_down_above_t * target_cpl
    if (cpl and cpl > over) or (not c.last7.leads and c.last7.spend > over):
        add(
            "scale_down",
            c.id,
            "set_budget",
            "Leads cost more than the target.",
            c.daily_budget - step,
        )
    elif cpl and cpl < th.scale_up_below_t * target_cpl and not fell:
        add(
            "scale_up",
            c.id,
            "set_budget",
            f"Leads cost {_money(cpl)}, well under the target.",
            c.daily_budget + step,
        )
    return found
