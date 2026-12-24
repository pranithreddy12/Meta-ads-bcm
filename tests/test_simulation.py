"""Phase 6 gate: 90 simulated days of autopilot, through the real launcher, sync, optimiser and
change queue. No cap breached by actual spend, no object made twice.

SIM_TENANTS sets how many clients (3 by default; the gate is 50). The watchdog is left out on
purpose: the policy engine must hold the caps by itself.

Spend follows what Meta may do: a day up to 1.75 x the daily budget, a Sunday to Saturday week up
to 7 x. Some clients spend as early in the week as that allows, some as late."""

import json
import os
import random
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from apps.connect_meta import connect
from apps.set_mode import set_mode
from core import policy, tenancy, vault
from core.db import Sessions
from core.niche import load_packs
from core.registry import discover, install
from products.meta_ads import changes, launch, optimiser, sync
from products.meta_ads.meta.account import Insight
from simulator.account import SimulatedAccount
from simulator.meta import SimulatedMeta
from tests.test_launch import World, test_lead_followed_up

SYDNEY = ZoneInfo("Australia/Sydney")
DAYS = 90
BUDGET, TARGET = 5000, 2000  # minor units


class Client:
    def __init__(self, sessions: dict[str, Sessions], tenant: UUID, n: int, files: Any) -> None:
        self.world = World(sessions, tenant, files)
        self.n, self.random = n, random.Random(n)
        self.pattern = ("early", "late", "even")[n % 3]
        self.spent: dict[date, int] = {}
        self.owed: dict[str, float] = {}  # part of a lead not yet counted
        self.cost: dict[str, float] = {}  # what a lead from each ad costs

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
        weekly = BUDGET * self.random.randint(9, 16)
        await w.sign(
            daily_cap=BUDGET * self.random.choice((2, 3, 4)),
            weekly_cap=max(weekly, BUDGET * 9),
            monthly_cap=max(weekly, BUDGET * self.random.randint(36, 70)),
            mode="autopilot",
            ends_at=datetime.now(UTC) + timedelta(days=400),
        )
        await test_lead_followed_up(w.sql)
        self.use()  # preflight asks this tenant's Meta
        await set_mode(sessions["admin"], sessions["app"], w.tenant, "autopilot")
        await w.sql(
            "UPDATE product_installs SET settings = CAST(:s AS jsonb) WHERE tenant_id = :t",
            s=json.dumps({"target_cpl_minor": TARGET, "offer": "demo", "locations": ["AU"]}),
        )
        self.use()
        await w.launched(BUDGET)
        await w.run()
        [(status, error)] = await w.sql("SELECT status, error FROM launches WHERE tenant_id = :t")
        assert status == "live", error
        # Cheap, dear and dead ads; a client's ads lean one way so budgets move both ways.
        lean = (0.5, 1.0, 1.8)[n % 3]
        for ad in (o for o in w.account.things.values() if o.kind == "ad"):
            self.cost[ad.id] = TARGET * lean * self.random.uniform(0.7, 1.4)
        if n % 5 == 0:
            self.cost[next(iter(self.cost))] = float("inf")

    def spend_for(self, day: date, budget: int) -> int:
        sunday = day - timedelta(days=(day.weekday() + 1) % 7)
        this_week = sum(v for d, v in self.spent.items() if sunday <= d < day)
        most = min(int(budget * 1.75), budget * 7 - this_week)
        if self.pattern == "late":
            wanted = 0 if day.weekday() in (6, 0, 1) else int(budget * 1.75)
        elif self.pattern == "early":
            wanted = int(budget * 1.75)
        else:
            wanted = int(budget * self.random.uniform(0.7, 1.3))
        return max(min(wanted, most), 0)

    async def day(self, day: date) -> None:
        w = self.world
        self.use()
        things = w.account.things
        rows = [r for r in w.account.rows if r.date > day - timedelta(days=3)]
        total = 0
        for campaign in [o for o in things.values() if o.kind == "campaign"]:
            ads = [a for a in things.values()
                   if a.kind == "ad" and a.campaign_id == campaign.id and a.status == "ACTIVE"]
            if campaign.status != "ACTIVE" or not ads:
                continue
            assert campaign.daily_budget is not None
            spend = self.spend_for(day, campaign.daily_budget)
            total += spend
            for ad in ads:
                share = spend // len(ads)
                rows.append(Insight(ad.id, campaign.id, day, share, share // 2))
                got = self.owed.get(ad.id, 0) + share / self.cost[ad.id]
                leads, self.owed[ad.id] = int(got), got - int(got)
                if leads:
                    await w.sql(
                        "WITH c AS (INSERT INTO contacts (tenant_id) SELECT :t FROM "
                        "generate_series(1, :n) RETURNING id) INSERT INTO leads (tenant_id, "
                        "contact_id, source, external_lead_id, answers, ad_external_id, "
                        "created_at) SELECT :t, id, 'meta', id::text, '{}', :ad, :at FROM c",
                        n=leads, ad=ad.id, at=datetime.combine(day, time(12), SYDNEY),
                    )
        self.spent[day] = total
        w.account.rows = rows
        clock = datetime.combine(day, time(22), SYDNEY)
        app = w.sessions["app"]
        await sync.sync(app, w.tenant, clock)
        await optimiser.optimise(app, w.tenant, clock)
        await changes.run(app, w.tenant, clock)

    async def breaches(self, day: date) -> list[str]:
        [(daily, weekly, monthly)] = await self.world.sql(
            "SELECT daily_cap, weekly_cap, monthly_cap FROM mandates WHERE tenant_id = :t"
        )
        monday = day - timedelta(days=day.weekday())
        week = sum(v for d, v in self.spent.items() if d >= monday)
        month = sum(v for d, v in self.spent.items() if d >= day.replace(day=1))
        return [
            f"client {self.n} {name} {day}: {used} over {cap}"
            for name, used, cap in (
                ("day", self.spent[day], daily), ("week", week, weekly), ("month", month, monthly)
            )
            if used > cap
        ]


async def test_90_days_of_autopilot_breach_no_cap_and_duplicate_nothing(
    sessions: dict[str, Sessions], files: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VAULT_KEYS", json.dumps({"v1": "A" * 43 + "="}))
    monkeypatch.setenv("VAULT_KEY_ID", "v1")
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.setattr(sync, "simulated_account", None)
    monkeypatch.setattr(launch, "simulated_writer", None)
    config = policy.load_config().model_copy(update={"write_pace_seconds": 0})
    monkeypatch.setattr(policy, "load_config", lambda: config)

    count = int(os.environ.get("SIM_TENANTS", "3"))
    today = datetime.now(SYDNEY).date()
    breaches: list[str] = []
    actions: Counter[str] = Counter()
    for n in range(count):
        tenant = await tenancy.create_tenant(
            sessions["app"], f"user{n}", f"Client {n}", "Australia/Sydney", "AUD"
        )
        client = Client(sessions, tenant, n, files)
        client.world.account = SimulatedAccount()
        client.world.meta = SimulatedMeta(client.world.account)
        await client.set_up()
        made = len(client.world.meta.objects)
        for offset in range(1, DAYS + 1):
            day = today + timedelta(days=offset)
            await client.day(day)
            breaches += await client.breaches(day)
        names = [o.name for o in client.world.meta.objects.values()]
        assert len(names) == len(set(names)) == made, f"client {n} made something twice"

    for status, name, number in await client.world.sql(
        "SELECT status, action->>'name', count(*) FROM changes GROUP BY 1, 2"
    ):
        actions[f"{name}:{status}"] += number
    applied = sum(v for k, v in actions.items() if k.endswith(":applied"))
    print(f"\n{count} clients, {DAYS} days, changes: {dict(actions)}")
    assert breaches == []
    assert applied > 0 and not any(k.endswith((":failed", ":blocked")) for k in actions), actions
