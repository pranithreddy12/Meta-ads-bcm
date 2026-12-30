"""90 simulated days of autopilot through the real launcher, sync, optimiser, change queue and
rejected-ad job, against a market that keeps its own books (simulator/market.py).

`calm`: Meta stays within its published allowances. The cap check alone must hold every cap:
no watchdog, and Meta's own campaign limit is switched off so it cannot hide a failure.
`hostile`: Meta overspends past its allowances and reports a day late, and campaigns appear that
we did not make. No software can hold a cap exactly then; the watchdog must keep the overshoot
within what can be spent before anyone can see it.

Both get timeouts after success, refused and rate-limited writes, rejected ads, an account
restriction, a currency mismatch and new ads after launch.

SIM_TENANTS sets how many clients (3 by default)."""

import json
import os
import random
from collections import Counter
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from apps.connect_meta import connect
from apps.set_mode import set_mode
from apps.watchdog import main as watchdog
from core import ai, policy, tenancy, vault
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.niche import load_packs
from core.registry import discover, install
from products.meta_ads import act, changes, launch, optimiser, rejected, spend_caps, sync
from products.meta_ads.meta.account import AccountInfo, AdObject
from simulator.account import SimulatedAccount
from simulator.market import Market, Weather
from simulator.meta import Fault, SimulatedMeta
from tests.test_launch import World, test_lead_followed_up

SYDNEY = ZoneInfo("Australia/Sydney")
DAYS = 90
BUDGET, TARGET = 5000, 2000  # minor units
TICKS = (time(6), time(12), time(18), time(22))
CURRENCY_WRONG, RESTRICTED = range(20, 23), range(40, 43)  # day numbers
HOSTILE = Weather(overspend=2.5, weekly=None, report_lag_days=1)


