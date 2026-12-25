"""Phase 6: approvals, hand changes and forced failures on the change queue."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from apps.set_mode import set_mode
from core import killswitch, policy, vault
from core.contract import ActionKind, ProposedAction, TenantContext
from core.db import tenant_session
from products.meta_ads import changes, reconcile
from products.meta_ads.meta.write import LiveMeta
from simulator.meta import Fault
from tests.test_launch import World, world  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def room_to_write(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The launch itself uses up today's write limit; lift it except where that is the point."""
    if "daily_limit" in request.node.name:
        return
    config = policy.load_config().model_copy(
        update={"write_pace_seconds": 0, "max_writes_per_day": 1000}
    )
    if "world" in request.fixturenames:
        request.getfixturevalue("world")  # it patches load_config too, so patch after it
    monkeypatch.setattr(policy, "load_config", lambda: config)


async def live(w: World) -> str:
    """A launched campaign under an autopilot mandate (version 2); returns its id."""
    await w.sign(mode="autopilot")
    await w.launched()
    await w.run()
    [campaign] = [o for o in w.account.things.values() if o.kind == "campaign"]
    return campaign.id


async def propose(
    w: World, target: str, mode: str, budget: int | None = 6000, expires_hours: int = 24
) -> UUID:
    """What the optimiser queues: a raise, or a pause when budget is None."""
    action = ProposedAction(
        name="pause" if budget is None else "set_budget",
        kind=ActionKind.REDUCE_RISK if budget is None else ActionKind.SPEND,
        target=target,
        account_id="act_1",
        mandate_version=2,
        daily_budget_minor=budget,
        offer="demo",
        locations=("AU",),
    )
    [(decision,)] = await w.sql(
        "INSERT INTO decisions (tenant_id, rule, target, day, inputs, reason) VALUES "
        "(:t, :r, :x, current_date, '{}', 'because') RETURNING id",
        r=uuid4().hex, x=target,
    )
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        await changes.queue(
            TenantContext(w.tenant, session),
            decision,
            action,
            None if budget is None else 5000,
            "Leads are cheap.",
            mode,
            datetime.now(UTC) + timedelta(hours=expires_hours),
        )
    [(change,)] = await w.sql("SELECT id FROM changes WHERE decision_id = :d", d=decision)
    return UUID(str(change))


async def click(w: World, change: UUID, approve: bool = True) -> bool:
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        return await changes.answer(TenantContext(w.tenant, session), change, approve, "alice")


async def go(w: World, minutes: int = 0) -> None:
    now = datetime.now(UTC) + timedelta(minutes=minutes)
    await changes.run(w.sessions["app"], w.tenant, now)


async def state(w: World, change: UUID) -> tuple[str, str]:
    [(status, error)] = await w.sql("SELECT status, error FROM changes WHERE id = :id", id=change)
    return status, error or ""


def budget(w: World, campaign: str) -> int | None:
    return w.account.things[campaign].daily_budget


