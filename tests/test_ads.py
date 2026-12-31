"""Phase 3: sync, dashboard, shadow optimiser and the watchdog drill, against the simulator."""

import ast
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text

from apps.connect_meta import connect
from apps.watchdog import main as watchdog
from apps.watchdog.meta import LiveGuard, may_write_live
from core import crm, mandates, vault
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.registry import discover, install
from products.meta_ads import dashboard, optimiser, rules, sync
from products.meta_ads.meta.account import AdObject, Insight, LiveAccount, to_minor
from simulator.account import SimulatedAccount

SYDNEY = ZoneInfo("Australia/Sydney")
TH = rules.load_thresholds()
T = 4000  # target cost per lead


def today() -> date:
    return datetime.now(UTC).astimezone(SYDNEY).date()


class World:
    def __init__(self, sessions: dict[str, Sessions], tenant: UUID) -> None:
        self.sessions, self.tenant, self.meta = sessions, tenant, SimulatedAccount()
        self.meta.put(
            AdObject("100", "campaign", "c", "ACTIVE", "ACTIVE", daily_budget=5000),
            AdObject("201", "ad", "dead", "ACTIVE", "ACTIVE", campaign_id="100"),
            AdObject("202", "ad", "good", "ACTIVE", "ACTIVE", campaign_id="100"),
        )

    def spend(self, ad: str, amount: int, days_ago: int = 0) -> None:
        day = today() - timedelta(days=days_ago)
        self.meta.rows.append(Insight(ad, "100", day, amount, impressions=1000))

    async def lead(self, lead_id: str, ad: str, stage: str = "new") -> None:
        async with tenant_session(self.sessions["app"], self.tenant) as session:
            ctx = TenantContext(self.tenant, session)
            added = await crm.add_lead(
                ctx,
                crm.NewLead("meta", lead_id, None, f"{lead_id}@x.test", None, {}, None, ad),
            )
            assert added
            if stage != "new":
                await crm.set_stage(ctx, added, stage, "test")

    async def sign(self, **changes: Any) -> None:
        now = datetime.now(UTC)
        terms = {
            "daily_cap": 20_000,
            "weekly_cap": 160_000,
            "monthly_cap": 700_000,
            "max_step_pct": 20,
            "cooldown_hours": 72,
            "offers": ["demo"],
            "locations": ["AU"],
            "mode": "autopilot",
            "watchdog_may_pause": True,
            "starts_at": now - timedelta(days=30),
            "ends_at": now + timedelta(days=300),
            **changes,
        }
        async with tenant_session(self.sessions["app"], self.tenant) as session:
            ctx = TenantContext(self.tenant, session)
            await mandates.sign(ctx, mandates.MandateTerms(**terms), "alice", "Alice")

    async def sync(self) -> None:
        await sync.sync(self.sessions["app"], self.tenant)

    async def guard(self) -> list[str]:
        results = await watchdog.run_once(self.sessions["watchdog"], self.meta)
        return results.get(self.tenant, [])

    async def rows(self, sql: str) -> list[tuple[Any, ...]]:
        async with self.sessions["admin"]() as session:
            return [tuple(r) for r in await session.execute(text(sql))]

    def status(self) -> str:
        return self.meta.things["100"].status


