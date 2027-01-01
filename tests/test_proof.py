"""Step 8, the proof report: the accounts, the clients, and the questions.

In the normal suite every adviser is made up and only a few accounts are used. A real run:

    PROOF_ADVISER=code|best|random|good|bad|rules   made-up advisers, free
    PROOF_ADVISER=model PROOF_MAX_USD=30            asks Claude and costs money
    PROOF_PART=2/8                                  a part of the accounts or clients

    uv run pytest tests/test_proof.py -k "each_account or each_client"
    uv run python -m simulator.proof model
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

import json
import os
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

import anthropic
import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import text

from core import ai, tenancy
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import act, advise, changes, funnel, optimiser, sync
from products.meta_ads.meta.account import AdObject, Insight
from simulator import proof, score
from simulator.funnel import CASES, Account, account
from simulator.market import Weather
from simulator.shop import Shop, Sold
from tests import test_simulation
from tests.test_ads import World, today, world  # noqa: F401 - fixture
from tests.test_growth import LIMITS, load, pour
from tests.test_launch import World as Launching
from tests.test_simulation import SYDNEY, Client, quiet  # noqa: F401 - fixture

ASK = ai.ask  # the simulation's fixture replaces it
ADVISER = os.environ.get("PROOF_ADVISER", "")
REAL = ADVISER == "model"
BUSINESS = {
    "offer": "Rosters and care notes in one place, with a free demo",
    "audience": "Managers of small aged care and disability support providers",
    "locations": ["AU"],
    "niche_pack": "care_software_au",
}


def part[T](everything: list[T], few: list[T]) -> list[T]:
    if not ADVISER:
        return few
    mine, of = (int(x) for x in os.environ.get("PROOF_PART", "1/1").split("/"))
    return everything[mine - 1 :: of]


ACCOUNTS = [
    (case, seed)
    for seed in proof.HEALTHY
    for case in (*proof.FAULTS, "healthy")
    if case == "healthy" or seed in proof.SEEDS
]


@pytest.fixture
def book(tmp_path: Path) -> proof.Book:
    if ADVISER:
        return proof.Book(most_usd=float(os.environ["PROOF_MAX_USD"]) if REAL else 0)
    return proof.Book(tmp_path / "proof.db")


def model(book: proof.Book) -> ai.Backend:
    return proof.only_open(proof.paid(book, ai.claude))


# ---- what is asked and paid ----


class Word(BaseModel):
    said: str


async def test_a_question_is_paid_for_once_and_the_limit_stops_everything(tmp_path: Path) -> None:
    config, calls = ai.load_config(), []

    async def answers(
        config: ai.Config, system: str, user: str, schema: type[BaseModel]
    ) -> ai.Reply:
        calls.append(user)
        if user == "refused":
            raise anthropic.APIStatusError(
                "no", response=httpx.Response(529, request=httpx.Request("POST", "x:")), body=None
            )
        if user == "lost":
            raise anthropic.APIConnectionError(request=httpx.Request("POST", "x:"))
        return ai.Reply(Word(said=user), config.model, 1000, 1000)

    path = tmp_path / "proof.db"
    ask = proof.paid(proof.Book(path, most_usd=1), answers)
    assert (await ask(config, "s", "a", Word)).data == Word(said="a")
    again = await proof.paid(proof.Book(path, most_usd=0), answers)(config, "s", "a", Word)
    assert again.data == Word(said="a") and calls == ["a"]  # kept: free even with no money left
    book = proof.Book(path, most_usd=1)
    assert book.spent() == 1000 * 4 + 1000 * 20

    with pytest.raises(proof.Stop):
        await ask(config, "s", "refused", Word)
    assert book.spent() == 24_000
    with pytest.raises(proof.Stop):  # it may have been billed, so it counts at its worst
        await ask(config, "s", "lost", Word)
    assert book.spent() > 24_000 + config.max_tokens * 20

    with pytest.raises(proof.Stop):
        for n in range(99):
            await ask(config, "s", f"{n}", Word)
    dearest = max(out for _, out in config.prices.values())
    # It stops only when one more worst case (and a few letters in) would not fit.
    assert 1e6 - config.max_tokens * dearest - 1000 < book.spent() <= 1e6
    assert proof.Book(path, most_usd=500).most == 30e6
    assert not issubclass(proof.Stop, Exception)


def test_the_report_can_pass_and_fail(tmp_path: Path) -> None:
    book = proof.Book(tmp_path / "proof.db")
    for who in ("right", "guess"):
        for case in (*proof.FAULTS, "healthy"):
            for n in range(10):
                code = CASES[case] if n % 5 else "weak_offer"
                said = CASES[case] if who == "right" else ["weak_offer", "bad_form"][n % 2]
                book.keep("cause", who, f"{case}:{n}", {
                    "case": case, "truth": CASES[case], "code": code, "said": said,
                    "possible": [CASES[case]], "error": None, "explanation": "x"})  # fmt: skip
        for n in range(10):
            good = 100 + n % 3 if who == "right" else 70 + n % 3
            row = {"from": "d", "good": good, "spent": 1000, "over": who == "guess", "done": {}}
            book.keep("budget", who, f"{n}", row)
            book.keep("budget", "rules", f"{n}", row | {"good": 100})
    right, guess = (proof.report(book, who) for who in ("right", "guess"))
    assert right.count("PASS") == 6 and "FAIL" not in right and "NOT SURE" not in right
    assert guess.count("FAIL") == 6 and "PASS" not in guess
    assert proof.luck(5, 5) > 0.5 and proof.luck(10, 0) < 0.01


# ---- the cause ----


async def fill(world: World, a: Account) -> None:
    """The whole account as we would hold it after `a.connected`, weekly reach included."""
    world.meta.things.clear()
    world.meta.put(
        AdObject("100", "campaign", "Demo, managers", "ACTIVE", "ACTIVE",
                 daily_budget=a.daily_budget),
        AdObject("202", "ad", "A week of rosters", "ACTIVE", "ACTIVE", campaign_id="100"),
    )  # fmt: skip
    shift = await pour(world, a)
    views = {d.date: d.impressions for d in a.days}
    async with world.sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE leads SET ad_external_id = '202'"))
        await session.execute(
            text(
                "INSERT INTO insights_daily (tenant_id, account_id, ad_id, campaign_id, "
                "date, spend, impressions, frequency, actions, reach7) VALUES (:t, "
                "'act_1', '202', '100', :d, :s, :i, 1, '[]', :r) "
                "ON CONFLICT (tenant_id, ad_id, date) DO UPDATE SET reach7 = :r"
            ),
            [
                {"t": world.tenant, "d": d.date + shift, "s": d.spend, "i": d.impressions,
                 "r": max(1, round(sum(views.get(d.date - timedelta(days=i), 0)
                                       for i in range(7)) / d.frequency))}
                for d in a.days if d.frequency
            ],
        )  # fmt: skip
        for key, value in BUSINESS.items():
            await session.execute(
                text(
                    "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, "
                    "confirmed_at) VALUES (:t, :k, CAST(:v AS jsonb), 'client', 'a', now())"
                ),
                {"t": world.tenant, "k": key, "v": json.dumps(value)},
            )
    async with world.sessions["admin"]() as session, session.begin():
        # Postgres does this by itself in time; right after loading, it plans badly without.
        await session.execute(text("ANALYZE leads, lead_stages, insights_daily, account_spend"))
    # No target: what a lead may cost says nothing about where people drop out, and one that
    # does not suit the account would be a false clue.
    b = a.daily_budget
    await world.sign(daily_cap=3 * b, weekly_cap=18 * b, monthly_cap=70 * b, mode="supervised")


async def look(sessions: dict[str, Sessions], tenant: UUID, now: datetime | None = None) -> Any:
    """One weekly look, through the product's own code."""
    at = now or datetime.now(UTC)
    async with sessions["admin"]() as session, session.begin():
        made = await session.scalar(
            text(
                "INSERT INTO diagnoses (tenant_id, week, created_at) VALUES (:t, :w, :at) "
                "RETURNING id"
            ),
            {"t": tenant, "w": at.astimezone(SYDNEY).date(), "at": at},
        )
    await advise.run(sessions["app"], tenant, now)
    async with sessions["admin"]() as session:
        return (
            await session.execute(text("SELECT * FROM diagnoses WHERE id = :id"), {"id": made})
        ).one()


