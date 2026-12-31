"""Growth Brain, step 6: carrying out recommendations. Simulator only, made-up replies."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient

from core import ai, killswitch, policy
from core.contract import TenantContext
from core.db import tenant_session
from products.meta_ads import act, advise, changes, generate, launch, optimiser, reconcile, sync
from products.meta_ads.meta.account import AdObject, Insight
from products.meta_ads.meta.client import Kind, Status
from products.meta_ads.meta.write import LiveMeta
from simulator.meta import Fault
from tests.test_ads import today
from tests.test_advise import CHEAPER, CUT, PAUSE, UP, WAIT, draft, rec
from tests.test_api import auth, client, make_tenant  # noqa: F401 - fixture
from tests.test_launch import PNG, World, world  # noqa: F401 - fixture

T = 4000
NEW = rec(evidence=[{"kind": "metric", "id": "campaign_1_budget", "shows": "x"}], why="x")
SHIFT = rec(action="move_budget", move_to="campaign_2", proposal=None, change_pct=10,
            expected_effect=CHEAPER)  # fmt: skip
OFFER = {**NEW, "cause": "offer", "action": "change_offer", "target": "account"}
FORM = {**NEW, "cause": "form", "action": "change_form", "target": "account"}


@pytest.fixture(autouse=True)
def room_to_write(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    config = policy.load_config().model_copy(
        update={"write_pace_seconds": 0, "max_writes_per_day": 1000}
    )
    if "world" in request.fixturenames:
        request.getfixturevalue("world")  # it patches load_config too, so patch after it
    monkeypatch.setattr(policy, "load_config", lambda: config)


async def grown(w: World, mode: str = "supervised", launches: int = 1, ads: int = 3) -> list[str]:
    """Campaigns that have run for 40 days and do well. Returns their ids."""
    await w.sign(mode=mode)
    await w.sql(
        "UPDATE product_installs SET settings = CAST(:s AS jsonb) WHERE tenant_id = :t",
        s=json.dumps({"target_cpl_minor": T, "offer": "demo", "locations": ["AU"]}),
    )
    for _ in range(launches):
        await w.request(await w.plan(ads))
        await w.run()
    found = [o.id for o in w.account.things.values() if o.kind == "campaign"]
    assert len(found) == launches
    for n, campaign in enumerate(found):
        for ad in running(w, campaign):
            for d in range(40):
                day = today() - timedelta(days=d)
                w.account.rows.append(Insight(ad, campaign, day, 1000 - n, impressions=500))
            await w.sql(
                "WITH c AS (INSERT INTO contacts (tenant_id) VALUES (:t) RETURNING id) "
                "INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers, "
                "ad_external_id, created_at) SELECT :t, id, 'meta', :ad || '-' || n, '{}', :ad, "
                "now() - make_interval(hours => 12 * n) FROM c, generate_series(1, 40) n",
                ad=ad,
            )
    await sync.sync(w.sessions["app"], w.tenant)
    return found


def running(w: World, campaign: str) -> list[str]:
    return [
        o.id
        for o in w.account.things.values()
        if o.kind == "ad" and o.campaign_id == campaign and o.status == "ACTIVE"
    ]


def budgets(w: World) -> list[int | None]:
    return [o.daily_budget for o in w.account.things.values() if o.kind == "campaign"]


async def advised(w: World, *recs: dict[str, Any]) -> list[UUID]:
    """A finished look at the account, stored as advise.run stores it."""
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        case = await advise.load(TenantContext(w.tenant, session))
    [(seen,)] = await w.sql(
        "INSERT INTO diagnoses (tenant_id, week, status, content) "
        "VALUES (:t, current_date, 'ready', '{}') RETURNING id"
    )
    made = []
    for one in recs:
        one = {**one, "evidence": NEW["evidence"], "why": "x"}  # a figure this account has
        [r] = advise.finished(advise.Draft.model_validate(draft(one)), case)
        [(new,)] = await w.sql(
            "INSERT INTO recommendations (tenant_id, diagnosis_id, action, content, allowed) "
            "VALUES (:t, :d, :a, CAST(:c AS jsonb), :ok) RETURNING id",
            d=seen, a=r["action"], c=json.dumps({**r["content"], "confidence": "high"}),
            ok=r["allowed"],
        )  # fmt: skip
        made.append(UUID(str(new)))
    return made


async def click(w: World, one: UUID, offer: str | None = None, days: int = 0) -> str:
    """'' when it was accepted, else why not."""
    try:
        async with tenant_session(w.sessions["app"], w.tenant) as session:
            ctx = TenantContext(w.tenant, session)
            await act.start(ctx, one, "alice", offer, datetime.now(UTC) + timedelta(days=days))
    except act.Refused as why:
        return str(why)
    return ""


async def go(w: World, times: int = 1, minutes: int = 0) -> None:
    now = datetime.now(UTC) + timedelta(minutes=minutes)
    for _ in range(times):
        await w.sql("UPDATE ad_additions SET not_before = '-infinity' WHERE tenant_id = :t")
        await act.run(w.sessions["app"], w.tenant, now)
        await sync.sync(w.sessions["app"], w.tenant)
        await changes.run(w.sessions["app"], w.tenant, now)


async def queued(w: World) -> list[tuple[Any, ...]]:
    return await w.sql("SELECT status, error FROM changes ORDER BY created_at, needs NULLS FIRST")


async def added(w: World) -> tuple[str, str]:
    [(status, error)] = await w.sql("SELECT status, error FROM ad_additions")
    return status, error or ""


async def write(w: World, monkeypatch: pytest.MonkeyPatch, passing: int = 3) -> list[Any]:
    """Run the ad writer with made-up replies. Returns what it was told."""
    told = []

    async def ask(*args: Any) -> Any:
        purpose, data, schema = args[2], args[4], args[5]
        told.append(data)
        if purpose == "ads.strategy":
            offer = data["allowed_offers"][0]
            return schema(offer=offer, angles=[], special_ad_category="NONE")
        if purpose == "ads.creative":
            ad = {
                "angle": "x",
                "headline": "Book a demo",
                "description": "See it",
                "image_headline": "Rosters",
                "image_subline": "Book",
                "claim_ids": [],
            }
            return schema(ads=[{**ad, "primary_text": f"A new roster ad {'abcd'[n]}"}
                               for n in range(data["count"])])  # fmt: skip
        return schema(reviews=[
            {"index": n, "verdict": "pass" if n < passing else "block", "reasons": []}
            for n in range(4)
        ])  # fmt: skip

    async def link(url: str) -> None: ...

    async def draw(html: str) -> bytes:
        return PNG

    for key, value in (
        ("offer", "demo"),
        ("audience", "x"),
        ("locations", "AU"),
        (
            "brand_kit",
            {
                "name": "X",
                "background": "#ffffff",
                "text": "#000000",
                "accent": "#0000ff",
                "font": "Arial",
            },
        ),
    ):
        await w.sql(
            "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, confirmed_at)"
            " VALUES (:t, :k, CAST(:v AS jsonb), 'client', 'a', now()) ON CONFLICT DO NOTHING",
            k=key, v=json.dumps(value),
        )  # fmt: skip
    monkeypatch.setattr(ai, "ask", ask)
    await generate.run(w.sessions["app"], w.tenant, link=link, draw=draw)
    return told


# ---- never a real account ----


def real(monkeypatch: pytest.MonkeyPatch, write: bool) -> None:
    monkeypatch.setenv("META_LIVE_READ", "1")
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    if write:
        monkeypatch.setenv("META_LIVE_WRITE", "1")


@pytest.mark.parametrize("may_write", [False, True])
async def test_a_real_account_stays_in_shadow(
    world: World, monkeypatch: pytest.MonkeyPatch, may_write: bool
) -> None:
    """Whatever the mode, and even where the rules themselves may write."""
    await grown(world, "autopilot")
    [cut, new] = await advised(world, CUT, NEW)
    real(monkeypatch, may_write)
    assert await click(world, cut) == "mode:shadow" == await click(world, new)
    await act.run(world.sessions["app"], world.tenant)
    assert await queued(world) == [] == await world.sql("SELECT 1 FROM ad_additions")
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        assert (await act.shown(TenantContext(world.tenant, session)))["mode"] is None


async def test_what_was_approved_in_the_simulator_never_reaches_a_real_account(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account goes live between the click and the write."""
    await grown(world)
    [cut, form] = await advised(world, CUT, FORM)
    await ask_for(world, ["staff_count"])
    assert await click(world, cut) == "" == await click(world, form)

    async def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a real account was written to")

    for name in ("create", "set_status", "set_budget", "set_spend_cap", "upload_image"):
        monkeypatch.setattr(LiveMeta, name, never)
    real(monkeypatch, True)

    async def synced(*args: Any) -> None: ...

    monkeypatch.setattr(sync, "sync", synced)
    await go(world)
    only = "recommendations may not act on this ad account"
    assert await queued(world) == [("blocked", only)]
    assert await added(world) == ("blocked", only)


