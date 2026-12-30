"""Growth Brain, step 7: tests of new ads, results against predictions, the weekly review."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

import json
import random
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, get_args
from uuid import UUID

import pytest
from httpx import AsyncClient

from core import ai
from core.contract import TenantContext
from core.db import tenant_session
from products.meta_ads import act, advise, funnel, learn, strategy, sync
from products.meta_ads.meta.account import Insight
from tests.test_act import (
    FORM,
    NEW,
    OFFER,
    added,
    advised,
    ask_for,
    budgets,
    click,
    go,
    grown,
    queued,
    room_to_write,  # noqa: F401 - fixture
    running,
    write,
)
from tests.test_ads import today
from tests.test_advise import CUT, a_case, effect, rec
from tests.test_api import auth, client  # noqa: F401 - fixture
from tests.test_launch import World, world  # noqa: F401 - fixture

LIM = funnel.load_limits()
ROOMY = 40_000  # a day: enough for a test to end


# ---- the sums ----


def days(*pairs: tuple[int, int]) -> list[tuple[int, int, int]]:
    return [(n, got, of) for n, (got, of) in enumerate(pairs)]


def test_better_is_up_for_a_rate_and_down_for_a_cost() -> None:
    few, many = days(*[(2, 20_000)] * 14), days(*[(6, 20_000)] * 14)
    for metric in get_args(learn.Metric):
        up, down = learn.compare(metric, few, many), learn.compare(metric, many, few)
        assert up.errors > LIM.certainty and down.errors < -LIM.certainty, metric
        assert up.change_pct == (-67 if metric.startswith("cost") else 200), metric
    nothing = learn.compare("cost_per_lead", few, days(*[(0, 20_000)] * 14))
    assert nothing.change_pct is None and nothing.errors < -LIM.certainty  # spent, and no lead
    assert learn.compare("won_rate", [], many).errors == 0


def test_against_what_was_promised() -> None:
    cheaper, more = effect("cost_per_lead", -30, -10), effect("click_rate", 10, 40)
    for promised, was, said in (
        (cheaper, -20, "as_expected"), (cheaper, -45, "more"), (cheaper, -4, "less"),
        (cheaper, 12, "opposite"), (more, 25, "as_expected"), (more, -3, "opposite"),
        (more, 0, "opposite"), (more, 80, "more"), (cheaper, None, None),
    ):  # fmt: skip
        assert learn.against(promised["metric"], promised, was) == said, (promised, was)
    assert learn.against("click_rate", cheaper, -20) is None  # measured something else


def market(r: random.Random, cost: float, n: int = 23) -> list[tuple[int, int, int]]:
    """What the smallest budget we test with buys. Days differ more than chance, as real ones do."""
    found = []
    spend = LIM.learn.test_leads * 4000 / n
    for day in range(n):
        paid = int(spend * r.uniform(0.7, 1.3))
        expected = paid / cost * r.lognormvariate(-0.02, 0.2)
        found.append((day, sum(r.random() < expected / 200 for _ in range(200)), paid))
    return found


def ended(r: random.Random, new_cost: float) -> str:
    """A test looked at every day, as the job does."""
    old, new = market(r, 4000), market(r, new_cost)
    for day in range(1, 24):
        found = learn.decide("cost_per_lead", old[:day], new[:day], day == 23, LIM)
        if found:
            return found[0]
    raise AssertionError("it never ended")


def test_equal_ads_seldom_win_and_much_better_ones_mostly_do() -> None:
    r = random.Random(7)
    same = [ended(r, 4000) for _ in range(400)]
    half = [ended(r, 2000) for _ in range(200)]
    twice = [ended(r, 8000) for _ in range(200)]
    wrong = 1 - same.count("none") / len(same)
    print(f"equal: {wrong:.1%} called; half the price: {half.count('new') / 2:.0f}% found; "
          f"twice: {twice.count('old') / 2:.0f}% found")  # fmt: skip
    # Measured: 5%, 67% and 42%. The smallest budget misses a lot, and "no clear winner" says so.
    assert wrong < 0.08
    assert half.count("new") > 110 and "old" not in half
    assert twice.count("old") > 60 and "new" not in twice


def test_a_test_does_not_end_on_its_first_lucky_days() -> None:
    old, new = days(*[(0, 20_000)] * 5), days(*[(9, 20_000)] * 5)
    assert learn.decide("cost_per_lead", old, new, False, LIM) is None
    assert learn.decide("cost_per_lead", old, new, True, LIM)[0] == "none"  # type: ignore[index]


def test_only_a_clear_result_counts_against_an_action() -> None:
    def past(action: str, verdict: str) -> dict[str, Any]:
        return {"action": action, "verdict": verdict,
                "result": {"metric": "cost_per_lead", "change_pct": 12}}  # fmt: skip

    newest_first = [past("cut", "unclear"), past("cut", "worse"), past("cut", "better"),
                    past("scale", "better"), past("scale", "worse")]  # fmt: skip
    assert learn.went_wrong(newest_first) == {"cut"}
    round_lost = {**past("refresh_creative", "worse"), "round": True}
    assert learn.went_wrong([round_lost, *newest_first]) == {"cut"}
    assert learn.remembered([round_lost, *newest_first]) == learn.remembered(newest_first)
    figures = learn.remembered(newest_first)
    assert figures["past_1"] == ("cost per lead after lowering a budget", "no clear change")
    assert figures["past_2"][1] == "+12% (worse)"


def test_what_went_wrong_here_makes_us_less_sure() -> None:
    case = a_case()
    one = advise.Draft.model_validate({"cause": "ad", "explanation": "x", "recommendations": [
        rec()]}).recommendations[0]  # fmt: skip
    assert advise.confidence(case, one) != "low"
    assert advise.confidence(replace(case, went_wrong=frozenset({one.action})), one) == "low"


# ---- a prediction against its result ----


async def leads(w: World, ad: str, day: date, n: int, good: int = 0) -> None:
    await w.sql(
        "WITH c AS (INSERT INTO contacts (tenant_id) VALUES (:t) RETURNING id), "
        "l AS (INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers, "
        "ad_external_id, created_at) SELECT :t, id, 'meta', gen_random_uuid()::text, '{}', :ad, "
        "CAST(:d AS date) + interval '3 hours' + make_interval(mins => n) "
        "FROM c, generate_series(1, :n) n RETURNING id, created_at) "
        "INSERT INTO lead_stages (tenant_id, lead_id, stage, set_by, created_at) "
        "SELECT :t, id, 'qualified', 'alice', created_at + interval '1 day' FROM l LIMIT :good",
        ad=ad, d=day, n=n, good=good,
    )  # fmt: skip


async def history(w: World, per_day: dict[str, list[int]], spend: int = 10_000) -> None:
    """Leads a day for each ad, oldest first, up to yesterday. Half of them are good."""
    await w.sql("DELETE FROM leads WHERE tenant_id = :t")
    await w.sql("DELETE FROM insights_daily WHERE tenant_id = :t")
    w.account.rows.clear()
    for ad, counts in per_day.items():
        campaign = w.account.things[ad].campaign_id or ""
        for ago, n in zip(range(len(counts), 0, -1), counts, strict=True):
            day = today() - timedelta(days=ago)
            w.account.rows.append(Insight(ad, campaign, day, spend, impressions=5000))
            await leads(w, ad, day, n, n // 2)
    await sync.sync(w.sessions["app"], w.tenant)


async def judged(w: World) -> list[tuple[Any, ...]]:
    await act.results(w.sessions["app"], w.tenant)
    return await w.sql(
        "SELECT verdict, result->>'why', result->>'expected', (result->>'change_pct')::int "
        "FROM recommendations WHERE verdict IS NOT NULL ORDER BY created_at"
    )


async def cut_days_ago(w: World, ago: int, before: int, after: int) -> UUID:
    """A budget cut, carried out `ago` days ago, with this many leads a day on each side."""
    [campaign] = await grown(w, ads=1)
    [one] = await advised(w, {**CUT, "expected_effect": effect("cost_per_lead", -40, -10, 7)})
    assert await click(w, one) == ""
    await go(w)
    await history(w, {running(w, campaign)[0]: [before] * (27 - ago) + [after] * ago})
    await w.sql("UPDATE changes SET applied_at = now() - make_interval(days => :n)", n=ago)
    await w.sql("DELETE FROM audit_log WHERE tenant_id = :t")  # the launch was long ago
    return one


@pytest.mark.parametrize(
    "after, said",
    [(9, ("better", None, "more")), (2, ("worse", None, "opposite")), (5, ("unclear", "chance"))],
)
async def test_what_was_done_is_held_against_what_was_promised(
    world: World, after: int, said: tuple[Any, ...]
) -> None:
    await cut_days_ago(world, 8, 5, after)
    [found] = await judged(world)
    assert found[: len(said)] == said, found
    assert await judged(world) == [found]  # once is enough


async def test_too_early_not_done_or_out_of_date_is_not_judged(world: World) -> None:
    one = await cut_days_ago(world, 8, 5, 9)
    check = "UPDATE recommendations SET content = jsonb_set(content, " \
            "'{expected_effect,check_after_days}', :n)"  # fmt: skip
    await world.sql(check, n="8")
    assert await judged(world) == []
    await world.sql(check, n="7")
    await world.sql("UPDATE ad_accounts SET last_synced_at = now() - interval '2 days'")
    assert await judged(world) == []
    await sync.sync(world.sessions["app"], world.tenant)
    await world.sql("UPDATE changes SET status = 'blocked' WHERE recommendation_id = :r", r=one)
    assert await judged(world) == []
    await world.sql("UPDATE changes SET status = 'applied' WHERE recommendation_id = :r", r=one)
    assert len(await judged(world)) == 1


@pytest.mark.parametrize("what", ["a budget", "by hand", "a stop", "elsewhere"])
async def test_when_something_else_changed_nobody_can_say(world: World, what: str) -> None:
    await cut_days_ago(world, 8, 5, 9)
    [(campaign,)] = await world.sql("SELECT action->>'target' FROM changes")
    if what == "a budget":
        await world.sql(
            "WITH d AS (INSERT INTO decisions (tenant_id, day, rule, target, inputs, reason, mode) "
            "VALUES (:t, current_date, 'x', 'x', '{}', 'x', 'supervised') RETURNING id) "
            "INSERT INTO changes (tenant_id, decision_id, account_id, action, summary, status, "
            "applied_at, expires_at) SELECT :t, d.id, account_id, action, summary, 'applied', "
            "now() - interval '3 days', now() FROM changes, d"
        )
    else:
        action = {"by hand": "meta.changed", "a stop": "watchdog.paused"}.get(what, "meta.changed")
        target = "another" if what == "elsewhere" else campaign
        await world.sql(
            "INSERT INTO audit_log (tenant_id, actor, action, target, before, after, created_at) "
            "VALUES (:t, 'x', :a, :c, '{\"daily_budget\": 1}', '{\"daily_budget\": 2}', "
            "now() - interval '3 days')",
            a=action, c=target,
        )  # fmt: skip
    [found] = await judged(world)
    expected = ("better", None) if what == "elsewhere" else ("unclear", "something_else")
    assert found[:2] == expected


async def test_an_older_lead_gets_no_more_time_than_a_new_one(world: World) -> None:
    """Good after three weeks is not good within five days, on either side."""
    [campaign] = await grown(world, ads=1)
    ad = running(world, campaign)[0]
    await history(world, {ad: [4] * 20})
    await world.sql("UPDATE lead_stages SET created_at = created_at + interval '9 days'")
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx, since = TenantContext(world.tenant, session), today() - timedelta(days=30)
        soon = await learn.load(ctx, "Australia/Sydney", since, 5)
        late = await learn.load(ctx, "Australia/Sydney", since, 15)
    assert sum(p.get("qualified", 0) for p in soon.values()) == 0
    assert sum(p.get("qualified", 0) for p in late.values()) == 40
    assert sum(p.get("leads", 0) for p in soon.values()) == 80


async def test_what_was_learned_reaches_the_next_look_and_only_theirs(
    world: World, tenants: tuple[UUID, UUID]
) -> None:
    await cut_days_ago(world, 8, 5, 2)
    await judged(world)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        case = await advise.load(ctx)
        assert case.went_wrong == {"cut"}
        assert "worse" in (await strategy.known(ctx)).figures["past_1"].shown
        assert "past_1" in json.dumps(advise.told(case), default=str)
    async with tenant_session(world.sessions["app"], tenants[1]) as session:
        other = TenantContext(tenants[1], session)
        assert await learn.record(other) == [] == await learn.tests(other)


# ---- tests of new ads ----


async def side_by_side(
    w: World, monkeypatch: pytest.MonkeyPatch, one: dict[str, Any] = NEW, **how: Any
) -> tuple[list[str], list[str]]:
    """New ads that run beside the old ones. Returns old, new."""
    [campaign] = await grown(w)
    await w.sign(offers=["demo", "trial"], daily_cap=100_000, weekly_cap=800_000,
                 monthly_cap=3_000_000)  # fmt: skip
    w.account.put(replace(w.account.things[campaign], daily_budget=ROOMY))
    await w.sql("UPDATE desired_objects SET spec = spec || :b WHERE kind = 'campaign'",
                b=json.dumps({"daily_budget_minor": ROOMY}))  # fmt: skip
    await sync.sync(w.sessions["app"], w.tenant)
    await w.sql("UPDATE ad_objects SET budget_changed_at = NULL")
    old = running(w, campaign)
    [r] = await advised(w, one)
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        await act.start(TenantContext(w.tenant, session), r, "alice", **how)
    await write(w, monkeypatch)
    await go(w)
    async with tenant_session(w.sessions["app"], w.tenant) as session:
        await act.publish(TenantContext(w.tenant, session), r, "alice")
    await go(w)
    assert await added(w) == ("live", "")
    return old, [a for a in running(w, campaign) if a not in old]


async def after(w: World, ago: int, old: dict[str, list[int]], new: dict[str, list[int]]) -> None:
    """As if the new ads had gone live `ago` days ago."""
    await act.results(w.sessions["app"], w.tenant)
    await w.sql("UPDATE ad_additions SET live_at = now() - make_interval(days => :n)", n=ago)
    await w.sql("UPDATE experiments SET started_on = :d", d=today() - timedelta(days=ago))
    await history(w, {**old, **new})
    await act.results(w.sessions["app"], w.tenant)


async def a_test(w: World) -> tuple[Any, ...]:
    [found] = await w.sql(
        "SELECT status, winner, change, measure, budget, max_days, hypothesis FROM experiments"
    )
    return found


async def test_every_test_is_fixed_before_it_starts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = await side_by_side(world, monkeypatch)
    status, winner, change, measure, budget, most, hypothesis = await a_test(world)
    assert (status, winner, change, measure) == ("planned", None, "message", "cost_per_qualified")
    assert "Show a real week being planned." in hypothesis and most == LIM.learn.test_days
    assert 0 < budget <= ROOMY * most // 2
    with pytest.raises(Exception, match="permission denied"):  # and nobody moves the goalposts
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            await session.execute(act.text("UPDATE experiments SET budget = 1"))
    await act.results(world.sessions["app"], world.tenant)
    assert (await a_test(world))[0] == "running"  # not decided on its first day
    [again] = await advised(world, NEW)
    assert await click(world, again) in ("test:running", "ads:too_many")


@pytest.mark.parametrize("who", ["new", "old"])
async def test_the_side_that_loses_is_paused(
    world: World, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    old, new = await side_by_side(world, monkeypatch)
    win, lose = [6] * 20, [0, 1] * 10
    await after(world, 20, {a: win if who == "old" else lose for a in old},
                {a: win if who == "new" else lose for a in new})  # fmt: skip
    assert (await a_test(world))[:2] == ("done", who)
    [(verdict, _, _, _)] = await judged(world)
    assert verdict == ("better" if who == "new" else "worse")
    await go(world, 2)
    left = running(world, world.account.things[old[0]].campaign_id or "")
    assert sorted(left) == sorted(new if who == "new" else old)
    assert budgets(world) == [ROOMY]  # a test costs nothing on top


async def test_without_a_winner_new_words_stay_beside_the_old_ones(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = await side_by_side(world, monkeypatch)
    await after(world, 28, {a: [4] * 27 for a in old}, {a: [4] * 27 for a in new})
    assert (await a_test(world))[:2] == ("done", "none")
    assert (await judged(world))[0][:2] == ("unclear", "chance")
    assert await queued(world) == []


async def test_without_a_winner_another_offer_goes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = await side_by_side(world, monkeypatch, OFFER, offer="trial", test=True)
    assert await queued(world) == []  # the old ones were not replaced
    await after(world, 28, {a: [4] * 27 for a in old}, {a: [4] * 27 for a in new})
    assert (await a_test(world))[1:4] == ("none", "offer", "cost_per_qualified")
    await go(world, 2)
    assert sorted(running(world, world.account.things[old[0]].campaign_id or "")) == sorted(old)


async def test_the_last_ads_are_never_paused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The winners are held up by Meta, so the losers stay on."""
    old, new = await side_by_side(world, monkeypatch)
    for ad in new:
        world.account.put(replace(world.account.things[ad], effective_status="DISAPPROVED"))
    await after(world, 20, {a: [0, 1] * 10 for a in old}, {a: [6] * 20 for a in new})
    assert (await a_test(world))[:2] == ("done", "new") and await queued(world) == []


