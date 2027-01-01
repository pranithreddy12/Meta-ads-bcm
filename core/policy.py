"""Deny by default. evaluate() is pure: whatever the caller could not load is None, and None
denies. Pauses are the exception: only shadow/supervised mode and a restricted account stop one.

Caps are guaranteed for committed budget with overspend headroom, not for actual spend. Part of
each cap is also held back for what is spent before it can be seen."""

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel
from sqlalchemy import text

from core import audit, killswitch, mandates
from core.contract import Allowed, ProposedAction, TenantContext
from core.killswitch import KillSwitch
from core.mandates import Mandate, Mode

MODES: tuple[Mode, ...] = ("shadow", "supervised", "autopilot")  # strictest first


class PolicyConfig(BaseModel):
    daily_overspend: float
    max_writes_per_day: int
    max_consecutive_errors: int
    max_spend_data_age_minutes: int
    approval_ttl_minutes: int
    write_pace_seconds: float = 2
    weekly_spend_multiple: float = 7
    warmup_days: int = 3
    report_lag_hours: float = 24
    check_minutes: float = 15


def load_config(path: Path = Path("config/policy.yaml")) -> PolicyConfig:
    return PolicyConfig.model_validate(yaml.safe_load(path.read_text("utf-8")))


@dataclass(frozen=True)
class Spend:
    """Actual spend in the current day, week (from Monday) and month, account timezone."""

    today: int
    week: int
    month: int
    observed_at: datetime


@dataclass(frozen=True)
class AccountState:
    active: bool
    restricted: bool
    consecutive_errors: int
    # Caps are in the tenant's currency and spend is in the account's. Nothing converts.
    currency_differs: bool = False
    warming_up: bool = False  # read-only for the first days after connecting


@dataclass(frozen=True)
class Snapshot:
    now: datetime
    product_key: str
    timezone: str | None = None
    mandate: Mandate | None = None
    operator_mode: Mode | None = None
    kill_switches: Sequence[KillSwitch] | None = None
    committed: Mapping[str, int] | None = None  # daily budget of each active budget holder
    spend: Spend | None = None
    last_budget_change: Mapping[str, datetime] | None = None
    account: AccountState | None = None
    writes_today: int | None = None
    launching: bool = False
    approved_hash: str | None = None  # the action a person clicked on


@dataclass(frozen=True)
class Denied:
    action_hash: str
    reasons: tuple[str, ...]