@pytest.mark.parametrize(("case", "seed"), [("tired_creative", 7), ("seasonal_dip", 3)])
async def test_the_database_holds_the_same_account(world: World, case: str, seed: int) -> None:
    """How often people see the ads too, which test_growth.py leaves out."""
    a = account(case, seed)
    await fill(world, a)
    days, leads, connected = await load(world)
    got = funnel.diagnose(today(), days, leads, connected, LIMITS)
    real = funnel.diagnose(a.today, a.days, a.leads, a.connected, LIMITS)
    assert (got.cause, got.why) == (real.cause, real.why)
    assert funnel.possible(got, LIMITS) == funnel.possible(real, LIMITS)


@pytest.mark.parametrize(
    ("case", "seed"),
    part(ACCOUNTS, [("tired_creative", 1), ("too_little_data", 2), ("broken_tracking", 3)]),
)
async def test_each_account(
    world: World, book: proof.Book, monkeypatch: pytest.MonkeyPatch, case: str, seed: int
) -> None:
    a, name, asked = account(case, seed), f"{case}:{seed}", []
    if REAL and name in book.kept("cause", ADVISER):
        return
    await fill(world, a)
    who = model(book) if REAL else proof.cause_fake(ADVISER or "best", CASES[case], name)

    async def heard(
        config: ai.Config, system: str, user: str, schema: type[BaseModel]
    ) -> ai.Reply:
        asked.append(json.loads(user))
        return await who(config, system, user, schema)

    monkeypatch.setattr(ai, "backend", heard)
    row = await look(world.sessions, world.tenant)
    told = asked[0] if asked else {"possible_causes": ["not_enough_data"]}
    data = {
        "case": case, "truth": CASES[case], "code": row.code_cause,
        "said": row.cause or row.code_cause, "possible": list(told["possible_causes"]),
        "error": row.error, "explanation": (row.content or {}).get("explanation"),
    }  # fmt: skip
    book.keep("cause", ADVISER or "best", name, data)
    if not REAL:
        assert row.status == "ready", row.error
        assert row.code_cause == score.code_only(a)
        assert ADVISER not in ("", "best") or row.cause == score.best_pick(a)