@pytest.mark.parametrize("mode", ["shadow", "no simulator"])
async def test_shadow_only_writes_down(
    world: World, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    await grown(world, "autopilot")
    [cut] = await advised(world, CUT)
    if mode == "shadow":
        await world.sign(mode="shadow")
    else:
        monkeypatch.setattr(launch, "simulated_writer", None)
    assert await click(world, cut) == "mode:shadow"
    await act.run(world.sessions["app"], world.tenant)
    assert await queued(world) == []


# ---- budgets and pauses ----


async def test_a_click_carries_out_exactly_what_was_shown(world: World) -> None:
    [campaign] = await grown(world)
    [cut] = await advised(world, CUT)
    await go(world)
    assert budgets(world) == [5000]  # supervised: nothing without the click
    assert await click(world, cut) == ""
    await go(world)
    assert budgets(world) == [4500] and await queued(world) == [("applied", None)]
    assert await click(world, cut) == "advice:done"
    [(by, answer)] = await world.sql("SELECT acted_by, answer FROM recommendations")
    assert (by, answer) == ("alice", "agree")
    await reconcile.reconcile(world.sessions["app"], world.tenant)
    assert await world.sql("SELECT drift FROM desired_objects WHERE drift IS NOT NULL") == []


async def test_a_pause_stops_only_that_ad(world: World) -> None:
    [campaign] = await grown(world, ads=4)
    # Dear enough to have spent past the rules' own minimum.
    before = running(world, campaign)
    [one] = await advised(world, PAUSE)
    said = await click(world, one)
    assert said == "", said
    await go(world)
    assert len(before) - len(running(world, campaign)) == 1


async def test_a_move_cuts_first_and_then_raises(world: World) -> None:
    await grown(world, launches=2)
    [move] = await advised(world, SHIFT)
    assert await click(world, move) == ""
    await go(world)
    assert sorted(budgets(world)) == [4500, 5000]  # the money is free before it is spent
    await go(world)
    assert sorted(budgets(world)) == [4500, 5500]
    assert await queued(world) == [("applied", None)] * 2


async def test_when_the_cut_fails_the_raise_is_dropped(world: World) -> None:
    [first, _] = await grown(world, launches=2)
    [move] = await advised(world, SHIFT)
    assert await click(world, move) == ""
    cut = (await world.sql("SELECT action->>'target' FROM changes WHERE needs IS NULL"))[0][0]
    world.account.put(replace(world.account.things[cut], daily_budget=4900))  # by hand
    await go(world, 3)
    assert [s for s, _ in await queued(world)] == ["stale", "blocked"]
    assert sorted(b or 0 for b in budgets(world)) == [4900, 5000]


async def spoil(w: World, how: str) -> None:
    campaign = next(o.id for o in w.account.things.values() if o.kind == "campaign")
    match how:
        case "budget:changed":
            await w.sql("UPDATE ad_objects SET daily_budget = 5100 WHERE kind = 'campaign'")
        case "target:gone":
            await w.sql("UPDATE ad_objects SET effective_status = 'PAUSED'")
        case "step:cooldown":
            await w.sql("UPDATE ad_objects SET budget_changed_at = now() WHERE kind = 'campaign'")
        case "learning":
            await w.sql("DELETE FROM insights_daily WHERE date < current_date - 1")
        case "kill_switch":
            async with tenant_session(w.sessions["app"], w.tenant) as session:
                await killswitch.engage(TenantContext(w.tenant, session), "alice", "stop")
        case "mandate:out_of_date":
            await w.sign(ends_at=datetime.now(UTC) - timedelta(minutes=1))
        case "step:too_large":
            await w.sign(max_step_pct=5)
        case "cap:daily":
            await w.sign(daily_cap=9000)
        case "advice:old":
            await w.sql("UPDATE recommendations SET created_at = now() - interval '9 days'")
        case "rules:cut":
            await queue_a_cut(w, campaign)


async def queue_a_cut(w: World, campaign: str) -> None:
    from tests.test_changes import propose

    await propose(w, campaign, "autopilot", 4000)


SPOILED = ["budget:changed", "target:gone", "step:cooldown", "learning", "kill_switch",
           "mandate:out_of_date", "step:too_large", "cap:daily", "advice:old",
           "rules:cut"]  # fmt: skip


@pytest.mark.parametrize("how", SPOILED)
async def test_everything_is_checked_again_at_the_click(world: World, how: str) -> None:
    await grown(world)
    [up] = await advised(world, UP)
    before = await queued(world)
    await spoil(world, how)
    waiting = await queued(world)
    assert how in (await click(world, up)).split("; ")
    assert await queued(world) == waiting and before == []
    [(acted,)] = await world.sql("SELECT acted_at FROM recommendations")
    assert acted is None


async def test_only_the_newest_look_counts(world: World) -> None:
    await grown(world)
    [old] = await advised(world, CUT)
    [new, wait] = await advised(world, CUT, WAIT)
    assert await click(world, old) == "advice:old"
    assert await click(world, wait) == "advice:by_hand"
    assert await click(world, new) == ""


async def test_a_stop_after_the_click_still_wins(world: World) -> None:
    await grown(world)
    [up] = await advised(world, UP)
    assert await click(world, up) == ""
    await spoil(world, "kill_switch")
    await go(world)
    [(status, why)] = await queued(world)
    assert status == "blocked" and "kill_switch" in why and budgets(world) == [5000]


# ---- autopilot ----


async def test_autopilot_acts_alone_but_never_on_what_needs_the_client(world: World) -> None:
    await grown(world, "autopilot", ads=4)
    await world.sql("UPDATE ad_plans SET created_at = now() - interval '20 days'")
    ids = await advised(world, CUT, NEW, OFFER, FORM)
    await go(world)
    assert budgets(world) == [4500]
    acted = await world.sql("SELECT id FROM recommendations WHERE acted_at IS NOT NULL")
    assert {str(i) for (i,) in acted} == {str(i) for i in ids[:2]}
    assert (await added(world))[0] == "writing"


async def test_not_for_us_beats_the_job_at_the_same_moment(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner says no while the job is reading the finished ads."""
    [campaign] = await grown(world, "autopilot")
    await world.sql("UPDATE ad_plans SET created_at = now() - interval '20 days'")
    [new] = await advised(world, NEW)
    await go(world)
    await write(world, monkeypatch)
    look = act._written

    async def slowly(*args: Any) -> Any:
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            await act.decline(TenantContext(world.tenant, session), new)
        return await look(*args)

    monkeypatch.setattr(act, "_written", slowly)
    await go(world, 2)
    assert await added(world) == ("rejected", "") and len(running(world, campaign)) == 3


@pytest.mark.parametrize("why", ["unsure", "not wanted", "would be stopped"])
async def test_autopilot_leaves_some_alone(world: World, why: str) -> None:
    await grown(world, "autopilot")
    [one] = await advised(world, CUT)
    await world.sql(
        {
            "unsure": 'UPDATE recommendations SET content = content || \'{"confidence": "low"}\'',
            "not wanted": "UPDATE recommendations SET answer = 'disagree'",
            "would be stopped": "UPDATE recommendations SET allowed = false",
        }[why]
    )
    await go(world)
    assert budgets(world) == [5000] and await queued(world) == []
    assert await click(world, one) == ""  # the owner may still say yes


async def test_autopilot_says_why_it_did_not_and_does_not_nag(world: World) -> None:
    await grown(world, "autopilot")
    await advised(world, CUT)
    await spoil(world, "step:cooldown")
    await go(world, 2)
    assert await world.sql("SELECT stopped, acted_at FROM recommendations") == [
        (["step:cooldown"], None)
    ]


# ---- new ads ----


async def ask_for(w: World, keys: list[str]) -> list[str]:
    """The client picks other questions, as the approve button sends them."""
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        from core import niche

        pack = await niche.latest(TenantContext(w.tenant, session), "care_software_au")
    assert pack
    needed = [q.key for q in pack.form_questions if q.key in launch.scored(pack)]
    others = [q.key for q in pack.form_questions if q.key not in needed]
    now = [q.key for q in pack.form_questions[:3]]
    picked = next(p for p in ([*needed, *others[::-1]][:3], needed[:3]) if p and p != now)
    await w.sql(
        "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, confirmed_at) "
        "VALUES (:t, 'lead_questions', CAST(:v AS jsonb), 'client', 'a', now())",
        v=json.dumps(picked),
    )
    return picked


async def test_new_ads_are_written_seen_and_only_then_run(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world)
    old = running(world, campaign)
    [new] = await advised(world, NEW)
    assert await click(world, new) == ""
    told = await write(world, monkeypatch)
    assert told[0]["idea"] == "Show a real week being planned."
    assert told[0]["allowed_offers"] == ["demo"]
    await go(world)
    assert await added(world) == ("waiting", "") and running(world, campaign) == old
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        seen = (await act.shown(ctx))["done"][str(new)]["new_ads"]
        assert len(seen["ads"]) == 3  # the blocked one is not offered
        await act.publish(ctx, new, "alice")
    await go(world)
    assert await added(world) == ("live", "")
    assert len(running(world, campaign)) == 6 and set(old) < set(running(world, campaign))
    assert len(world.made(Kind.CAMPAIGN)) == len(world.made(Kind.AD_SET)) == 1
    assert len(world.made(Kind.LEAD_FORM)) == 1 and budgets(world) == [5000]
    await reconcile.reconcile(world.sessions["app"], world.tenant)
    assert await world.sql("SELECT drift FROM desired_objects WHERE drift IS NOT NULL") == []


async def test_autopilot_has_new_ads_written_but_a_person_lets_them_out(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world, "autopilot")
    await world.sql("UPDATE ad_plans SET created_at = now() - interval '20 days'")
    [new] = await advised(world, NEW)
    await go(world)
    await write(world, monkeypatch)
    await go(world, 2)
    assert await added(world) == ("waiting", "") and len(running(world, campaign)) == 3
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await act.publish(TenantContext(world.tenant, session), new, "alice")
    await go(world)
    assert await added(world) == ("live", "") and len(running(world, campaign)) == 6
    await advised(world, NEW)  # the next look wants more
    await go(world)
    [(stopped,)] = await world.sql("SELECT stopped FROM recommendations WHERE acted_at IS NULL")
    assert stopped == ["ads:recent"]


async def test_ads_nobody_wants_never_run(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await grown(world)
    [new] = await advised(world, NEW)
    await click(world, new)
    await write(world, monkeypatch)
    await go(world)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await act.decline(TenantContext(world.tenant, session), new)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        with pytest.raises(LookupError):
            await act.publish(TenantContext(world.tenant, session), new, "alice")
    await go(world)
    assert await added(world) == ("rejected", "") and len(world.made(Kind.AD)) == 3


async def test_too_few_good_ads_is_said(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await grown(world)
    [new] = await advised(world, NEW)
    await click(world, new)
    await write(world, monkeypatch, passing=0)
    await go(world)
    assert await added(world) == ("failed", "too few of the new ads passed our checks")


@pytest.mark.parametrize("at", range(0, 11, 2))
async def test_a_timeout_makes_no_second_copy(world: World, at: int) -> None:
    [campaign] = await grown(world, ads=2)
    [form] = await advised(world, FORM)
    await ask_for(world, [])
    assert await click(world, form) == ""
    world.meta.faults = [None] * at + [Fault.TIMEOUT_AFTER_SUCCESS]  # type: ignore[list-item]
    await go(world, 3)
    assert await added(world) == ("live", "")
    assert len(world.made(Kind.LEAD_FORM)) == 2 and len(world.made(Kind.AD)) == 4
    assert len(running(world, campaign)) == 2


async def test_another_form_replaces_the_ads_only_once_the_new_ones_run(world: World) -> None:
    [campaign] = await grown(world, ads=2)
    old = running(world, campaign)
    [form] = await advised(world, FORM)
    assert await click(world, form) == "form:same"
    picked = await ask_for(world, [])
    assert await click(world, form) == ""
    await act.run(world.sessions["app"], world.tenant)
    new = [a for a in running(world, campaign) if a not in old]
    assert len(new) == 2 and set(old) < set(running(world, campaign))
    [_, made] = world.made(Kind.LEAD_FORM)
    [spec] = (await world.sql(
        "SELECT spec->'questions' FROM desired_objects WHERE meta_id = :m", m=made.id
    ))[0]  # fmt: skip
    assert [q["key"] for q in spec] == picked
    objects = world.meta.objects
    forms = {a: objects[objects[a].raw["creative"]["id"]].raw for a in (*old, *new)}
    assert all(f'"{made.id}"' in json.dumps(forms[a]) for a in new)
    assert not any(f'"{made.id}"' in json.dumps(forms[a]) for a in old)

    async def review(status: str) -> None:
        for ad in new:
            world.account.put(replace(world.account.things[ad], effective_status=status))
        await sync.sync(world.sessions["app"], world.tenant)

    await review("PENDING_REVIEW")
    await go(world, 2)
    assert await added(world) == ("replacing", "") and await queued(world) == []
    await review("ACTIVE")
    await go(world, 2)
    assert await added(world) == ("live", "") and running(world, campaign) == new


async def test_old_ads_stay_on_when_meta_refuses_the_new_ones(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world, ads=2)
    old = running(world, campaign)
    [form] = await advised(world, FORM)
    await ask_for(world, [])
    assert await click(world, form) == ""
    switch = world.meta.set_status

    async def refused(object_id: str, status: Status) -> None:
        await switch(object_id, status)
        thing = world.account.things[object_id]
        if status is Status.ACTIVE:
            world.account.put(replace(thing, effective_status="DISAPPROVED"))

    monkeypatch.setattr(world.meta, "set_status", refused)
    await act.run(world.sessions["app"], world.tenant)
    await sync.sync(world.sessions["app"], world.tenant)
    await go(world)
    assert (await added(world))[0] == "replacing" and await queued(world) == []
    await go(world, minutes=8 * 24 * 60)
    status, why = await added(world)
    assert status == "failed" and "old ones stay on" in why
    assert set(old) <= set(running(world, campaign)) and await queued(world) == []


async def test_a_new_offer_needs_the_signature_first(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world)
    old = running(world, campaign)
    [change] = await advised(world, OFFER)
    assert await click(world, change) == "mandate:offer"
    assert await click(world, change, "trial") == "mandate:offer"
    await world.sign(offers=["demo", "trial"])
    assert await click(world, change, "demo") == "offer:same"
    assert await click(world, change, "trial") == ""
    told = await write(world, monkeypatch)
    assert told[0]["allowed_offers"] == ["trial"]
    await go(world)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await act.publish(TenantContext(world.tenant, session), change, "alice")
    await go(world, 2)
    assert await added(world) == ("live", "")
    now = running(world, campaign)
    assert len(now) == 3 and not set(old) & set(now)


async def ready(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three new ads, approved and not made yet."""
    [new] = await advised(w, NEW)
    assert await click(w, new) == ""
    await write(w, monkeypatch)
    await act.run(w.sessions["app"], w.tenant)
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        await act.publish(TenantContext(w.tenant, session), new, "alice")


@pytest.mark.parametrize("ends", ["live", "failed"])
async def test_a_new_video_ad_waits_for_meta_to_process_it(
    world: World, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    await grown(world)
    await ready(world, monkeypatch)
    world.files.files["reel.mp4"] = b"video"
    await world.sql(
        "INSERT INTO reels (tenant_id, clip_id, form, photo_ids, status, video_key) "
        "VALUES (:t, gen_random_uuid(), '{}', '[]', 'approved', 'reel.mp4')"
    )
    await world.sql("UPDATE creatives SET video_key = 'reel.mp4', image_key = NULL")
    picture = world.meta.video_picture

    async def not_yet(video_id: str) -> bytes | None:
        return None

    world.meta.video_picture = not_yet  # type: ignore[method-assign]
    await go(world, 2)
    assert await added(world) == ("approved", "")
    if ends == "live":
        world.meta.video_picture = picture  # type: ignore[method-assign]
    else:
        await world.sql(
            "UPDATE desired_objects SET spec = spec || "
            "jsonb_build_object('waiting_since', (now() - interval '2 days')::text) "
            "WHERE spec ? 'waiting_since'"
        )
    await go(world)
    status, why = await added(world)
    assert status == ends and why == ("" if ends == "live" else "Meta never got the video ready")


async def test_leads_too_new_to_judge_are_counted_apart(world: World) -> None:
    await grown(world)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        [c] = await optimiser.campaigns(TenantContext(world.tenant, session), today(), "UTC")
    # 40 leads each, 12 hours apart, none marked: only the last few days' are still open.
    assert all(0 < a.undecided < a.leads for a in c.ads)


@pytest.mark.parametrize("how", ["kill_switch", "new limits", "off", "tampered", "claim"])
async def test_new_ads_stop_when_something_changed(
    world: World, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    [campaign] = await grown(world)
    await ready(world, monkeypatch)
    if how == "kill_switch":
        await spoil(world, how)
    elif how == "new limits":
        await world.sign()
    elif how == "off":
        await world.meta.set_status(campaign, Status.PAUSED)
    elif how == "tampered":  # other ads than the owner saw
        await world.sql("UPDATE ad_additions SET creatives = creatives - 0")
    else:
        await world.sql(
            'UPDATE creatives SET content = content || \'{"headline": "Save 90% today"}\' '
            "WHERE id = (SELECT (creatives->>0)::uuid FROM ad_additions)"
        )
    await go(world)
    status, why = await added(world)
    expected = {"kill_switch": "kill_switch", "new limits": "mandate:version",
                "off": "switched off", "tampered": "approval_required",
                "claim": "no longer passes"}[how]  # fmt: skip
    assert status == "blocked" and expected in why
    assert len(world.made(Kind.AD)) == 3


async def test_ads_that_were_stopped_do_not_hold_up_the_next(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world)
    await ready(world, monkeypatch)
    await world.sql(
        'UPDATE creatives SET content = content || \'{"headline": "Save 90% today"}\' '
        "WHERE id = (SELECT (creatives->>0)::uuid FROM ad_additions)"
    )
    await go(world)
    assert (await added(world))[0] == "blocked"
    await ready(world, monkeypatch)
    await go(world)
    found = await world.sql("SELECT status FROM ad_additions ORDER BY created_at")
    assert found == [("blocked",), ("live",)] and len(world.made(Kind.AD)) == 6


async def test_errors_stop_new_ads_and_old_ones_run_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world)
    await ready(world, monkeypatch)
    world.meta.faults = [Fault.REFUSED] * 3
    await go(world, 3)
    assert (await added(world))[0] == "failed" and len(running(world, campaign)) == 3


async def test_a_campaign_we_did_not_make_gets_no_ads(world: World) -> None:
    [campaign] = await grown(world)
    await world.sql("UPDATE launches SET status = 'failed'")
    [new] = await advised(world, NEW)
    assert await click(world, new) == "campaign:not_ours"
    assert await world.sql("SELECT 1 FROM ad_additions") == []


async def test_a_crowded_campaign_gets_no_more(world: World) -> None:
    [campaign] = await grown(world, ads=2)
    for n in range(6):
        world.account.put(AdObject(f"x{n}", "ad", "x", "ACTIVE", "ACTIVE", campaign))
    await sync.sync(world.sessions["app"], world.tenant)
    [new] = await advised(world, NEW)
    assert await click(world, new) == "ads:too_many"


# ---- the screen ----


async def test_the_buttons(client: AsyncClient, world: World) -> None:
    [campaign] = await grown(world)
    [cut, form, offer] = await advised(world, CUT, FORM, OFFER)
    await world.sql(
        "INSERT INTO memberships (tenant_id, clerk_user_id, role) VALUES (:t, 'alice', 'owner')"
    )
    url, me = f"/tenants/{world.tenant}/recommendations", auth("alice")

    async def press(one: UUID, path: str, **body: Any) -> tuple[int, str]:
        sent = await client.post(f"{url}/{one}/{path}", json=body, headers=me)
        return sent.status_code, sent.json()["detail"] if sent.content else ""

    page = (await client.get(url, headers=me)).json()
    assert (page["mode"], page["done"], page["offers"]) == ("supervised", {}, [])
    assert await press(cut, "approve") == (204, "")
    assert await press(cut, "approve") == (409, "advice:done")
    assert await press(offer, "approve", offer="free forever") == (409, "mandate:offer")
    assert await press(cut, "publish") == (404, "not found")
    asks = "SELECT value FROM brain_facts WHERE key = 'lead_questions'"
    picked = ["staff_count", "timeline"]
    await spoil(world, "kill_switch")
    code, why = await press(form, "approve", questions=picked)
    assert code == 409 and "kill_switch" in why
    assert await world.sql(asks) == []  # refused: the questions stay as they were
    await world.sql("DELETE FROM kill_switches")
    assert (await press(form, "approve", questions=["current_system"]))[0] == 422
    assert await press(form, "approve", questions=picked) == (204, "")
    done = (await client.get(url, headers=me)).json()["done"]
    assert done[str(cut)]["changes"][0]["after"] == 4500
    assert done[str(form)]["new_ads"]["status"] == "approved"
    assert str(offer) not in done


async def test_without_a_simulated_account_the_screen_is_a_trial(client: AsyncClient) -> None:
    tenant = await make_tenant(client, "alice", "A")
    url, me = f"/tenants/{tenant}/recommendations", auth("alice")
    assert (await client.get(url, headers=me)).json()["mode"] is None
    for path in ("approve", "publish"):
        sent = await client.post(f"{url}/{uuid4()}/{path}", json={}, headers=me)
        assert sent.status_code == 404


async def test_each_round_changes_one_thing_and_says_what_and_why(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world)
    # Room in the budget for a test to show a difference.
    await world.sign(daily_cap=100_000, weekly_cap=800_000, monthly_cap=3_000_000)
    world.account.put(replace(world.account.things[campaign], daily_budget=20_000))
    await world.sql(
        "UPDATE desired_objects SET spec = spec || :b WHERE kind = 'campaign'",
        b=json.dumps({"daily_budget_minor": 20_000}),
    )
    await sync.sync(world.sessions["app"], world.tenant)
    await world.sql("UPDATE ad_objects SET budget_changed_at = NULL")
    await write(world, monkeypatch)  # the brain facts; no plan is waiting yet
    await advised(world, NEW)  # a look at the account, which a round hangs on
    new_words = ["Rosters in minutes.", "See your week"]

    async def ask(*args: Any) -> Any:
        return args[5](text=new_words.pop(0), claim_ids=[])

    monkeypatch.setattr(ai, "ask", ask)
    before = running(world, campaign)
    monkeypatch.setattr(ai, "backend", None)
    await act.propose(world.sessions["app"], world.tenant)
    assert await world.sql("SELECT count(*) FROM ad_additions") == [(0,)]  # AI is off
    monkeypatch.setattr(ai, "backend", ask)

    async def round_() -> dict[str, Any]:
        await act.propose(world.sessions["app"], world.tenant)
        await act.propose(world.sessions["app"], world.tenant)  # one at a time
        await generate.run(world.sessions["app"], world.tenant)
        await go(world)
        [(new, content)] = await world.sql(
            "SELECT a.recommendation_id, c.content FROM ad_additions a "
            "JOIN creatives c ON c.plan_id = a.plan_id WHERE a.status = 'waiting'"
        )
        assert running(world, campaign) == before  # nothing runs until the owner says so
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            await act.publish(TenantContext(world.tenant, session), new, "alice")
        return content

    first = await round_()
    [(old,)] = await world.sql(
        "SELECT content FROM creatives WHERE id = :id",
        id=(await world.sql("SELECT brief->'round'->>'of' FROM ad_plans WHERE brief ? 'round'"))[0][
            0
        ],
    )
    assert first["round"]["field"] == "opening" and first["primary_text"] != old["primary_text"]
    assert first["primary_text"].startswith("Rosters in minutes.")
    assert (first["headline"], first["description"]) == (old["headline"], old["description"])
    await go(world)
    assert len(running(world, campaign)) == len(before) + 1

    # The test ends, and two weeks pass.
    await world.sql("UPDATE experiments SET status = 'done'")
    await world.sql(
        "UPDATE recommendations SET verdict = 'worse', judged_on = current_date, "
        "result = CAST(:r AS jsonb) WHERE content ? 'round'",
        r=json.dumps({"metric": "cost_per_lead", "change_pct": 20}),
    )
    await world.sql("UPDATE ad_additions SET created_at = created_at - interval '15 days'")
    before = running(world, campaign)
    second = await round_()
    assert second["round"]["field"] == "headline" and second["headline"] == "See your week"
    assert "Last round the new opening lost" in second["round"]["why"]

    # One that could not be written is tried again after a few days, on the same part.
    new_words.extend(["Rosters, sorted.", "Rosters, sorted."])
    await go(world)  # the second round is switched on
    await world.sql("UPDATE experiments SET status = 'done'")
    await world.sql("UPDATE ad_additions SET created_at = created_at - interval '15 days'")
    await act.propose(world.sessions["app"], world.tenant)
    last = "(SELECT id FROM ad_additions ORDER BY created_at DESC LIMIT 1)"
    await world.sql("UPDATE ad_plans SET status = 'failed' WHERE status = 'requested'")
    await go(world)  # which records the failure and drops its test
    assert await world.sql(f"SELECT status FROM ad_additions WHERE id = {last}") == [("failed",)]
    count = "SELECT count(*) FROM ad_additions"
    [(made,)] = await world.sql(count)
    await act.propose(world.sessions["app"], world.tenant)
    assert await world.sql(count) == [(made,)]  # not the same day
    await world.sql(
        f"UPDATE ad_additions SET created_at = created_at - interval '4 days' WHERE id = {last}"
    )
    await act.propose(world.sessions["app"], world.tenant)
    assert await world.sql(count) == [(made + 1,)]
    fields = await world.sql(
        "SELECT content->'round'->>'field' FROM recommendations WHERE content ? 'round' "
        "ORDER BY created_at DESC LIMIT 2"
    )
    assert fields == [("opening",), ("opening",)]


def test_an_opening_does_not_end_at_an_abbreviation() -> None:
    body = "Call St. Kilda's cafe, e.g. today. Book now."
    assert generate._first(body) == ("Call St. Kilda's cafe, e.g. today.", " ", "Book now.")
    assert generate._first("One line\nAnother") == ("One line", "\n", "Another")


async def test_only_the_third_switch_lets_claude_act_on_a_real_account(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await grown(world, "autopilot")
    real(monkeypatch, True)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        assert await act.mode(ctx) is None
        monkeypatch.setenv("META_CLAUDE_AD_ACCOUNTS", "act_other")
        assert await act.mode(ctx) is None
        monkeypatch.setenv("META_CLAUDE_AD_ACCOUNTS", "act_1")
        assert await act.mode(ctx) == "autopilot"
        assert (await act.shown(ctx))["real"] is True
        monkeypatch.setenv("META_LIVE_WRITE", "0")  # the switch is nothing without writing
        assert await act.mode(ctx) is None
