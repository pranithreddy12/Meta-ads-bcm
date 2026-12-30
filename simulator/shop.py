"""What one simulated client's ads are really worth, for comparing budget decisions.

Two things a lead count does not show are built in: ads wear out as the same people see them
again, and cheap leads can be poor ones. A larger budget also buys dearer views. It shares no code
with the rules or the diagnosis. Every number here is an assumption, not a measurement."""

import random
from collections import defaultdict
from dataclasses import dataclass, field
from math import exp

# What people do with a lead, and after how many hours: stage, reason.
Step = tuple[float, str, str | None]


@dataclass
class Ad:
    campaign: str
    click: float
    form: float
    good: float
    wears: float  # share of its clicks lost once everybody has seen it
    crowd: float  # views until then
    views: float = 0

    @property
    def worn(self) -> float:
        return min(1.0, self.views / self.crowd)

    def good_per_view(self) -> float:
        return self.click * (1 - self.wears * self.worn) * self.form * self.good


@dataclass(frozen=True)
class Sold:
    """One ad on one day, as Meta and the client's team would see it."""

    ad: str
    campaign: str
    spend: int
    views: int
    clicks: int
    frequency: float
    leads: list[list[Step]]


@dataclass
class Shop:
    """The same `n` is the same client, whatever is decided about its budgets."""

    n: int
    usual: int  # what a campaign spends a day at the start, in minor units
    target: int  # the price per lead its rules aim at
    ads: dict[str, Ad] = field(default_factory=dict)
    spent: float = 0
    good: float = 0  # good leads to be expected from what was bought, so luck plays no part

    def __post_init__(self) -> None:
        r = random.Random(f"shop:{self.n}")
        self.per_view = r.uniform(1.8, 3.2)
        # Fresh ads cost about the target. One far over it is cut to nothing whoever decides.
        self.form = r.uniform(0.08, 0.12)
        self.click = self.per_view / self.form / (self.target * r.uniform(0.65, 1.15))
        self.good_share = r.uniform(0.35, 0.55)
        self.places: dict[str, tuple[float, float]] = {}

    def add(self, campaign: str, ad: str) -> None:
        """In the order they were made, so that both runs of a client get the same ads."""
        if campaign not in self.places:
            r = random.Random(f"shop:{self.n}:campaign:{len(self.places)}")
            self.places[campaign] = r.lognormvariate(0, 0.25), r.uniform(0.55, 1.35)
        if ad not in self.ads:
            r = random.Random(f"shop:{self.n}:ad:{len(self.ads)}")
            clicks, good = self.places[campaign]
            self.ads[ad] = Ad(
                campaign,
                self.click * clicks * r.lognormvariate(0, 0.3),
                self.form * r.uniform(0.8, 1.2),
                min(0.9, self.good_share * good * r.uniform(0.75, 1.25)),
                r.uniform(0.1, 0.65),
                self.usual / 4 / self.per_view * r.uniform(50, 220),
            )

    def price(self, campaign: str, budget: float) -> float:
        """What a view costs when the campaign spends this much a day."""
        return self.per_view * float((max(budget, 1) / self.usual) ** 0.3)

    def cost_per_good(self, ad: str, budget: float) -> float:
        """The truth no adviser is told: what one more good lead from this ad costs today."""
        a = self.ads[ad]
        return self.price(a.campaign, budget) / a.good_per_view()

    def day(self, number: int, spent: dict[str, int]) -> list[Sold]:
        total: dict[str, int] = defaultdict(int)
        for ad, spend in spent.items():
            total[self.ads[ad].campaign] += spend
        found = []
        for ad, spend in spent.items():
            a = self.ads[ad]
            views = spend / self.price(a.campaign, total[a.campaign])
            self.spent += spend
            self.good += views * a.good_per_view()
            r = random.Random(f"shop:{self.n}:{list(self.ads).index(ad)}:{number}")
            noise = exp(r.gauss(0, 0.12))
            click = a.click * (1 - a.wears * a.worn) * noise
            clicks = sum(r.random() < click for _ in range(int(views)))
            asked = sum(r.random() < a.form for _ in range(clicks))
            a.views += views
            found.append(
                Sold(ad, a.campaign, spend, int(views), clicks, round(1.2 + 1.7 * a.worn, 2),
                     [self._lead(r, a.good) for _ in range(asked)])
            )  # fmt: skip
        return found

    def _lead(self, r: random.Random, good: float) -> list[Step]:
        if r.random() < 0.12:  # nobody ever updates it
            return []
        at = r.uniform(1, 10)
        steps: list[Step] = [(at, "contacted", None)]
        if r.random() >= good:
            why = r.choice(("timing", "no_reply", "not_a_fit", "other"))
            return [*steps, (at + r.uniform(12, 90), "lost", why)]
        steps.append((at := at + r.uniform(4, 60), "qualified", None))
        if r.random() < 0.6:
            steps.append((at := at + r.uniform(12, 150), "booked", None))
            if r.random() < 0.35:
                steps.append((at + r.uniform(100, 400), "won", None))
        return steps