# ---- budgets ----


class Shopper(Client):
    """A client whose ads wear out and whose cheap leads may be poor ones. Both campaigns run from
    the first day. The rules work every day; the adviser, if there is one, looks once a week and
    the owner says yes to every pause and budget change the checks let through. New ads, offers
    and forms are not tried: how good those would be is not something a simulator can know."""

    shop: Shop
    due: list[dict[str, Any]]

    async def open(self) -> None:
        self.shop, self.due = Shop(
            self.n, test_simulation.BUDGET // 2, test_simulation.TARGET
        ), []
        self.brain = True  # two campaigns
        self.world.plan = partial(Launching.plan, self.world, 4)  # type: ignore[method-assign]
        await self.set_up()
        # A lead is worth about the target the rules aim at: 1,000 x 60% x 25% x 30% = 45 for a
        # good one, a bit under half of which is 20 for any.
        for key, value in (BUSINESS | {"economics": {
            "customer_revenue_minor": 100_000, "margin_pct": 60, "close_rate_pct": 30,
        }}).items():  # fmt: skip
            await self.world.sql(
                "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, "
                "confirmed_at) VALUES (:t, :k, CAST(:v AS jsonb), 'client', 'a', now()) "
                "ON CONFLICT (tenant_id, key) DO NOTHING",
                k=key, v=json.dumps(value),
            )  # fmt: skip
        things = self.world.account.things.values()
        for ad in sorted((o for o in things if o.kind == "ad"), key=lambda o: int(o.id)):
            self.shop.add(ad.campaign_id or "", ad.id)

    def true_cost(self, name: str) -> float:
        """What a good lead really costs now from the ad or campaign of this name."""
        [thing] = [o for o in self.world.account.things.values() if o.name == name]
        return self.costs(lambda a: thing.id in (a.id, a.campaign_id))

    def costs(self, which: Callable[[AdObject], bool]) -> float:
        """What a good lead really costs now from these of the running ads together."""
        budgets = self.budgets()
        on = [a for _, ads in self.market.running() for a in ads if which(a)]
        got = sum(1 / self.shop.cost_per_good(a.id, budgets[a.campaign_id or ""]) for a in on)
        return len(on) / got if got else float("inf")

    def points_right(self, action: str, target: str, budgets: list[dict[str, Any]]) -> bool | None:
        """Does the money go to where a good lead really costs less? None: nowhere else to go."""
        ours = self.costs(lambda a: target in (a.id, a.campaign_id))
        if action == "pause":  # the others in the campaign get its money
            [ad] = [o for o in self.world.account.things.values() if o.id == target]
            rest = self.costs(lambda a: a.id != target and a.campaign_id == ad.campaign_id)
        elif action == "move_budget":
            rest = self.costs(lambda a: a.campaign_id == budgets[1]["id"])
        else:
            rest = self.costs(lambda a: a.campaign_id != target)
        if float("inf") in (ours, rest):
            return None
        return ours < rest if action == "scale" else ours > rest

    async def record(self, day: date, sold: list[Sold]) -> None:
        """Into Meta's account and, when its hour comes, into the CRM."""
        noon = datetime.combine(day, time(12), SYDNEY).astimezone(UTC)
        account = self.world.account
        first = day - timedelta(days=8)  # older days do not change, and are read already
        account.rows = [r for r in account.rows if r.date > first] + [
            Insight(s.ad, s.campaign, day, s.spend, s.views, Decimal(str(s.frequency)),
                    [{"action_type": "link_click", "value": str(s.clicks)},
                     {"action_type": "lead", "value": str(len(s.leads))}])
            for s in sold
        ]  # fmt: skip
        week = [r for r in account.rows if r.date > day - timedelta(days=7)]
        account.reached = {
            s.ad: (int(sum(r.impressions for r in week if r.ad_id == s.ad) / s.frequency), s.clicks)
            for s in sold
        }
        async with self.world.sessions["admin"]() as session, session.begin():
            for s in sold:
                for i, steps in enumerate(s.leads):
                    lead = await session.scalar(
                        text(
                            "WITH c AS (INSERT INTO contacts (tenant_id) VALUES (:t) RETURNING id)"
                            " INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, "
                            "answers, ad_external_id, created_at) SELECT :t, id, 'meta', :e, '{}', "
                            ":ad, :at FROM c RETURNING id"
                        ),
                        {"t": self.world.tenant, "e": f"{s.ad}-{day}-{i}", "ad": s.ad, "at": noon},
                    )
                    self.due += [
                        {"t": self.world.tenant, "l": lead, "s": stage, "r": why,
                         "at": noon + timedelta(hours=hours)}
                        for hours, stage, why in steps
                    ]  # fmt: skip
            tonight = datetime.combine(day, time(23), SYDNEY)
            if now := [d for d in self.due if d["at"] <= tonight]:
                await session.execute(
                    text(
                        "INSERT INTO lead_stages (tenant_id, lead_id, stage, set_by, reason, "
                        "created_at) VALUES (:t, :l, :s, 'alice', :r, :at)"
                    ),
                    now,
                )
            self.due = [d for d in self.due if d["at"] > tonight]

    async def day(self, number: int, day: date, advised: bool = False) -> None:
        w, app = self.world, self.world.sessions["app"]
        self.use()
        sold = self.shop.day(number, self.market.deliver(day, 1, {}))
        await self.record(day, sold)
        clock = datetime.combine(day, time(23), SYDNEY)
        await sync.sync(app, w.tenant, clock)
        await optimiser.optimise(app, w.tenant, clock)
        if advised and number % 7 == 3:
            row = await look(w.sessions, w.tenant, clock)
            self.happened[f"look:{row.status}"] += 1
            await self.agree(clock)
        for minutes in (0, 2):  # a raise waits for the cut that pays for it
            await changes.run(app, w.tenant, clock + timedelta(minutes=minutes))
        await act.results(app, w.tenant, clock)

    async def agree(self, clock: datetime) -> None:
        rows = await self.world.sql(
            "SELECT id, action, content FROM recommendations WHERE created_at = :at "
            "AND tenant_id = :t ORDER BY action NOT IN ('pause', 'cut'), id", at=clock,
        )  # fmt: skip
        for _, action, c in rows:  # before any of it is carried out
            if action in ("pause", *act.BUDGETS):
                right = self.points_right(action, c["target"]["id"], c["budgets"])
                if right is not None:
                    self.happened["points right" if right else "points wrong"] += 1
        for one, action, c in rows:
            reasons = c["stopped_by"]
            if action not in ("pause", *act.BUDGETS):
                self.happened[f"{action}:left"] += 1
                continue
            if not reasons:
                try:
                    async with tenant_session(self.world.sessions["app"], self.world.tenant) as s:
                        ctx = TenantContext(self.world.tenant, s)
                        await act.start(ctx, one, "alice", now=clock)
                except act.Refused as why:
                    reasons = why.reasons
            self.happened[f"{action}:{'stopped' if reasons else 'done'}"] += 1
            self.happened.update(f"why:{r}" for r in reasons)