async def test_a_stop_holds_a_test_as_well(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_act import spoil

    old, new = await side_by_side(world, monkeypatch)
    await act.results(world.sessions["app"], world.tenant)
    await spoil(world, "kill_switch")
    await after(world, 20, {a: [6] * 20 for a in old}, {a: [0, 1] * 10 for a in new})
    assert (await a_test(world))[0] == "running" and await queued(world) == []


async def test_a_small_budget_is_told_it_cannot_test(world: World) -> None:
    await grown(world)
    await world.sign(offers=["demo", "trial"])
    [offer] = await advised(world, OFFER)
    with pytest.raises(act.Refused, match="test:too_small"):
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            ctx = TenantContext(world.tenant, session)
            await act.start(ctx, offer, "alice", "trial", test=True)
    assert await world.sql("SELECT 1 FROM experiments") == []
    assert await click(world, offer, "trial") == ""  # without a test it may


async def test_no_test_without_its_ads(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await grown(world)
    monkeypatch.setattr(act, "_test", lambda *_: ("cost_per_lead", 1000, 28))
    [new] = await advised(world, {**NEW, "expected_effect": effect("click_rate", 10, 40)})
    assert await click(world, new) == ""
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await act.decline(TenantContext(world.tenant, session), new)
    assert (await a_test(world))[0] == "dropped"


async def test_another_form_can_be_tested_too(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world, ads=2)
    old = running(world, campaign)
    monkeypatch.setattr(act, "_test", lambda *_: ("cost_per_qualified", 1000, 28))
    await ask_for(world, [])
    [form] = await advised(world, FORM)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await act.start(TenantContext(world.tenant, session), form, "alice", test=True)
    await go(world, 2)
    assert await added(world) == ("live", "") and set(old) < set(running(world, campaign))


# ---- the weekly review ----


async def test_the_review_says_what_happened_why_and_what_is_next(
    client: AsyncClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await cut_days_ago(world, 5, 4, 2)
    await world.sql(
        "INSERT INTO memberships (tenant_id, clerk_user_id, role) VALUES (:t, 'alice', 'owner')"
    )

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise ai.AIError("the model is down")

    await world.sql("UPDATE diagnoses SET week = week - 7, created_at = now() - interval '7 days'")
    monkeypatch.setattr(ai, "ask", broken)
    monkeypatch.setenv("AI_MODE", "live")
    await advise.weekly(world.sessions["app"], world.tenant)
    await advise.run(world.sessions["app"], world.tenant)
    url, me = f"/tenants/{world.tenant}/review", auth("alice")
    page = (await client.get(url, headers=me)).json()
    [week] = page["weeks"]  # no words from the model, and still a review
    now, before = week["figures"]["now"], week["figures"]["before"]
    assert (now["leads"], before["leads"]) == (5 * 2 + 2 * 4, 28)
    assert now["spend"] == 70_000 and now["qualified"] == 8  # yesterday's are not good yet
    assert before["qualified"] == 12  # as it was known that evening
    assert [h["kind"] for h in week["figures"]["happened"]] == ["change"]
    assert week["code_why"] and week["explanation"] is None
    [check] = page["checks"]
    assert check["on"][:10] == (datetime.now(UTC) + timedelta(days=3)).date().isoformat()
    assert page["record"] == [] == page["tests"]
    assert (await client.get(url, headers=auth("mallory"))).status_code in (403, 404)


async def test_ads_left_waiting_can_still_be_let_out_after_the_next_look(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    [campaign] = await grown(world)
    [new] = await advised(world, NEW)
    assert await click(world, new) == ""
    await write(world, monkeypatch)
    await go(world)
    await advised(world, CUT)  # a week later
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        assert (await learn.review(ctx))["open"][0]["ads_ready"]
        assert [str(e["id"]) for e in (await advise.shown(ctx))["earlier"]] == [str(new)]
        assert (await act.shown(ctx))["done"][str(new)]["new_ads"]["status"] == "waiting"
        await act.publish(ctx, new, "alice")
    await go(world)
    assert await added(world) == ("live", "") and len(running(world, campaign)) == 6