@pytest.fixture
async def world(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[World]:
    a, _ = tenants
    made = World(sessions, a)
    monkeypatch.setenv("VAULT_KEYS", json.dumps({"v1": "A" * 43 + "="}))
    monkeypatch.setenv("VAULT_KEY_ID", "v1")
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.setattr(sync, "simulated_account", made.meta)
    await install(sessions["app"], a, discover()["meta_ads"])
    ids = {"page_id": f"p{a}", "ad_account_id": "act_1"}
    await connect(sessions["admin"], a, ids, vault.Secret("sim"))
    async with sessions["admin"]() as session, session.begin():  # the warm-up is over
        await session.execute(text("UPDATE connections SET created_at = now() - interval '4 days'"))
    yield made


# ---- watchdog drill ----


async def test_watchdog_pauses_at_a_cap_with_no_optimiser_or_worker(world: World) -> None:
    """Nothing has synced or optimised: the watchdog reads Meta itself."""
    await world.sign(mode="shadow", daily_cap=5000, weekly_cap=50_000)
    world.spend("201", 4907)  # 92 is held back for what can be spent between two checks
    assert await world.guard() == [] and world.status() == "ACTIVE"
    world.spend("202", 1)
    assert await world.guard() == ["cap_daily"]
    assert world.status() == "PAUSED"
    assert await world.rows("SELECT action, target FROM audit_log WHERE actor = 'watchdog'") == [
        ("watchdog.paused", "act_1")
    ]


async def test_watchdog_pauses_again_if_someone_restarts_it(world: World) -> None:
    await world.sign(daily_cap=5000, weekly_cap=50_000)
    world.spend("201", 6000)
    await world.guard()
    world.meta.put(replace(world.meta.things["100"], status="ACTIVE"))
    await world.guard()
    assert world.status() == "PAUSED"


@pytest.mark.parametrize(("cap", "days_ago"), [("weekly_cap", 0), ("monthly_cap", 0)])
async def test_watchdog_weekly_and_monthly_caps(world: World, cap: str, days_ago: int) -> None:
    caps = {"daily_cap": 5000, "weekly_cap": 50_000, "monthly_cap": 90_000}
    await world.sign(**caps)
    world.spend("201", caps[cap], days_ago)
    assert cap.replace("_cap", "") in " ".join(await world.guard())
    assert world.status() == "PAUSED"


async def test_without_permission_the_watchdog_only_alerts_once(world: World) -> None:
    await world.sign(watchdog_may_pause=False, daily_cap=5000, weekly_cap=50_000)
    world.spend("201", 6000)
    await world.guard()
    await world.guard()
    assert world.status() == "ACTIVE"
    assert await world.rows("SELECT action FROM audit_log WHERE actor = 'watchdog'") == [
        ("watchdog.alert",)
    ]


async def test_pause_everything_pauses_the_ads(world: World) -> None:
    from core import killswitch

    await world.sign()
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await killswitch.engage(TenantContext(world.tenant, session), "alice", "stop")
    assert await world.guard() == ["client_pause"]
    assert world.status() == "PAUSED"


async def test_no_mandate_means_the_watchdog_touches_nothing(world: World) -> None:
    world.spend("201", 999_999)
    assert await world.guard() == [] and world.status() == "ACTIVE"


def test_watchdog_shares_no_product_or_policy_code() -> None:
    allowed = {
        "core.db",
        "core.vault",
        "core.contract",
        "core",
        "apps.watchdog.meta",
        "apps.watchdog.pause",
    }
    for path in Path("apps/watchdog").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module.split(".")[0] in ("core", "apps", "products"):
                assert node.module in allowed, f"{path}: {node.module}"
            if node.module == "core":
                assert {a.name for a in node.names} <= {"alerts", "audit", "redact", "vault"}


def test_live_writes_need_both_flags_and_the_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    monkeypatch.setenv("META_LIVE_READ", "1")
    monkeypatch.delenv("META_LIVE_WRITE", raising=False)
    assert not may_write_live("act_1")
    monkeypatch.setenv("META_LIVE_WRITE", "1")
    assert may_write_live("act_1") and not may_write_live("act_2")


async def test_live_guard_requests() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"spend": "12.34"}, {"spend": "0.66"}]})

    guard = LiveGuard(httpx.MockTransport(respond))
    token = vault.Secret("t")
    assert await guard.spend(token, "act_1", date(2026, 1, 1), date(2026, 1, 7)) == 1300
    await guard.pause(token, "100")
    assert seen[0].url.path == "/v27.0/act_1/insights" and seen[0].method == "GET"
    assert (seen[1].method, seen[1].url.path) == ("POST", "/v27.0/100")
    assert seen[1].url.params["status"] == "PAUSED"
    with pytest.raises(ValueError):
        await guard.pause(token, "../me")


# ---- sync, dashboard, optimiser ----


async def test_dashboard_numbers_match_the_account(world: World) -> None:
    world.spend("202", 8000)
    world.spend("201", 2000, days_ago=1)
    world.spend("201", 50_000, days_ago=20)  # outside the 7 day view
    await world.lead("l1", "202", "qualified")
    await world.lead("l2", "202", "booked")
    await world.lead("l3", "202")
    await world.sync()
    await world.sync()  # idempotent
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        got = await dashboard.summary(TenantContext(world.tenant, session), 7)
    assert (got["spend"], got["leads"], got["qualified"], got["bookings"]) == (10_000, 3, 2, 1)
    assert (got["cost_per_lead"], got["cost_per_qualified"]) == (3333, 5000)
    assert [(a["name"], a["spend"], a["leads"]) for a in got["ads"]] == [
        ("good", 8000, 3),
        ("dead", 2000, 0),
    ]


