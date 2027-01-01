"""The brain: it picks from a menu, says why, and the mode decides how far the pick goes."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from uuid import UUID

import pytest
from httpx import AsyncClient

from core import ai
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import launch, optimiser, posts, research, strategy, turns
from simulator.page import SimulatedPage
from tests.test_act import (  # noqa: F401 - fixture
    NEW,
    added,
    advised,
    click,
    grown,
    queued,
    real,
    room_to_write,
    write,
)
from tests.test_act import go as settle
from tests.test_advise import PAUSE
from tests.test_api import auth, client, make_tenant  # noqa: F401
from tests.test_launch import World, world  # noqa: F401 - fixture
from tests.test_strategy import Planner, draft, go, ready, sign, sql


def pick(**change: object) -> dict[str, object]:
    return {
        "step": "make_plan",
        "reason": "There is no plan for this month yet.",
        "ask": "",
        "look_again_days": 0,
        **change,
    }


async def think(sessions: dict[str, Sessions], tenant: UUID) -> object:
    async with tenant_session(sessions["app"], tenant) as session:
        assert await turns.request(TenantContext(tenant, session), "test")
    await turns.run(sessions["app"], tenant)
    [row] = await sql(
        sessions,
        "SELECT * FROM brain_turns WHERE tenant_id = :t ORDER BY created_at DESC LIMIT 1",
        t=tenant,
    )
    return row


@pytest.mark.parametrize(
    "bad",
    [
        {"step": "launch_everything"},
        {"reason": "It will bring 9,999 leads."},
        {"reason": "See https://rival.example/"},
        {"ask": "A clip", "step": "wait"},
        {"step": "ask_owner"},
    ],
)
def test_a_pick_outside_the_rules_is_refused(bad: dict[str, object]) -> None:
    menu = {"make_plan": "Plan", "ask_owner": "Ask", "wait": "Wait"}
    assert not turns.problems(turns.Pick.model_validate(pick()), menu, {})
    assert turns.problems(turns.Pick.model_validate(pick(**bad)), menu, {})


async def test_in_shadow_a_turn_is_written_down_and_nothing_else_happens(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = tenants
    await ready(sessions, a)
    claude = Planner(pick())
    monkeypatch.setattr(ai, "backend", claude)
    touched = ("strategies", "ad_plans", "launches", "posts", "reels", "changes", "diagnoses")

    async def state() -> list[list[str]]:
        return [sorted(map(str, await sql(sessions, f"SELECT * FROM {t}"))) for t in touched]

    before = await state()
    row = await think(sessions, a)
    assert (row.status, row.step, row.error) == ("done", "make_plan", None)  # type: ignore[attr-defined]
    assert await state() == before
    [sent] = claude.seen
    assert {"make_plan", "make_ads", "ask_owner", "wait"} <= set(sent["menu"])
    assert "launch_ads" not in sent["menu"]  # nothing is ready to launch
    assert "private.example" not in str(sent)

    async def waiting() -> int:
        await turns.wake(sessions["app"], a)
        return len(await sql(sessions, "SELECT 1 FROM brain_turns WHERE status = 'wanted'"))

    assert await waiting() == 0  # nothing happened since
    await sql(sessions, "INSERT INTO research_runs (tenant_id, status) VALUES (:t, 'failed')", t=a)
    assert await waiting() == 1
    await turns.run(sessions["app"], a)
    assert claude.seen[-1]["past_turns"][0]["step"] == "make_plan"


async def test_advice_not_yet_carried_out_is_on_the_menu(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    await ready(sessions, a)
    await sql(
        sessions,
        "WITH d AS (INSERT INTO diagnoses (tenant_id, week, status) "
        "VALUES (:t, current_date, 'ready') RETURNING id) "
        "INSERT INTO recommendations (tenant_id, diagnosis_id, action, content, allowed) "
        "SELECT :t, d.id, x.action, jsonb_build_object('summary', x.action), true "
        "FROM d, (VALUES ('pause'), ('fix_tracking')) AS x(action)",
        t=a,
    )
    async with tenant_session(sessions["app"], a) as session:
        _, menu, _, _ = await turns.look(TenantContext(a, session))
    assert [v for k, v in menu.items() if k.startswith("do_")] == ["Carry out: pause"]


async def test_it_looks_only_so_often(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    for _ in range(turns.MOST_A_DAY):
        async with tenant_session(sessions["app"], a) as session:
            assert await turns.request(TenantContext(a, session), "test")
        await sql(sessions, "UPDATE brain_turns SET status = 'done'")
    async with tenant_session(sessions["app"], a) as session:
        assert await turns.request(TenantContext(a, session), "test") is None


async def test_the_page(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = await make_tenant(client, "alice", "A")
    url, me = f"/tenants/{tenant}/turns", auth("alice")
    monkeypatch.setattr(ai, "backend", None)
    assert (await client.post(url, headers=me)).status_code == 409  # AI is off
    monkeypatch.setattr(ai, "backend", Planner(pick(step="ask_owner", ask="A clip of the work")))
    assert (await client.post(url, headers=me)).status_code == 409  # not installed
    await ready(sessions, UUID(tenant))
    assert (await client.post(url, headers=me)).status_code == 202
    assert (await client.post(url, headers=me)).status_code == 409  # one at a time
    await turns.run(sessions["app"], UUID(tenant))
    [turn] = (await client.get(url, headers=me)).json()["turns"]
    assert turn["step"] == "Ask the owner for something you need"
    assert turn["ask"] == "A clip of the work" and turn["could"]


async def allow(sessions: dict[str, Sessions], tenant: UUID, mode: str) -> None:
    """Both halves of the mode: the owner's signature and the operator's setting."""
    await sign(sessions, tenant, mode=mode)
    await sql(
        sessions, "UPDATE product_installs SET mode = :m WHERE tenant_id = :t", m=mode, t=tenant
    )


async def settings_of(sessions: dict[str, Sessions], tenant: UUID) -> dict[str, object]:
    [(got,)] = await sql(
        sessions, "SELECT settings FROM product_installs WHERE tenant_id = :t", t=tenant
    )
    return dict(got)


async def test_on_autopilot_it_goes_from_setup_to_new_ads_by_itself(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = tenants
    await ready(sessions, a)
    await allow(sessions, a, "autopilot")
    claude = Planner(pick(), draft(), pick(step="choose_1"), pick(step="make_ads"))
    monkeypatch.setattr(ai, "backend", claude)
    assert (await think(sessions, a)).content["did"] == "done"  # type: ignore[attr-defined]
    await strategy.run(sessions["app"], a)
    assert (await think(sessions, a)).content["did"] == "done"  # type: ignore[attr-defined]
    assert (await settings_of(sessions, a))["target_cpl_minor"] == 8_400
    assert (await think(sessions, a)).content["did"] == "done"  # type: ignore[attr-defined]
    [(ads, status)] = await sql(sessions, "SELECT ads, status FROM ad_plans")
    assert 2 <= ads <= 10 and status == "requested"
    assert await sql(sessions, "SELECT 1 FROM launches") == []  # launching stays the owner's


@pytest.mark.parametrize(
    "mode, did", [("supervised", "waiting"), ("shadow", "suggested"), ("autopilot", "done")]
)
async def test_the_mode_decides_how_far_a_pick_goes(
    sessions: dict[str, Sessions],
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    did: str,
) -> None:
    a, _ = tenants
    await ready(sessions, a)
    await allow(sessions, a, mode)
    monkeypatch.setattr(ai, "backend", Planner(draft(), pick(step="choose_0")))
    await go(sessions, a)
    row = await think(sessions, a)
    assert row.content["did"] == did, row.content  # type: ignore[attr-defined]
    [(chosen,)] = await sql(sessions, "SELECT chosen FROM strategies")
    assert (chosen is not None) == (did == "done")


async def test_an_advised_pause_waits_or_runs_by_the_mode(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    for mode, did, changes_made in (("supervised", "waiting", 0), ("autopilot", "done", 1)):
        if mode == "supervised":
            await grown(world)
            await advised(world, PAUSE)
        else:
            await world.sign(mode=mode)
        monkeypatch.setattr(ai, "backend", Planner(pick(step="do_0")))
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            assert await turns.request(TenantContext(world.tenant, session), "test")
        await turns.run(world.sessions["app"], world.tenant)
        [(content,)] = await world.sql(
            "SELECT content FROM brain_turns ORDER BY created_at DESC LIMIT 1"
        )
        assert content["did"] == did, content
        assert len(await queued(world)) == changes_made


async def test_where_claude_decides_the_daily_rules_do_not_raise(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world, "autopilot")
    raises = (
        "SELECT 1 FROM changes c JOIN decisions d ON d.id = c.decision_id WHERE d.rule = 'scale_up'"
    )
    monkeypatch.setattr(ai, "backend", Planner())
    await optimiser.optimise(world.sessions["app"], world.tenant)
    assert await world.sql("SELECT 1 FROM decisions WHERE rule = 'scale_up'")
    assert await world.sql(raises) == []
    await world.sql("DELETE FROM decisions")
    monkeypatch.setattr(ai, "backend", None)
    await optimiser.optimise(world.sessions["app"], world.tenant)
    assert await world.sql(raises)


def test_a_timer_runs_only_where_claude_does_not_decide() -> None:
    from products.meta_ads.product import product

    jobs = {j.name: j.run for j in product.jobs()}
    assert {"monthly_plan", "weekly_advice", "rounds", "wake_brain", "think"} <= set(jobs)
    assert jobs["monthly_plan"] is not strategy.monthly


async def carried(w: World, monkeypatch: pytest.MonkeyPatch, step: str) -> str:
    monkeypatch.setattr(ai, "backend", Planner(pick(step=step)))
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        assert await turns.request(TenantContext(w.tenant, session), "test")
    await turns.run(w.sessions["app"], w.tenant)
    [(content,)] = await w.sql("SELECT content FROM brain_turns ORDER BY created_at DESC LIMIT 1")
    assert content["did"], content
    return str(content["did"])


async def drafts(w: World) -> None:
    for source in ("ai", "user"):
        await w.sql(
            "INSERT INTO posts (tenant_id, source, body, publish_at) VALUES (:t, :s, :s, now())",
            s=source,
        )


async def post_states(w: World) -> dict[str, str]:
    return dict(await w.sql("SELECT source, status FROM posts"))


async def test_nothing_goes_out_alone_before_the_owner_has_launched(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.sign(mode="autopilot")
    await drafts(world)
    await world.plan(2)
    assert await carried(world, monkeypatch, "publish_posts") == "waiting"
    assert await carried(world, monkeypatch, "launch_ads") == "waiting"
    assert await post_states(world) == {"ai": "draft", "user": "draft"}
    assert await world.sql("SELECT 1 FROM launches") == []


async def test_after_the_owners_first_launch_autopilot_releases(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world, "autopilot")
    await drafts(world)
    await world.plan(2)
    assert await carried(world, monkeypatch, "publish_posts") == "done"
    # The owner's own draft stays theirs.
    assert await post_states(world) == {"ai": "scheduled", "user": "draft"}
    assert await carried(world, monkeypatch, "launch_ads") == "done"
    [(by, budget)] = await world.sql(
        "SELECT approved_by, daily_budget FROM launches WHERE status = 'requested'"
    )
    assert by == "brain" and 0 < budget <= 20_000
    await world.run()
    assert await world.sql("SELECT count(*) FROM launches WHERE status = 'live'") == [(2,)]


async def test_supervised_releases_nothing_however_often_the_owner_launched(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world)
    await drafts(world)
    assert await carried(world, monkeypatch, "publish_posts") == "waiting"
    assert await post_states(world) == {"ai": "draft", "user": "draft"}


async def test_a_rounds_new_ads_go_out_alone_only_when_trusted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world, "autopilot")
    [one] = await advised(world, NEW)
    assert await click(world, one) == ""
    real_ask = ai.ask
    await write(world, monkeypatch)
    monkeypatch.setattr(ai, "ask", real_ask)
    await settle(world)
    assert (await added(world))[0] == "waiting"
    # A round's plan is never offered as a campaign of its own.
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        _, menu, _, _ = await turns.look(TenantContext(world.tenant, session))
    assert "release_new_ads" in menu and "launch_ads" not in menu
    assert await carried(world, monkeypatch, "release_new_ads") == "done"
    assert (await added(world))[0] in ("approved", "replacing")


async def test_a_pretend_launch_earns_no_trust_with_real_money(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world, "autopilot")

    async def trusted() -> bool:
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            return await launch.owner_has_launched(TenantContext(world.tenant, session))

    assert await trusted()
    real(monkeypatch, True)
    monkeypatch.setenv("META_CLAUDE_AD_ACCOUNTS", "act_1")
    assert not await trusted()
    await world.sql("UPDATE launches SET real = true")  # as one the owner approved for real
    assert await trusted()


@pytest.mark.parametrize("still_trusted", [True, False])
async def test_what_claude_approved_is_checked_again_before_it_goes_out(
    world: World, monkeypatch: pytest.MonkeyPatch, still_trusted: bool
) -> None:
    page = SimulatedPage()
    monkeypatch.setattr(posts, "publisher", page)
    await grown(world, "autopilot")
    await drafts(world)
    await world.plan(2)
    assert await carried(world, monkeypatch, "publish_posts") == "done"
    assert await carried(world, monkeypatch, "launch_ads") == "done"
    if not still_trusted:
        await allow(world.sessions, world.tenant, "supervised")

    await posts.publish(world.sessions["app"], world.tenant)
    await world.run()

    assert len(page.posts) == (1 if still_trusted else 0)
    assert (await post_states(world))["ai"] == ("published" if still_trusted else "draft")
    [(status,)] = await world.sql("SELECT status FROM launches ORDER BY created_at DESC LIMIT 1")
    assert status == ("live" if still_trusted else "blocked")


async def test_ads_that_cannot_launch_do_not_stop_new_ones(world: World) -> None:
    await grown(world, "autopilot")
    await world.plan(2)
    for key in research.NEEDED:  # writing ads needs to know these
        await world.sql(
            "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_at) VALUES "
            "(:t, :k, '\"families\"', 'test', now()) ON CONFLICT (tenant_id, key) DO UPDATE "
            "SET confirmed_at = now()",
            k=key,
        )

    async def menu() -> dict[str, str]:
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            return (await turns.look(TenantContext(world.tenant, session)))[1]

    fresh = await menu()
    assert "launch_ads" in fresh and "make_ads" not in fresh
    await world.sql("UPDATE ad_plans SET created_at = now() - interval '30 days'")
    old = await menu()
    assert "launch_ads" in old and "make_ads" in old  # nobody launched them: write more
    await world.sql(
        "UPDATE ad_plans SET content = jsonb_set(content, '{offer}', to_jsonb(id::text))"
    )
    assert "launch_ads" not in await menu()


async def test_a_round_that_did_not_start_is_not_called_done(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world, "autopilot")

    async def nothing(*args: object) -> None: ...

    monkeypatch.setattr(ai, "backend", Planner(pick()))
    monkeypatch.setattr(turns.act, "propose", nothing)
    result = await turns.carry_out(world.sessions["app"], world.tenant, "new_round", None)
    assert result[:2] == ("refused", "no new round could be started")


async def test_it_remembers_why_a_step_was_refused_and_what_it_asked(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    await ready(sessions, a)
    await sql(
        sessions,
        "INSERT INTO brain_turns (tenant_id, woke, status, step, reason, content) VALUES "
        "(:t, 'x', 'done', 'ask_owner', 'r', "
        '\'{"did": "refused", "why_not": "no room", "ask": "a clip"}\')',
        t=a,
    )
    async with tenant_session(sessions["app"], a) as session:
        told, _, _, _ = await turns.look(TenantContext(a, session))
    [past] = told["past_turns"]
    assert (past["outcome"], past["why_not"], past["asked_owner"]) == (
        "refused", "no room", "a clip"
    )


@pytest.mark.parametrize("hours, due", [(3, 0), (5, 1)])
async def test_a_failed_turn_is_tried_again_the_same_day(
    sessions: dict[str, Sessions],
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    hours: int,
    due: int,
) -> None:
    a, _ = tenants
    await ready(sessions, a)
    monkeypatch.setattr(ai, "backend", Planner(pick()))
    await sql(
        sessions,
        "INSERT INTO brain_turns (tenant_id, woke, status, created_at) "
        "VALUES (:t, 'x', 'failed', now() - make_interval(hours => :h))",
        t=a,
        h=hours,
    )
    await turns.wake(sessions["app"], a)
    wanted = await sql(sessions, "SELECT woke FROM brain_turns WHERE status = 'wanted'")
    assert len(wanted) == due