async def test_supervised_waits_for_one_click(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    await set_mode(world.sessions["admin"], world.sessions["app"], world.tenant, "supervised")
    change = await propose(world, campaign, "supervised")
    writes = world.meta.writes
    await go(world)
    assert (await state(world, change))[0] == "pending" and world.meta.writes == writes
    assert await click(world, change)
    assert not await click(world, change)  # once
    await go(world)
    await go(world)
    assert await state(world, change) == ("applied", "")
    assert budget(world, campaign) == 6000 and world.meta.writes == writes + 1
    await reconcile.reconcile(world.sessions["app"], world.tenant)
    for action in ("reconcile.drift", "meta.changed"):  # our own change is not "by hand"
        assert await world.sql("SELECT 1 FROM audit_log WHERE action = :a", a=action) == []


async def test_a_rejected_or_old_change_is_never_applied(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    await set_mode(world.sessions["admin"], world.sessions["app"], world.tenant, "supervised")
    rejected = await propose(world, campaign, "supervised")
    assert await click(world, rejected, approve=False)
    old = await propose(world, campaign, "supervised", expires_hours=-1)
    assert not await click(world, old)
    await go(world)
    assert (await state(world, old))[0] == "expired"
    assert budget(world, campaign) == 5000


async def test_a_newer_decision_replaces_the_open_one(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    first = await propose(world, campaign, "autopilot", 6000)
    second = await propose(world, campaign, "autopilot", 4000)
    await go(world)
    assert (await state(world, first))[0] == "expired"
    assert (await state(world, second))[0] == "applied" and budget(world, campaign) == 4000


async def test_a_budget_changed_by_hand_is_left_alone(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    change = await propose(world, campaign, "autopilot")
    world.account.put(replace(world.account.things[campaign], daily_budget=4500))
    await go(world)
    assert (await state(world, change))[0] == "stale" and budget(world, campaign) == 4500


async def test_a_timeout_after_the_write_is_not_applied_twice(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    change = await propose(world, campaign, "autopilot")
    writes = world.meta.writes
    world.meta.faults = [Fault.TIMEOUT_AFTER_SUCCESS]
    await go(world)
    assert (await state(world, change))[0] == "approved"
    await go(world, minutes=2)
    assert (await state(world, change))[0] == "applied"
    assert budget(world, campaign) == 6000 and world.meta.writes == writes + 1


async def test_pause_everything_stops_queued_raises_but_not_pauses(  # noqa: F811
    world: World,  # noqa: F811
) -> None:
    campaign = await live(world)
    ad = next(o.id for o in world.account.things.values() if o.kind == "ad")
    raise_ = await propose(world, campaign, "autopilot")
    stop = await propose(world, ad, "autopilot", None)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await killswitch.engage(TenantContext(world.tenant, session), "alice", "stop")
    await go(world)
    status, why = await state(world, raise_)
    assert status == "blocked" and "kill_switch" in why
    assert (await state(world, stop))[0] == "applied"
    assert budget(world, campaign) == 5000 and world.account.things[ad].status == "PAUSED"
    await reconcile.reconcile(world.sessions["app"], world.tenant)
    assert await world.sql("SELECT 1 FROM audit_log WHERE action = 'reconcile.drift'") == []


async def test_three_errors_stop_raises_until_the_operator_looks(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    change = await propose(world, campaign, "autopilot")
    world.meta.faults = [Fault.RATE_LIMIT] * 3
    for minutes in (0, 20, 40):
        await go(world, minutes)
    assert (await state(world, change))[0] == "failed"
    blocked = await propose(world, campaign, "autopilot")
    await go(world, 60)
    assert "queue_stopped" in (await state(world, blocked))[1]
    await set_mode(
        world.sessions["admin"], world.sessions["app"], world.tenant, "autopilot", reviewed=True
    )
    again = await propose(world, campaign, "autopilot")
    await go(world, 80)
    assert (await state(world, again))[0] == "applied"


async def test_a_restricted_account_gets_no_write(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    change = await propose(world, campaign, "autopilot")
    world.meta.restricted.add("act_1")
    await go(world)
    assert await state(world, change) == ("blocked", "the ad account is restricted")
    assert budget(world, campaign) == 5000


async def test_shadow_mode_blocks_even_a_queued_change(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    change = await propose(world, campaign, "autopilot")
    await set_mode(world.sessions["admin"], world.sessions["app"], world.tenant, "shadow")
    await go(world)
    assert "mode:shadow" in (await state(world, change))[1]
    assert budget(world, campaign) == 5000


async def test_the_daily_limit_holds_after_a_launch(world: World) -> None:  # noqa: F811
    campaign = await live(world)
    change = await propose(world, campaign, "autopilot")
    await go(world)
    assert "writes:daily_limit" in (await state(world, change))[1]
    assert budget(world, campaign) == 5000


async def test_live_budget_write() -> None:
    seen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request.content.decode())
        return httpx.Response(200, json={"success": True})

    meta = LiveMeta(vault.Secret("t"), "77", httpx.MockTransport(respond))
    await meta.set_budget("9", 6000)
    assert "daily_budget=6000" in seen[0]