async def test_changes_made_by_hand_are_reported(world: World) -> None:
    await world.sync()
    world.meta.put(replace(world.meta.things["100"], daily_budget=9000))
    del world.meta.things["201"]
    await world.sync()
    assert await world.rows("SELECT target, after FROM audit_log WHERE actor = 'meta'") == [
        ("100", {"status": "ACTIVE", "daily_budget": 9000})
    ]
    assert await world.rows("SELECT effective_status FROM ad_objects WHERE meta_id = '201'") == [
        ("GONE",)
    ]


async def test_shadow_optimiser_records_and_changes_nothing(world: World) -> None:
    await world.sign()
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await session.execute(
            text("UPDATE product_installs SET settings = CAST(:s AS jsonb)"),
            {"s": json.dumps({"target_cpl_minor": T, "offer": "demo", "locations": ["AU"]})},
        )
    world.spend("201", 3 * T)
    await world.sync()
    before = dict(world.meta.things)
    await optimiser.optimise(world.sessions["app"], world.tenant)
    await optimiser.optimise(world.sessions["app"], world.tenant)  # one decision a day
    [(rule, target, mode, verdict, after)] = await world.rows(
        "SELECT rule, target, mode, verdict, after FROM decisions"
    )
    assert (rule, target, mode) == ("dead_ad", "201", "shadow")
    assert verdict["allowed"] is False and verdict["reasons"] == ["mode:shadow"]
    assert after == {"status": "PAUSED"}
    assert world.meta.things == before


# ---- rules ----


def campaign(**changes: Any) -> rules.Campaign:
    base = rules.Campaign(
        id="c",
        daily_budget=5000,
        age_days=30,
        leads_total=60,
        last7=rules.Window(spend=40_000, leads=10, qualified=4, frequency=1.5),
        previous7=rules.Window(spend=40_000, leads=10, qualified=4, frequency=1.5),
    )
    return replace(base, **changes)


def found(c: rules.Campaign, target: int | None = T) -> list[str]:
    return [p.rule for p in rules.propose(c, target, TH)]


def week(spend: int, leads: int, qualified: int = 4, frequency: float = 1.5) -> rules.Window:
    return rules.Window(spend, leads, qualified, frequency)


def test_scaling_rules() -> None:
    assert found(campaign()) == []  # on target
    [up] = rules.propose(campaign(last7=week(30_000, 10)), T, TH)
    assert (up.rule, up.new_budget) == ("scale_up", 6000)
    [down] = rules.propose(campaign(last7=week(60_000, 10)), T, TH)
    assert (down.rule, down.new_budget) == ("scale_down", 4000)
    assert found(campaign(last7=week(10_000, 0, 0))) == ["scale_down"]
    assert found(campaign(daily_budget=None, last7=week(30_000, 10))) == []


@pytest.mark.parametrize(
    ("age", "leads", "is_frozen"),
    [(6, 99, True), (7, 49, True), (7, 50, False), (21, 3, False)],
)
def test_learning_freeze(age: int, leads: int, is_frozen: bool) -> None:
    c = campaign(age_days=age, leads_total=leads, last7=week(30_000, 10))
    assert (found(c) == []) is is_frozen


def test_quality_guard_and_fatigue() -> None:
    cheap_but_poor = campaign(last7=week(20_000, 10, 1))
    assert found(cheap_but_poor) == ["quality_guard"]
    tired = campaign(last7=week(48_000, 9, 4, 2.5))
    assert "fatigue" in found(tired)


def test_ad_rules_apply_even_while_frozen() -> None:
    ads = [
        rules.Ad("dead", True, 3 * T, 0),
        rules.Ad("weak", True, 5 * T, 2),
        rules.Ad("ok", True, T, 1),
        rules.Ad("ok2", True, T, 1),
        rules.Ad("off", False, 9 * T, 0),
    ]
    young = campaign(age_days=1, ads=ads)
    assert [(p.rule, p.target) for p in rules.propose(young, T, TH)] == [
        ("dead_ad", "dead"),
        ("weak_ad", "weak"),
    ]
    two = campaign(age_days=1, ads=ads[1:3])
    assert found(two) == []  # never drop below two ads
    assert found(replace(young, ads=ads), None) == []  # no target: no cost rules


