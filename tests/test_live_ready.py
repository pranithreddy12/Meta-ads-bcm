"""Fixes asked for before the live test, 2026-12-24. Each test failed before its fix."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text

from apps.set_mode import set_mode
from apps.watchdog import main as watchdog
from apps.watchdog.meta import LiveGuard
from core import policy
from core.contract import CheckResult, TenantContext
from core.db import tenant_session
from core.vault import Secret
from products.meta_ads import launch, preflight
from products.meta_ads.meta.account import AdObject, Insight
from products.meta_ads.meta.client import Kind, MetaError, Status
from products.meta_ads.meta.write import LiveMeta
from simulator.meta import Fault
from tests.test_ads import World as AdsWorld
from tests.test_ads import world as ads_world
from tests.test_audit import alerts  # noqa: F401 - fixture
from tests.test_changes import budget, go, live, propose, room_to_write, state  # noqa: F401
from tests.test_launch import World, world  # noqa: F401 - fixture
from tests.test_policy import mandate
from tests.test_policy import reasons as gate_reasons

# The phase 3 world: one live campaign "100" and a simulated account.
ads = pytest.fixture(ads_world._get_wrapped_function())

# --- 1: operator kill switches -------------------------------------------------------------

SWITCHES = [("global", ""), ("product", "meta_ads"), ("account", "act_1")]
OTHERS = [("product", "followup"), ("account", "act_999")]


@pytest.fixture
async def operator(ads: AdsWorld) -> AsyncIterator[Any]:
    """Press a switch only the operator has. Released afterwards: it reaches every tenant."""

    async def press(scope: str, target: str) -> None:
        async with ads.sessions["admin"]() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO kill_switches (scope, target, reason, set_by, by_operator) "
                    "VALUES (:s, :t, 'test', 'operator', true)"
                ),
                {"s": scope, "t": target},
            )

    yield press
    async with ads.sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE kill_switches SET active = false WHERE by_operator"))


@pytest.mark.parametrize(("scope", "target"), SWITCHES, ids=[s for s, _ in SWITCHES])
async def test_the_watchdog_obeys_an_operator_switch(
    ads: AdsWorld, operator: Any, alerts: list[Any], scope: str, target: str
) -> None:
    await ads.sign(watchdog_may_pause=False)  # a stop asks no mandate
    await operator(scope, target)
    assert await ads.guard() == ["operator_stop"]
    assert ads.status() == "PAUSED" and not alerts
    assert await ads.guard() == ["operator_stop"]
    assert await ads.rows("SELECT action FROM audit_log WHERE actor = 'pause'") == [
        ("pause.confirmed",)
    ]


@pytest.mark.parametrize(("scope", "target"), OTHERS, ids=["other-product", "other-account"])
async def test_a_switch_for_something_else_leaves_the_ads_on(
    ads: AdsWorld, operator: Any, scope: str, target: str
) -> None:
    await ads.sign()
    await operator(scope, target)
    assert await ads.guard() == [] and ads.status() == "ACTIVE"


@pytest.mark.parametrize(("scope", "target"), SWITCHES, ids=[s for s, _ in SWITCHES])
async def test_an_operator_pause_that_is_not_confirmed_alerts_once(
    ads: AdsWorld,
    operator: Any,
    alerts: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    target: str,
) -> None:
    async def refused(token: Secret, campaign: str) -> None:
        raise httpx.HTTPError("Meta said no")

    monkeypatch.setattr(ads.meta, "pause", refused)
    await ads.sign()
    await operator(scope, target)
    await ads.guard()
    await ads.guard()
    assert ads.status() == "ACTIVE"
    assert [a.subject for a in alerts] == ["Pause NOT confirmed"]


async def test_the_operator_can_set_every_scope_from_the_command_line(
    ads: AdsWorld, operator: Any
) -> None:
    from core import killswitch

    for scope, target in SWITCHES:
        await killswitch.operator(ads.sessions["admin"], "on", "drill", scope, target)
    live = "SELECT scope, target FROM kill_switches WHERE active AND by_operator ORDER BY 1"
    assert await ads.rows(live) == [("account", "act_1"), ("global", ""), ("product", "meta_ads")]
    await killswitch.operator(ads.sessions["admin"], "off", "over", "account", "act_1")
    assert await ads.rows(live) == [("global", ""), ("product", "meta_ads")]

# --- 2: the Meta spend cap follows the month -----------------------------------------------

SYDNEY = ZoneInfo("Australia/Sydney")
MONTHLY = 700_000  # the launch world's monthly cap


def next_month() -> datetime:
    first = (datetime.now(SYDNEY).replace(day=28) + timedelta(days=4)).replace(day=1)
    return first.replace(hour=1, minute=0)


async def live_campaign(world: World) -> str:
    await world.launched()
    await world.run()
    return str(world.made(Kind.CAMPAIGN)[-1].id)


def spent(world: World, campaign: str, amount: int, day: date) -> None:
    world.account.rows.append(Insight("ad", campaign, day, amount, impressions=1000))


def cap(world: World, campaign: str) -> int:
    return int(world.meta.objects[campaign].details["spend_cap_minor"])


async def reset(world: World, now: datetime) -> None:
    from products.meta_ads import spend_caps

    await spend_caps.run(world.sessions["app"], world.tenant, now)


async def test_a_new_month_sets_the_cap_to_lifetime_spend_plus_what_is_allowed(
    world: World,
) -> None:
    one = await live_campaign(world)
    spent(world, one, 40_000, datetime.now(SYDNEY).date())
    await reset(world, next_month())
    assert cap(world, one) == 40_000 + MONTHLY - HELD
    [(spec,)] = await world.sql("SELECT spec FROM desired_objects WHERE kind = 'campaign'")
    assert spec["spend_cap_minor"] == 40_000 + MONTHLY - HELD
    writes = world.meta.writes
    await reset(world, next_month() + timedelta(days=1))
    assert world.meta.writes == writes, "nothing changed, so nothing is written"


async def test_a_second_campaign_takes_its_share_from_the_first(
    world: World,
) -> None:
    one = await live_campaign(world)
    two = await live_campaign(world)
    assert cap(world, one) + cap(world, two) <= MONTHLY
    spent(world, one, 30_000, next_month().date())
    await reset(world, next_month() + timedelta(days=1))
    left = MONTHLY - 30_000 - 2 * HELD
    assert (cap(world, one), cap(world, two)) == (30_000 + left // 2, left // 2)


async def test_a_failed_cap_update_keeps_the_old_cap_and_alerts_once(
    world: World,
    alerts: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one = await live_campaign(world)
    old = cap(world, one)
    spent(world, one, 40_000, datetime.now(SYDNEY).date())

    async def refused(*_: Any) -> None:
        raise MetaError("Meta said no")

    monkeypatch.setattr(world.meta, "set_spend_cap", refused, raising=False)
    await reset(world, next_month())
    await reset(world, next_month() + timedelta(minutes=30))
    assert cap(world, one) == old
    assert [a.subject for a in alerts] == ["Spend cap NOT updated"]


async def test_no_new_campaign_if_the_others_cannot_give_up_their_share(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = await live_campaign(world)

    async def refused(*_: Any) -> None:
        raise MetaError("Meta said no")

    monkeypatch.setattr(world.meta, "set_spend_cap", refused, raising=False)
    second = await world.launched()
    await world.run()
    status, why = await world.status(second)
    assert status == "blocked" and "spend cap" in why
    assert cap(world, one) == MONTHLY - HELD and len(world.made(Kind.CAMPAIGN)) == 1


async def test_the_live_client_sets_a_cap_and_reads_lifetime_spend() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"spend": "12.34"}], "success": True})

    meta = LiveMeta(Secret("t"), "1", httpx.MockTransport(answer))
    await meta.set_spend_cap("55", 12_345)
    assert await meta.lifetime_spend("55", "AUD") == 1234
    assert (seen[0].method, seen[0].url.path[-3:]) == ("POST", "/55")
    assert b"spend_cap=12345" in seen[0].content
    assert seen[1].url.path.endswith("/55/insights")
    assert seen[1].url.params["date_preset"] == "maximum"


# --- 4: stops and cuts go first and never expire silently ----------------------------------
# room_to_write (imported) lifts the daily write limit that the launch uses up.


def second_campaign(world: World) -> str:
    world.account.put(AdObject("300", "campaign", "theirs", "ACTIVE", "ACTIVE", None, 5000))
    return "300"


def an_ad(world: World) -> str:
    return next(o.id for o in world.account.things.values() if o.kind == "ad")


async def test_a_cut_goes_before_a_raise(world: World) -> None:
    one = await live(world)
    two = second_campaign(world)
    up = await propose(world, one, "autopilot", 6000)
    down = await propose(world, two, "autopilot", 4000)
    world.meta.faults = [Fault.REFUSED]  # whichever is written first meets it
    await go(world)
    waits = dict(await world.sql("SELECT id, not_before > created_at FROM changes"))
    assert waits[down] and not waits[up], "the cut was not the one written first"


@pytest.mark.parametrize("stop", [None, 4000], ids=["pause", "cut"])
async def test_no_raise_while_a_stop_or_cut_waits_to_be_retried(
    world: World, stop: int | None
) -> None:
    one = await live(world)
    target = an_ad(world) if stop is None else second_campaign(world)
    first = await propose(world, target, "autopilot", stop)
    up = await propose(world, one, "autopilot", 6000)
    world.meta.faults = [Fault.REFUSED]
    await go(world)
    await go(world)  # the retry is not due yet
    assert (await state(world, first))[0] == "approved"
    assert (await state(world, up))[0] == "approved" and budget(world, one) == 5000
    await go(world, minutes=2)
    assert (await state(world, first))[0] == (await state(world, up))[0] == "applied"


@pytest.mark.parametrize("stop", [None, 4000], ids=["pause", "cut"])
async def test_an_overdue_stop_or_cut_is_still_done_and_reported(
    world: World, alerts: list[Any], stop: int | None
) -> None:
    one = await live(world)
    target = an_ad(world) if stop is None else one
    late = await propose(world, target, "autopilot", stop, expires_hours=-1)
    world.meta.faults = [Fault.REFUSED]
    await go(world)
    await go(world, minutes=2)
    assert (await state(world, late))[0] == "applied"
    assert [a.subject for a in alerts] == ["A pause or budget cut is overdue"]


@pytest.mark.parametrize("stop", [None, 4000], ids=["pause", "cut"])
async def test_an_unanswered_stop_or_cut_expires_loudly(
    world: World, alerts: list[Any], stop: int | None
) -> None:
    one = await live(world)
    await world.sign(mode="supervised")
    target = an_ad(world) if stop is None else one
    ignored = await propose(world, target, "supervised", stop, expires_hours=-1)
    await go(world)
    assert (await state(world, ignored))[0] == "expired"
    assert [a.subject for a in alerts] == ["A pause or budget cut expired unanswered"]
    assert await world.sql("SELECT 1 FROM audit_log WHERE action = 'optimiser.expired'")


async def test_a_raise_never_replaces_an_open_cut(world: World) -> None:
    one = await live(world)
    down = await propose(world, one, "autopilot", 4000)
    with pytest.raises(ValueError):  # propose() finds no row for the raise
        await propose(world, one, "autopilot", 6000)
    assert (await state(world, down))[0] == "approved"


async def test_a_replaced_change_is_on_the_record(world: World) -> None:
    one = await live(world)
    await propose(world, one, "autopilot", 4000)
    await propose(world, one, "autopilot", 3000)
    assert await world.sql("SELECT 1 FROM audit_log WHERE action = 'optimiser.replaced'")


@pytest.mark.parametrize("stop", [None, 4000], ids=["pause", "cut"])
async def test_a_stop_or_cut_that_is_refused_alerts(
    world: World, alerts: list[Any], stop: int | None
) -> None:
    one = await live(world)
    target = an_ad(world) if stop is None else one
    change = await propose(world, target, "autopilot", stop)
    await set_mode(world.sessions["admin"], world.sessions["app"], world.tenant, "shadow")
    await go(world)
    assert (await state(world, change))[0] == "blocked"
    assert [a.subject for a in alerts] == ["A pause or budget cut was not done"]

# --- 5: shadow mode is always allowed ------------------------------------------------------


@pytest.mark.parametrize("how", ["failing", "unanswerable"])
async def test_moving_to_shadow_needs_no_preflight(
    world: World, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    async def checks(_: Any) -> list[Any]:
        if how == "unanswerable":
            raise httpx.HTTPError("Meta is down")
        return [CheckResult("payment_method", False, "no card")]

    monkeypatch.setattr(preflight, "run", checks)
    admin, app = world.sessions["admin"], world.sessions["app"]
    await set_mode(admin, app, world.tenant, "shadow")
    assert await world.sql("SELECT mode FROM product_installs") == [("shadow",)]
    for up in ("supervised", "autopilot"):
        with pytest.raises((ValueError, httpx.HTTPError)):
            await set_mode(admin, app, world.tenant, up)
    assert await world.sql("SELECT mode FROM product_installs") == [("shadow",)]

# --- the commands behind live test stages A and C ------------------------------------------


async def test_stage_a_reads_everything_and_writes_nothing(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    from apps import live_test

    writes = world.meta.writes
    await live_test.check(world.sessions["app"], world.tenant)
    said = capsys.readouterr().out
    for name in ("token_and_permissions", "asset_roles", "currency_timezone", "spend this month"):
        assert name in said
    assert world.meta.writes == writes


async def test_stage_c_creates_paused_compares_and_deletes(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    from apps import live_test

    switched: list[Status] = []
    change = world.meta.set_status

    async def watched(object_id: str, status: Status) -> None:
        switched.append(status)
        await change(object_id, status)

    world.meta.set_status = watched  # type: ignore[method-assign]
    await live_test.paused(world.sessions["app"], world.tenant, await world.plan(), 5000)
    said = capsys.readouterr().out
    assert said.count("matches") == 7 and "deleted" in said
    assert switched == [] and world.made(Kind.CAMPAIGN) == []
    [(status, error)] = await world.sql("SELECT status, error FROM launches")
    assert (status, error) == ("blocked", "live test: created paused, compared, deleted")
    await world.run()  # the worker's job must not pick it up and switch it on
    assert not world.delivering()


async def test_nothing_is_left_behind_by_stage_c(world: World, alerts: list[Any]) -> None:
    from apps import live_test
    from products.meta_ads import spend_caps

    await live_test.paused(world.sessions["app"], world.tenant, await world.plan(), 5000)
    [(launch_id,)] = await world.sql("SELECT id FROM launches")
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        assert not await launch.retry(ctx, launch_id, "alice"), "it could be switched on"
        results = await preflight.run(ctx)
    assert [r.name for r in results if not r.ok] == []
    await spend_caps.run(world.sessions["app"], world.tenant)
    assert not alerts

# --- 3: a reserve for late reporting and daily overspend -----------------------------------
# A $50 budget, 1.75x overspend, a day of reporting delay and 15 minutes between checks.

HELD = 8842  # for a week or a month: 5000 x 1.75 x (1 day + 15 minutes)
HELD_TODAY = 92  # for today: 5000 x 1.75 x 15 minutes; a day's delay cannot be held for a day


@pytest.mark.parametrize(
    ("name", "caps", "cap", "held"),
    [  # daily, weekly, monthly; the one under test is the lowest that can be
        ("daily", (20_000, 30_000, 30_000), 20_000, HELD_TODAY),
        ("weekly", (20_000, 20_000, 30_000), 20_000, HELD),
        ("monthly", (30_000, 30_000, 30_000), 30_000, HELD),
    ],
)
async def test_the_watchdog_stops_short_of_each_cap(
    ads: AdsWorld, name: str, caps: tuple[int, int, int], cap: int, held: int
) -> None:
    await ads.sign(daily_cap=caps[0], weekly_cap=caps[1], monthly_cap=caps[2])
    ads.spend("201", cap - held - 1)
    assert f"cap_{name}" not in await ads.guard()
    ads.spend("202", 1)
    assert f"cap_{name}" in await ads.guard()
    assert ads.status() == "PAUSED"


async def test_only_budgets_that_are_running_are_reserved_for(ads: AdsWorld) -> None:
    await ads.sign(daily_cap=20_000, weekly_cap=20_000, monthly_cap=20_000)
    ads.meta.put(AdObject("300", "campaign", "off", "PAUSED", "PAUSED", None, 500_000))
    ads.spend("201", 100)
    assert await ads.guard() == []


@pytest.mark.parametrize(
    ("reason", "changes"),
    [
        # 3600 a day can spend 6300 today and 31,500 to the end of Meta's week.
        ("cap:daily", {"daily_cap": 6_300}),
        ("cap:weekly", {"weekly_cap": 40_000}),
    ],
)
def test_the_gate_leaves_room_for_the_reserve(reason: str, changes: dict[str, int]) -> None:
    assert reason in gate_reasons(mandate=mandate(**changes))


async def test_the_meta_cap_holds_the_reserve_back(world: World) -> None:
    one = await live_campaign(world)
    assert cap(world, one) == MONTHLY - HELD


def test_the_watchdog_and_the_gate_reserve_by_the_same_numbers() -> None:
    config = policy.load_config()
    assert watchdog.thresholds() | {
        "overspend": config.daily_overspend,
        "report_lag_hours": config.report_lag_hours,
        "check_minutes": config.check_minutes,
    } == watchdog.thresholds()


async def test_the_watchdog_reads_running_daily_budgets_from_meta() -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path.rsplit("/", 1)[-1])
        if seen[-1] == "campaigns":
            data = [
                {"id": "1", "status": "ACTIVE", "daily_budget": "5000"},
                {"id": "2", "status": "PAUSED", "daily_budget": "9000"},
                {"id": "3", "status": "ACTIVE"},  # budgets on its ad sets
            ]
        else:
            data = [
                {"id": "4", "status": "ACTIVE", "campaign_id": "3", "daily_budget": "700"},
                {"id": "5", "status": "PAUSED", "campaign_id": "3", "daily_budget": "800"},
                {"id": "6", "status": "ACTIVE", "campaign_id": "2", "daily_budget": "900"},
            ]
        return httpx.Response(200, json={"data": data})

    guard = LiveGuard(httpx.MockTransport(answer))
    assert await guard.daily_budgets(Secret("t"), "act_1") == 5700