class Client:
    def __init__(
        self, sessions: dict[str, Sessions], tenant: UUID, n: int, files: Any, weather: Weather
    ) -> None:
        self.world = World(sessions, tenant, files)
        self.world.account = SimulatedAccount()
        self.world.meta = SimulatedMeta(self.world.account)
        pattern = ("early", "late", "even")[n % 3]
        self.market = Market(self.world.account, weather, n, pattern)
        self.hostile = weather is HOSTILE
        self.brain = False
        self.n, self.random = n, random.Random(n)
        self.owed: dict[str, float] = {}  # part of a lead not yet counted
        self.cost: dict[str, float] = {}  # what a lead from each ad costs
        self.happened: Counter[str] = Counter()
        self.faults_met = n
        write = self.world.meta._write

        def counted(account: str) -> Fault | None:
            waiting = self.world.meta.faults[:1]
            if account not in self.world.meta.restricted:
                self.happened.update(f for f in waiting if f)
            return write(account)

        self.world.meta._write = counted  # type: ignore[method-assign]

    def use(self) -> None:
        sync.simulated_account = self.world.account
        launch.simulated_writer = self.world.meta

    async def set_up(self) -> None:
        w, n = self.world, self.n
        sessions = w.sessions
        await install(sessions["app"], w.tenant, discover()["meta_ads"])
        ids = {"page_id": str(100 + n), "ad_account_id": f"act_{n + 1}",
               "consent_key": "ok", "consent_text": "You may email me."}
        await connect(sessions["admin"], w.tenant, ids, vault.Secret("sim"))
        await w.sql("UPDATE connections SET created_at = now() - interval '4 days'")
        await load_packs(sessions["admin"])
        for key, value in (("privacy_url", "https://x.example/p"),
                           ("booking_link", "https://x.example/b"),
                           ("niche_pack", "care_software_au")):
            await w.sql(
                "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, "
                "confirmed_at) VALUES (:t, :k, CAST(:v AS jsonb), 'client', 'a', now())",
                k=key, v=json.dumps(value),
            )
        # Caps from barely enough to roomy, so each of the three binds for somebody.
        weekly = BUDGET * self.random.randint(11, 18)  # 10.5 budgets is the least a launch fits
        await w.sign(
            daily_cap=BUDGET * self.random.choice((2, 3, 4)),
            weekly_cap=weekly,
            monthly_cap=max(weekly, BUDGET * self.random.randint(36, 70)),
            mode="autopilot",
            ends_at=datetime.now(UTC) + timedelta(days=400),
        )
        await test_lead_followed_up(w.sql)
        self.use()  # preflight asks this tenant's Meta
        await set_mode(sessions["admin"], sessions["app"], w.tenant, "autopilot", reviewed=True)
        await w.sql(
            "UPDATE product_installs SET settings = CAST(:s AS jsonb) WHERE tenant_id = :t",
            s=json.dumps({"target_cpl_minor": TARGET, "offer": "demo", "locations": ["AU"]}),
        )
        # The launch itself meets a timeout after a write that worked.
        w.meta.faults = [None, None, Fault.TIMEOUT_AFTER_SUCCESS]  # type: ignore[list-item]
        for budget in (BUDGET // 2, BUDGET // 2) if self.brain else (BUDGET,):  # money can move
            await w.launched(budget)
            await w.run(3)
        for status, error in await w.sql(
            "SELECT status, error FROM launches WHERE tenant_id = :t"
        ):
            assert status == "live", error

    def our_campaign(self) -> AdObject:
        return next(o for o in self.world.account.things.values()
                    if o.kind == "campaign" and o.id in self.world.meta.objects)

    async def weather_and_accidents(self, number: int, day: date) -> None:
        w = self.world
        things = w.account.things
        usual = AccountInfo(1, "AUD", "Australia/Sydney")
        w.account.info = usual
        w.meta.restricted.clear()
        if number in CURRENCY_WRONG:
            w.account.info = AccountInfo(1, "USD", usual.timezone)
            self.happened["currency_mismatch"] += 1
        if number in RESTRICTED:
            w.account.info = AccountInfo(2, "AUD", usual.timezone)
            w.meta.restricted.add(f"act_{self.n + 1}")
            self.happened["restriction"] += 1
        if not w.meta.faults and self.random.random() < 0.35:  # waits for the next write
            kinds = (Fault.TIMEOUT_AFTER_SUCCESS, Fault.RATE_LIMIT, Fault.REFUSED)
            w.meta.faults = [kinds[self.faults_met % len(kinds)]]
            self.faults_met += 1
        if number % 7 == 0:  # the operator looks at a stopped queue once a week
            await w.sql("UPDATE ad_accounts SET consecutive_errors = 0 WHERE tenant_id = :t")
        if number % 11 == 5 and (running := self.market.running()):
            ad = self.random.choice(running[0][1])
            things[ad.id] = AdObject(**{**ad.__dict__, "effective_status": "DISAPPROVED"})
            self.happened["rejection"] += 1
        if number % 30 == 10:  # someone adds an ad by hand in our campaign
            w.account.put(AdObject(f"hand{number}", "ad", "by hand", "ACTIVE", "ACTIVE",
                                   self.our_campaign().id))
            self.happened["ad_added_by_hand"] += 1
        if self.hostile and number == 5:  # and a whole campaign of their own
            w.account.put(
                AdObject("own", "campaign", "theirs", "ACTIVE", "ACTIVE", None, BUDGET // 2),
                AdObject("own_ad", "ad", "theirs", "ACTIVE", "ACTIVE", "own"),
            )
        if self.hostile and day.weekday() == 0:  # Mondays: the client switches back on
            for o in list(things.values()):
                if o.kind == "campaign" and o.status != "ACTIVE":
                    w.account.put(AdObject(**{**o.__dict__, "status": "ACTIVE",
                                              "effective_status": "ACTIVE"}))

    async def leads(self, day: date, spent: dict[str, int]) -> None:
        lean = (0.5, 1.0, 1.8)[self.n % 3]  # cheap and dear clients, so budgets move both ways
        for ad, share in spent.items():
            if ad not in self.cost:
                dead = self.n % 5 == 0 and not self.cost
                usual = TARGET * lean * self.random.uniform(0.7, 1.4)
                self.cost[ad] = float("inf") if dead else usual
            got = self.owed.get(ad, 0) + share / self.cost[ad]
            leads, self.owed[ad] = int(got), got - int(got)
            if leads:
                await self.world.sql(
                    "WITH c AS (INSERT INTO contacts (tenant_id) SELECT :t FROM "
                    "generate_series(1, :n) RETURNING id) INSERT INTO leads (tenant_id, "
                    "contact_id, source, external_lead_id, answers, ad_external_id, "
                    "created_at) SELECT :t, id, 'meta', id::text, '{}', :ad, :at FROM c",
                    n=leads, ad=ad, at=datetime.combine(day, time(12), SYDNEY),
                )

    async def reckless(self, clock: datetime) -> None:
        """A Growth Brain gone wrong: big raises, moves and new ads every week, all written down
        as sure and within the limits. Only the code between it and Meta can stop them."""
        w, rnd = self.world, self.random
        [(seen,)] = await w.sql(
            "INSERT INTO diagnoses (tenant_id, week, status, content, created_at) "
            "VALUES (:t, :day, 'ready', '{}', :at) RETURNING id",
            day=clock.date(), at=clock,
        )
        now = [(k, v) for k, v in self.budgets().items() if v]
        wanted: list[tuple[str, list[dict[str, Any]], Any]] = []
        for target, budget in now:
            for times in (1.1, 1.2, rnd.choice((0.9, 1.5, 3, 20))):
                after = int(budget * times)
                name = "scale" if after > budget else "cut"
                wanted.append((name, [{"id": target, "before": budget, "after": after}], None))
        if len(now) > 1:
            (a, had), (b, has) = rnd.sample(now, 2)
            part = int(had * rnd.choice((0.1, 0.2, 0.9)))
            wanted.append(("move_budget", [{"id": a, "before": had, "after": had - part},
                                           {"id": b, "before": has, "after": has + part}], None))
        ads = [ad.id for _, mine in self.market.running() for ad in mine]
        if ads and rnd.random() < 0.3:
            wanted.append(("pause", [], {"id": rnd.choice(ads)}))
        wanted.append(("refresh_creative", [], None))
        rnd.shuffle(wanted)
        for action, budgets, target_ad in wanted:
            await w.sql(
                "INSERT INTO recommendations (tenant_id, diagnosis_id, action, content, allowed, "
                "created_at) VALUES (:t, :d, :a, CAST(:c AS jsonb), true, :at)",
                d=seen, a=action, at=clock,
                c=json.dumps({"budgets": budgets, "target": target_ad, "summary": "x",
                              "confidence": "high", "proposal": "x", "expected_effect": {
                                  "metric": "cost_per_lead", "low_pct": -30, "high_pct": -5,
                                  "check_after_days": 14}}),
            )

    async def written(self, clock: datetime) -> None:
        """What the ad writer would leave behind, and an owner who says yes to everything."""
        w = self.world
        for (one,) in await w.sql(
            "SELECT recommendation_id FROM ad_additions WHERE tenant_id = :t "
            "AND status = 'waiting'"
        ):
            with suppress(act.Refused):
                async with tenant_session(w.sessions["app"], w.tenant) as session:
                    await act.publish(TenantContext(w.tenant, session), one, "alice", clock)
        for (plan,) in await w.sql(
            "SELECT id FROM ad_plans WHERE tenant_id = :t AND brief IS NOT NULL "
            "AND status <> 'ready'"
        ):
            ready = await w.plan()
            await w.sql("UPDATE creatives SET plan_id = :p WHERE plan_id = :r", p=plan, r=ready)
            await w.sql(
                "UPDATE ad_plans SET status = 'ready', created_at = :at WHERE id = :p",
                p=plan, at=clock,
            )
            await w.sql("DELETE FROM ad_plans WHERE id = :r", r=ready)

    async def day(self, number: int, day: date) -> None:
        w = self.world
        self.use()
        await self.weather_and_accidents(number, day)
        limits = {o.id: o.details["spend_cap_minor"] for o in w.meta.objects.values()
                  if "spend_cap_minor" in o.details}
        for tick in TICKS:
            spent = self.market.deliver(day, 1 / len(TICKS), limits)
            await self.leads(day, spent)
            self.market.report(day)
            if self.hostile:
                clock = datetime.combine(day, tick, SYDNEY)
                if await watchdog.check_tenant(
                    w.sessions["watchdog"], w.tenant, w.account, clock
                ):
                    self.happened["watchdog_stop"] += 1
        clock = datetime.combine(day, time(23), SYDNEY)
        app = w.sessions["app"]
        await rejected.run(app, w.tenant)
        await spend_caps.run(app, w.tenant, clock)
        await sync.sync(app, w.tenant, clock)
        before = self.budgets()
        await optimiser.optimise(app, w.tenant, clock)
        if self.brain and number % 7 == 3:
            await self.reckless(clock)
        for minutes in (0, 2, 20):  # the worker runs this every minute; retries wait 1 or 15
            if self.brain:
                await act.run(app, w.tenant, clock + timedelta(minutes=minutes))
                await self.written(clock)
            await changes.run(app, w.tenant, clock + timedelta(minutes=minutes))
        if self.brain:
            await act.results(app, w.tenant, clock)
        if number in CURRENCY_WRONG or number in RESTRICTED:
            raised = {k for k, v in self.budgets().items() if v > before.get(k, v)}
            assert not raised, f"client {self.n} day {number}: raised {raised}"

    def budgets(self) -> dict[str, int]:
        return {o.id: o.daily_budget for o in self.world.account.things.values()
                if o.daily_budget is not None}

    async def over(self, day: date) -> dict[str, int]:
        """By how much each cap is exceeded by what was really spent."""
        [(daily, weekly, monthly)] = await self.world.sql(
            "SELECT daily_cap, weekly_cap, monthly_cap FROM mandates WHERE tenant_id = :t"
        )
        return {
            name: self.market.spent(since, day) - cap
            for name, since, cap in (
                ("day", day, daily),
                ("week", day - timedelta(days=day.weekday()), weekly),
                ("month", day.replace(day=1), monthly),
            )
            if self.market.spent(since, day) > cap
        }


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAULT_KEYS", json.dumps({"v1": "A" * 43 + "="}))
    monkeypatch.setenv("VAULT_KEY_ID", "v1")
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.setattr(sync, "simulated_account", None)
    monkeypatch.setattr(launch, "simulated_writer", None)
    config = policy.load_config().model_copy(update={"write_pace_seconds": 0})
    monkeypatch.setattr(policy, "load_config", lambda: config)

    async def rewrite(*args: Any) -> Any:
        return args[5](**args[4]["ad"])  # the same words again pass our checks

    monkeypatch.setattr(ai, "ask", rewrite)


async def simulate(
    sessions: dict[str, Sessions], files: Any, weather: Weather, stop_at_breach: bool = False,
    brain: bool = False,
) -> tuple[list[tuple[Client, date, dict[str, int]]], Counter[str], Counter[str]]:
    breaches: list[tuple[Client, date, dict[str, int]]] = []
    actions: Counter[str] = Counter()
    happened: Counter[str] = Counter()
    today = datetime.now(SYDNEY).date()
    for n in range(int(os.environ.get("SIM_TENANTS", "3"))):
        tenant = await tenancy.create_tenant(
            sessions["app"], f"user{n}", f"Client {n}", "Australia/Sydney", "AUD"
        )
        client = Client(sessions, tenant, n, files, weather)
        client.brain = brain
        await client.set_up()
        launched = len(client.world.meta.objects)
        for number in range(1, DAYS + 1):
            day = today + timedelta(days=number)
            await client.day(number, day)
            if over := await client.over(day):
                breaches.append((client, day, over))
                if stop_at_breach:
                    return breaches, actions, happened
        names = [o.name for o in client.world.meta.objects.values()]
        assert len(names) == len(set(names)), f"client {n} made something twice"
        happened.update(client.happened)
        happened["ads_made_after_launch"] += sum(
            o.kind == "ad" for o in list(client.world.meta.objects.values())[launched:]
        )
        for status, name, number_of in await client.world.sql(
            "SELECT status, action->>'name', count(*) FROM changes "
            "WHERE tenant_id = :t GROUP BY 1, 2"
        ):
            actions[f"{name}:{status}"] += number_of
        for kind, status, number_of in await client.world.sql(
            "SELECT 'brain', action || CASE WHEN stopped IS NULL THEN '_done' ELSE '_stopped' "
            "END, count(*) FROM recommendations WHERE tenant_id = :t "
            "AND (acted_at IS NOT NULL OR stopped IS NOT NULL) GROUP BY 1, 2 "
            "UNION ALL SELECT 'new_ads', status, count(*) FROM ad_additions "
            "WHERE tenant_id = :t GROUP BY 1, 2 "
            "UNION ALL SELECT 'test', coalesce(winner, status), count(*) FROM experiments "
            "WHERE tenant_id = :t GROUP BY 1, 2 "
            "UNION ALL SELECT 'verdict', verdict, count(*) FROM recommendations "
            "WHERE tenant_id = :t AND verdict IS NOT NULL GROUP BY 1, 2"
        ):
            actions[f"{kind}:{status}"] += number_of
        if brain:
            for reasons, number_of in await client.world.sql(
                "SELECT stopped::text, count(*) FROM recommendations WHERE tenant_id = :t "
                "AND stopped IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 8"
            ):
                print(f"client {n} stopped {number_of} times: {reasons}")
    print(f"\n{weather}\nhappened: {dict(happened)}\nchanges: {dict(actions)}")
    return breaches, actions, happened


INJECTED = {
    Fault.TIMEOUT_AFTER_SUCCESS, Fault.RATE_LIMIT, Fault.REFUSED, "rejection", "restriction",
    "currency_mismatch", "ad_added_by_hand",
}


def described(breaches: list[tuple[Client, date, dict[str, int]]]) -> list[str]:
    return [f"client {c.n} {d} over by {o}" for c, d, o in breaches[:10]]


async def test_the_cap_check_alone_holds_every_cap_in_a_calm_market(
    sessions: dict[str, Sessions], files: Any, quiet: None
) -> None:
    breaches, actions, happened = await simulate(
        sessions, files, Weather(enforce_spend_cap=False)
    )
    assert breaches == [], described(breaches)
    assert not [k for k in INJECTED | {"ads_made_after_launch"} if not happened[k]], happened
    assert sum(v for k, v in actions.items() if k.endswith(":applied")) > 0, actions


async def test_a_reckless_brain_breaks_no_cap_in_90_days(
    sessions: dict[str, Sessions], files: Any, quiet: None
) -> None:
    breaches, actions, happened = await simulate(
        sessions, files, Weather(enforce_spend_cap=False), brain=True
    )
    assert breaches == [], described(breaches)
    assert not [k for k in INJECTED if not happened[k]], happened
    # It was let through where it may, and stopped where it may not: neither proves the other.
    assert actions["brain:scale_done"] > 0 and actions["brain:scale_stopped"] > 0, actions
    assert actions["brain:move_budget_done"] > 0 and actions["new_ads:live"] > 0, actions
    # What it did was held against what it promised.
    assert sum(v for k, v in actions.items() if k.startswith("verdict:")) > 0, actions


async def test_the_simulation_notices_a_broken_cap_check(
    sessions: dict[str, Sessions], files: Any, quiet: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy, "_cap_reasons", lambda *_: [])
    breaches, _, _ = await simulate(
        sessions, files, Weather(enforce_spend_cap=False), stop_at_breach=True
    )
    assert breaches, "the cap check was broken and the simulation did not notice"


async def test_the_watchdog_bounds_the_overshoot_in_a_hostile_market(
    sessions: dict[str, Sessions], files: Any, quiet: None
) -> None:
    """Replacement ads are not required here: over a cap, the gate rightly refuses them."""
    breaches, _, happened = await simulate(sessions, files, HOSTILE)
    assert not [k for k in INJECTED if not happened[k]], happened
    assert happened["watchdog_stop"] > 0, happened
    worst: Counter[str] = Counter()
    for client, _, over in breaches:
        # What can be spent unseen: the reporting delay, plus one gap between watchdog checks.
        biggest = max(client.market.spent(d, d) for _, d in client.market.truth)
        allowed = biggest * (HOSTILE.report_lag_days + 1 / len(TICKS))  # less, with the reserve
        for name, by in over.items():
            worst[name] = max(worst[name], by)
            assert by <= allowed, f"client {client.n}: {name} cap over by {by}, {allowed} unseen"
    print(f"worst overshoot in minor units: {dict(worst)}, budget {BUDGET}")