def action_hash(action: ProposedAction) -> str:
    canonical = json.dumps(asdict(action), sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def effective_mode(snapshot: Snapshot) -> Mode | None:
    known = [m for m in (snapshot.operator_mode, snapshot.mandate and snapshot.mandate.mode) if m]
    return min(known, key=MODES.index) if known else None


def _mode_reasons(mode: Mode | None, digest: str, snapshot: Snapshot) -> list[str]:
    if mode == "shadow":
        return ["mode:shadow"]
    if mode == "supervised" and snapshot.approved_hash != digest:
        return ["mode:approval_required"]
    return []


def _worst(start: date, days: int, config: PolicyConfig) -> float:
    """The most a daily budget of 1 can spend over `days` from `start`: each day up to
    daily_overspend, each of Meta's Sunday to Saturday weeks up to weekly_spend_multiple."""
    total, run = 0.0, (5 - start.weekday()) % 7 + 1  # days up to and including Saturday
    while days > 0:
        n = min(run, days)
        total += min(config.daily_overspend * n, config.weekly_spend_multiple)
        days, run = days - n, 7
    return total


def held_back(config: PolicyConfig) -> tuple[float, float]:
    """Days of a daily budget to hold back for today, and for a week or month. Reporting a day
    late cannot be held for inside a day, so today only covers the time between checks."""
    between = config.check_minutes / 1440
    return (
        config.daily_overspend * between,
        config.daily_overspend * (config.report_lag_hours / 24 + between),
    )


def smallest_caps(daily: int, config: PolicyConfig) -> tuple[int, int]:
    """The least daily and weekly caps that let `daily` of budget run."""
    soon, late = held_back(config)
    weeks = max(_worst(date(2024, 1, 1 + d), 7, config) for d in range(7))
    return (
        math.ceil(daily * (config.daily_overspend + soon)),
        math.ceil(daily * (weeks + late)),
    )


def monthly_factor(config: PolicyConfig) -> float:
    """How much of a monthly cap one unit of daily budget needs."""
    months = max(_worst(date(2024, 1, 1 + d), 31, config) for d in range(7))
    return months + held_back(config)[1]


def reserve(total: int, config: PolicyConfig) -> int:
    """What to hold back from a week's or month's cap for `total` of daily budgets."""
    return math.ceil(total * held_back(config)[1])


def _cap_reasons(
    action: ProposedAction, s: Snapshot, m: Mandate, config: PolicyConfig
) -> list[str]:
    assert action.daily_budget_minor is not None
    assert s.committed is not None and s.spend is not None and s.timezone is not None
    before = sum(s.committed.values())
    total = before - s.committed.get(action.target, 0) + action.daily_budget_minor
    # Lowering an existing budget cannot take us further over a cap.
    if action.target in s.committed and total <= before:
        return []

    today = s.now.astimezone(ZoneInfo(s.timezone)).date()
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    f = config.daily_overspend
    soon, late = held_back(config)
    reasons = []
    if total * (f + soon) > m.daily_cap or s.spend.today > m.daily_cap:
        reasons.append("cap:daily")
    for name, spent, cap, days_left, full, first_weekdays in (
        ("weekly", s.spend.week, m.weekly_cap, 7 - today.weekday(), 7, (0,)),  # a Monday
        ("monthly", s.spend.month, m.monthly_cap, (next_month - today).days, 31, range(7)),
    ):
        # Both the rest of this period and any later full one must fit. 2024-01-01 is a Monday.
        later = max(_worst(date(2024, 1, 1 + d), full, config) for d in first_weekdays)
        worst = max(spent + total * _worst(today, days_left, config), total * later)
        if worst + total * late > cap:
            reasons.append(f"cap:{name}")
    return reasons


def _reasons(
    action: ProposedAction, s: Snapshot, config: PolicyConfig, digest: str
) -> list[str]:
    mode = effective_mode(s)
    restricted = ["account:restricted"] if s.account and s.account.restricted else []
    if action.name == "pause":
        return _mode_reasons(mode, digest, s) + restricted

    missing = [
        f"unavailable:{name}"
        for name in (
            "timezone",
            "mandate",
            "operator_mode",
            "kill_switches",
            "committed",
            "spend",
            "last_budget_change",
            "account",
            "writes_today",
        )
        if getattr(s, name) is None
    ]
    if action.daily_budget_minor is None or action.daily_budget_minor < 0:
        missing.append("unavailable:daily_budget")
    # Report what can still be judged, so every failure is logged.
    reasons = missing + _mode_reasons(mode, digest, s) + restricted

    if s.kill_switches is not None and any(
        k.matches(s.product_key, action.account_id) for k in s.kill_switches
    ):
        reasons.append("kill_switch")
    m = s.mandate
    if m is not None:
        if not m.starts_at <= s.now < m.ends_at:
            reasons.append("mandate:out_of_date")
        if action.mandate_version != m.version:
            reasons.append("mandate:version")
        if action.offer not in m.offers:
            reasons.append("mandate:offer")
        if not action.locations or not set(action.locations) <= set(m.locations):
            reasons.append("mandate:location")
        elif m.area and action.area != m.area.model_dump():
            reasons.append("mandate:area")
    if s.account is not None:
        if s.account.currency_differs:
            reasons.append("account:currency_differs")
        if s.account.warming_up:
            reasons.append("account:warming_up")
        if not s.account.active:
            reasons.append("account:inactive")
        if s.account.consecutive_errors >= config.max_consecutive_errors:
            reasons.append("account:queue_stopped")
    if (
        s.writes_today is not None
        and s.writes_today >= config.max_writes_per_day
        and not s.launching
    ):
        reasons.append("writes:daily_limit")
    if s.spend is not None and not (
        timedelta(0)
        <= s.now - s.spend.observed_at
        <= timedelta(minutes=config.max_spend_data_age_minutes)
    ):
        reasons.append("spend:stale")
    if missing or m is None or s.committed is None or s.last_budget_change is None:
        return reasons

    current = s.committed.get(action.target)
    new = action.daily_budget_minor
    assert new is not None
    if current is not None and new != current:
        if abs(new - current) * 100 > current * m.max_step_pct:
            reasons.append("step:too_large")
        changed = s.last_budget_change.get(action.target)
        if changed and s.now - changed < timedelta(hours=m.cooldown_hours):
            reasons.append("step:cooldown")
    return reasons + _cap_reasons(action, s, m, config)


def evaluate(action: ProposedAction, snapshot: Snapshot, config: PolicyConfig) -> Allowed | Denied:
    digest = action_hash(action)
    try:
        reasons = _reasons(action, snapshot, config, digest)
    except Exception as error:  # a check that cannot complete is a denial
        reasons = [f"check_failed:{type(error).__name__}"]
    if reasons:
        return Denied(digest, tuple(reasons))
    return Allowed(
        digest,
        snapshot.mandate.version if snapshot.mandate else 0,
        snapshot.now + timedelta(minutes=config.approval_ttl_minutes),
    )


async def decide(
    ctx: TenantContext, action: ProposedAction, snapshot: Snapshot, config: PolicyConfig
) -> Allowed | Denied:
    """evaluate() and record the answer."""
    verdict = evaluate(action, snapshot, config)
    await audit.record(
        ctx.session,
        ctx.tenant_id,
        "policy",
        "policy.allowed" if isinstance(verdict, Allowed) else "policy.denied",
        action.target,
        after={"action": asdict(action), "verdict": asdict(verdict)},
        mandate_version=snapshot.mandate.version if snapshot.mandate else None,
    )
    return verdict


async def load_controls(ctx: TenantContext, product_key: str, now: datetime) -> Snapshot:
    """What phase 1 can load. Account, budgets and spend arrive with phase 3; until then every
    action except a pause is denied as unavailable."""
    mode = await ctx.session.scalar(
        text("SELECT mode FROM product_installs WHERE product_key = :k AND status = 'installed'"),
        {"k": product_key},
    )
    return Snapshot(
        now=now,
        product_key=product_key,
        timezone=await ctx.session.scalar(text("SELECT timezone FROM tenants")),
        mandate=await mandates.latest(ctx),
        operator_mode=mode,
        kill_switches=await killswitch.active(ctx),
    )
