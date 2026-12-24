"""Every denial reason, then: no sequence of allowed actions can exceed a cap."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from core.contract import ActionKind, Allowed, ProposedAction
from core.killswitch import KillSwitch
from core.mandates import Mandate
from core.policy import (
    AccountState,
    Denied,
    Snapshot,
    Spend,
    action_hash,
    evaluate,
    load_config,
)

CONFIG = load_config()
SYDNEY = ZoneInfo("Australia/Sydney")
NOW = datetime(2026, 3, 11, 2, 0, tzinfo=UTC)  # Wednesday

MANDATE = Mandate(
    version=3,
    signed_at=NOW - timedelta(days=30),
    daily_cap=10_000,
    weekly_cap=60_000,
    monthly_cap=250_000,
    max_step_pct=20,
    cooldown_hours=72,
    offers=["demo"],
    locations=["AU", "NZ"],
    mode="autopilot",
    watchdog_may_pause=True,
    starts_at=NOW - timedelta(days=30),
    ends_at=NOW + timedelta(days=300),
)

GOOD = Snapshot(
    now=NOW,
    product_key="meta_ads",
    timezone="Australia/Sydney",
    mandate=MANDATE,
    operator_mode="autopilot",
    kill_switches=[],
    committed={"c1": 3000},
    spend=Spend(1000, 5000, 20_000, NOW - timedelta(minutes=30)),
    last_budget_change={"c1": NOW - timedelta(days=5)},
    account=AccountState(active=True, restricted=False, consecutive_errors=0),
    writes_today=0,
)

RAISE = ProposedAction(
    name="set_budget",
    kind=ActionKind.SPEND,
    target="c1",
    account_id="act_1",
    mandate_version=3,
    daily_budget_minor=3600,
    offer="demo",
    locations=("AU",),
)
PAUSE = ProposedAction("pause", ActionKind.REDUCE_RISK, "c1", "act_1")


def reasons(action: ProposedAction = RAISE, **changes: Any) -> tuple[str, ...]:
    verdict = evaluate(action, replace(GOOD, **changes), CONFIG)
    return verdict.reasons if isinstance(verdict, Denied) else ()


def test_the_baseline_is_allowed() -> None:
    verdict = evaluate(RAISE, GOOD, CONFIG)
    assert isinstance(verdict, Allowed)
    assert verdict.action_hash == action_hash(RAISE) and verdict.mandate_version == 3


def mandate(**changes: Any) -> Mandate:
    return MANDATE.model_copy(update=changes)


@pytest.mark.parametrize(
    ("expected", "changes"),
    [
        *[
            (f"unavailable:{name}", {name: None})
            for name in ("timezone", "mandate", "operator_mode", "kill_switches", "committed",
                         "spend", "last_budget_change", "account", "writes_today")
        ],
        ("mode:shadow", {"operator_mode": "shadow"}),
        ("mode:shadow", {"mandate": mandate(mode="shadow")}),
        ("mode:approval_required", {"operator_mode": "supervised"}),
        ("kill_switch", {"kill_switches": [KillSwitch("global")]}),
        ("kill_switch", {"kill_switches": [KillSwitch("tenant")]}),
        ("kill_switch", {"kill_switches": [KillSwitch("product", "meta_ads")]}),
        ("kill_switch", {"kill_switches": [KillSwitch("account", "act_1")]}),
        ("mandate:out_of_date", {"mandate": mandate(ends_at=NOW)}),
        ("mandate:out_of_date", {"mandate": mandate(starts_at=NOW + timedelta(1))}),
        ("mandate:version", {"mandate": mandate(version=4)}),
        ("mandate:offer", {"mandate": mandate(offers=["other"])}),
        ("mandate:location", {"mandate": mandate(locations=["NZ"])}),
        ("account:restricted", {"account": AccountState(True, True, 0)}),
        ("account:inactive", {"account": AccountState(False, False, 0)}),
        ("account:queue_stopped", {"account": AccountState(True, False, 3)}),
        ("writes:daily_limit", {"writes_today": 10}),
        ("spend:stale", {"spend": Spend(0, 0, 0, NOW - timedelta(hours=5))}),
        ("spend:stale", {"spend": Spend(0, 0, 0, NOW + timedelta(hours=1))}),
        ("cap:daily", {"mandate": mandate(daily_cap=6000)}),
        ("cap:daily", {"spend": Spend(10_001, 10_001, 10_001, NOW)}),
        ("cap:weekly", {"spend": Spend(0, 45_000, 45_000, NOW)}),
        ("cap:monthly", {"spend": Spend(0, 0, 200_000, NOW)}),
        ("step:too_large", {"committed": {"c1": 2000}}),
        ("step:cooldown", {"last_budget_change": {"c1": NOW - timedelta(hours=71)}}),
        ("check_failed:ZoneInfoNotFoundError", {"timezone": "Nowhere/City"}),
    ],
)
def test_each_denial(expected: str, changes: dict[str, Any]) -> None:
    assert expected in reasons(**changes)


def test_unmatched_kill_switches_and_launch_write_limit() -> None:
    others = [KillSwitch("product", "other"), KillSwitch("account", "act_2")]
    assert reasons(kill_switches=others) == ()
    assert reasons(writes_today=99, launching=True) == ()


def test_approval_covers_only_the_exact_action() -> None:
    assert reasons(operator_mode="supervised", approved_hash=action_hash(RAISE)) == ()
    bigger = replace(RAISE, daily_budget_minor=3601)
    assert "step:too_large" in reasons(bigger, approved_hash=action_hash(RAISE))
    assert "mode:approval_required" in reasons(
        replace(RAISE, daily_budget_minor=3500),
        operator_mode="supervised",
        approved_hash=action_hash(RAISE),
    )


def test_missing_budget_is_denied_whatever_the_kind() -> None:
    sneaky = replace(RAISE, name="activate", kind=ActionKind.NEUTRAL, daily_budget_minor=None)
    assert "unavailable:daily_budget" in reasons(sneaky)


def test_lowering_a_budget_is_allowed_while_over_cap() -> None:
    lower = replace(RAISE, daily_budget_minor=2500)
    assert reasons(lower, spend=Spend(1000, 59_000, 249_000, NOW)) == ()


def test_pause_passes_when_everything_else_is_broken() -> None:
    broken = dict(
        kill_switches=[KillSwitch("global")],
        account=AccountState(True, False, 99),
        writes_today=999,
        spend=None,
        committed=None,
        last_budget_change=None,
        timezone=None,
    )
    assert reasons(PAUSE, **broken) == ()
    assert reasons(PAUSE, mandate=None, operator_mode=None) == ()


def test_pause_still_respects_shadow_supervised_and_restriction() -> None:
    assert reasons(PAUSE, operator_mode="shadow") == ("mode:shadow",)
    assert reasons(PAUSE, operator_mode="supervised") == ("mode:approval_required",)
    assert reasons(PAUSE, account=AccountState(True, True, 0)) == ("account:restricted",)


def test_calling_a_raise_a_pause_reduction_does_not_skip_checks() -> None:
    disguised = replace(RAISE, kind=ActionKind.REDUCE_RISK)
    assert "kill_switch" in reasons(disguised, kill_switches=[KillSwitch("global")])


def period(day: date) -> tuple[tuple[int, int], tuple[int, int]]:
    return day.isocalendar()[:2], (day.year, day.month)


steps = st.lists(
    st.tuples(
        st.sampled_from(["set_budget", "activate", "pause"]),
        st.sampled_from(["c1", "c2", "c3"]),
        st.integers(0, 20_000),  # requested budget
        st.integers(0, 9),  # days that pass afterwards
    ),
    max_size=40,
)


@settings(max_examples=300, deadline=None)
@given(
    steps,
    st.integers(1000, 20_000),
    st.integers(1, 9),
    st.integers(1, 6),
    st.lists(st.booleans(), min_size=1, max_size=40),
)
def test_no_sequence_of_actions_can_exceed_a_cap(
    sequence: list[tuple[str, str, int, int]],
    daily: int,
    days_per_week: int,
    weeks: int,
    spends: list[bool],
) -> None:
    """Each day spends nothing or as much as Meta may: the full overspend factor, within seven
    budgets per Sunday to Saturday week."""
    m = mandate(
        daily_cap=daily,
        # From barely one day's budget upwards, so each cap is sometimes the binding one.
        weekly_cap=daily * days_per_week,
        monthly_cap=daily * days_per_week * weeks,
        max_step_pct=100,
        cooldown_hours=0,
        starts_at=NOW - timedelta(1),
        ends_at=NOW + timedelta(days=4000),
    )
    now, committed, week, month, meta_week, day = NOW, {}, 0, 0, 0, 0
    for name, target, budget, days in sequence:
        action = replace(RAISE, name=name, target=target, daily_budget_minor=budget)
        if name == "pause":
            action = replace(PAUSE, target=target)
        snapshot = replace(
            GOOD,
            now=now,
            mandate=m,
            committed=dict(committed),
            spend=Spend(0, week, month, now),
            last_budget_change={},
        )
        if isinstance(evaluate(action, snapshot, CONFIG), Allowed):
            if name == "pause":
                committed.pop(target, None)
            else:
                committed[target] = budget
        total = sum(committed.values())
        assert total * CONFIG.daily_overspend <= daily

        for _ in range(days):
            day += 1
            today = now.astimezone(SYDNEY).date()
            most = min(total * CONFIG.daily_overspend, total * 7 - meta_week)
            spent = int(max(most, 0)) if spends[day % len(spends)] else 0
            week, month, meta_week = week + spent, month + spent, meta_week + spent
            assert spent <= m.daily_cap and week <= m.weekly_cap and month <= m.monthly_cap
            now += timedelta(days=1)
            tomorrow = now.astimezone(SYDNEY).date()
            week = week if period(today)[0] == period(tomorrow)[0] else 0
            month = month if period(today)[1] == period(tomorrow)[1] else 0
            meta_week = 0 if tomorrow.weekday() == 6 else meta_week


def test_a_week_that_spans_two_of_metas_weeks_is_counted() -> None:
    """Monday to Saturday can use a full Sunday to Saturday allowance, and Sunday starts anew."""
    tight = mandate(weekly_cap=RAISE.daily_budget_minor * 8)  # type: ignore[operator]
    assert "cap:weekly" in reasons(mandate=tight)