async def run_client(
    sessions: dict[str, Sessions], files: Any, monkeypatch: pytest.MonkeyPatch, n: int,
    adviser: str, book: proof.Book, days: int = proof.DAYS,
) -> dict[str, Any]:  # fmt: skip
    # From 80 to 260 dollars a day: with less, most weeks say "not enough data" and nothing else.
    monkeypatch.setattr(test_simulation, "BUDGET", 8000 + 2000 * (n * 7 % 10))
    monkeypatch.setattr(ai, "ask", ASK)
    tenant = await tenancy.create_tenant(
        sessions["app"], f"shop{n}", f"Shop {n}", "Australia/Sydney", "AUD"
    )
    client = Shopper(sessions, tenant, n, files, Weather(enforce_spend_cap=False))
    await client.open()
    monkeypatch.setattr(
        ai, "backend",
        model(book) if adviser == "model" else proof.budget_fake(adviser, f"{n}", client.true_cost),
    )  # fmt: skip
    over = 0
    for number in range(1, days + 1):
        day = today() + timedelta(days=number)
        await client.day(number, day, advised=adviser != "rules")
        over += bool(await client.over(day))
    rules = Counter[str]()
    for name, status, count in await client.world.sql(
        "SELECT action->>'name', status, count(*) FROM changes WHERE tenant_id = :t "
        "AND recommendation_id IS NULL GROUP BY 1, 2"
    ):
        rules[f"rules {name}:{status}"] += count
    return {
        "from": f"{today()}", "good": client.shop.good, "spent": client.shop.spent, "over": over,
        "done": dict(client.happened + rules),
    }  # fmt: skip


@pytest.mark.parametrize("n", part(list(range(proof.CLIENTS)), [0]))
async def test_each_client(
    sessions: dict[str, Sessions], files: Any, quiet: None, book: proof.Book,
    monkeypatch: pytest.MonkeyPatch, n: int,
) -> None:  # fmt: skip
    who = ADVISER or "good"
    if REAL and str(n) in book.kept("budget", ADVISER):
        return
    days = proof.DAYS if ADVISER else 24
    got = await run_client(sessions, files, monkeypatch, n, who, book, days)
    book.keep("budget", who, f"{n}", got)
    assert got["over"] == 0 and got["spent"] > 0 and got["good"] > 0
    assert "look:failed" not in got["done"], got["done"]