async def test_live_account_reader_parses_documented_fields() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/insights"):
            assert request.url.params["level"] == "ad"
            assert request.url.params["time_increment"] == "1"
            row = {
                "ad_id": "2",
                "campaign_id": "1",
                "date_start": "2026-01-01",
                "spend": "5339.5",
                "impressions": "361324",
                "frequency": "1.25",
            }
            return httpx.Response(200, json={"data": [row]})
        if path.endswith("/act_1"):
            account = {"account_status": 1, "currency": "AUD", "timezone_name": "Asia/Kolkata"}
            return httpx.Response(200, json=account)
        thing = {
            "id": "1",
            "name": "n",
            "status": "ACTIVE",
            "effective_status": "ACTIVE",
            "daily_budget": "5000",
        }
        return httpx.Response(200, json={"data": [thing]})

    live, token = LiveAccount(httpx.MockTransport(respond)), vault.Secret("t")
    assert (await live.account(token, "1")).timezone == "Asia/Kolkata"
    assert [o.daily_budget for o in await live.objects(token, "act_1")] == [5000, 5000, 5000]
    [row] = await live.insights(token, "act_1", date(2026, 1, 1), date(2026, 1, 1), "AUD")
    assert (row.spend, row.impressions) == (533_950, 361_324)
    with pytest.raises(ValueError):
        to_minor("1", "JPY")


def test_ads_are_judged_by_qualified_leads_once_there_are_enough() -> None:
    ads = [
        rules.Ad("cheap", True, 5 * T, 10, 1),  # cheap leads, few of them any good
        rules.Ad("dear", True, 5 * T, 5, 5),  # fewer leads, all qualified
        rules.Ad("best", True, 5 * T, 8, 6),
        rules.Ad("fine", True, 5 * T, 8, 6),
    ]
    young = campaign(age_days=1, ads=ads)
    assert [(p.rule, p.target) for p in rules.propose(young, T, TH)] == [("weak_ad", "cheap")]
    few = [replace(a, qualified=min(a.qualified, 1)) for a in ads]
    assert found(replace(young, ads=few)) == []  # too few to rank by: cost per lead decides


def test_an_ad_is_not_paused_for_leads_nobody_has_looked_at_yet() -> None:
    ads = [
        rules.Ad("new", True, 5 * T, 10, 0, undecided=10),
        rules.Ad("best", True, 5 * T, 8, 6),
        rules.Ad("fine", True, 5 * T, 8, 6),
    ]
    assert found(campaign(age_days=1, ads=ads)) == []
    decided = [replace(ads[0], undecided=0), *ads[1:]]
    assert [p.target for p in rules.propose(campaign(age_days=1, ads=decided), T, TH)] == ["new"]


def test_the_worst_ad_goes_first_when_only_one_may() -> None:
    ads = [
        rules.Ad("poor", True, 5 * T, 8, 2),
        rules.Ad("worst", True, 5 * T, 8, 0),
        rules.Ad("good", True, 5 * T, 8, 12),
    ]
    assert [p.target for p in rules.propose(campaign(age_days=1, ads=ads), T, TH)] == ["worst"]


async def test_watch_time_is_weighted_by_each_days_views(world: World) -> None:
    for days_ago, views, seconds in ((0, 10, 2), (1, 30, 6)):
        day = today() - timedelta(days=days_ago)
        actions = [
            {"action_type": "video_view", "value": str(views)},
            {"action_type": "video_avg_time_watched", "value": str(seconds)},
        ]
        world.meta.rows.append(Insight("202", "100", day, 100, actions=actions))
    await world.sync()
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        got = await dashboard.summary(TenantContext(world.tenant, session), 7)
    good = next(a for a in got["ads"] if a["id"] == "202")
    assert (good["video_views"], good["watch_seconds"]) == (40, 5.0)


async def test_message_conversations_are_counted_beside_their_ad(world: World) -> None:
    started = {"action_type": "onsite_conversion.messaging_conversation_started_7d", "value": "3"}
    world.meta.rows.append(Insight("202", "100", today(), 100, actions=[started]))
    await world.sync()
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        got = await dashboard.summary(TenantContext(world.tenant, session), 7)
    assert {a["id"]: a["messages"] for a in got["ads"]} == {"202": 3, "201": 0}
