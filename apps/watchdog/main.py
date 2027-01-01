"""Independent spend guard: python -m apps.watchdog.main

Its own process, database role and Meta client. It pauses when spend comes within a safety
reserve of a mandate cap, when a campaign spends far above its usual pace, or when a kill switch
covers the account: the client's "Pause everything", or the operator's for the platform, this
product or the account.
It never unpauses."""

import asyncio
import logging
import math
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import yaml
from sqlalchemy import text

from apps.watchdog.meta import Guard, LiveGuard, may_write_live
from apps.watchdog.pause import COVERS, pause_ads
from core import alerts, audit, redact, vault
from core.contract import TenantContext
from core.db import Sessions, make_sessions, tenant_session
from simulator.account import SimulatedAccount

log = logging.getLogger("watchdog")
RULES = Path("config/watchdog.yaml")


def thresholds() -> dict[str, float]:
    loaded: dict[str, float] = yaml.safe_load(RULES.read_text("utf-8"))
    return loaded


async def spikes(guard: Guard, token: vault.Secret, account_id: str, today: date) -> list[str]:
    """Campaigns whose spend today is far above what they usually spend in a whole day."""
    rules = thresholds()
    found = []
    spend = await guard.daily_spend(token, account_id, today - timedelta(days=7), today)
    for campaign, days in sorted(spend.items()):
        usual = [amount for day, amount in days.items() if day < today and amount]
        if len(usual) >= rules["spike_min_days"]:
            if days.get(today, 0) > rules["spike_multiple"] * sum(usual) / len(usual):
                found.append(campaign)
    return found


async def check_tenant(
    sessions: Sessions, tenant_id: UUID, simulated: Guard | None, now: datetime
) -> list[str]:
    """Returns the reasons to stop, after acting on them."""
    async with tenant_session(sessions, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        account_id = await session.scalar(
            text(
                "SELECT external_ids->>'ad_account_id' FROM connections "
                "WHERE tenant_id = :t AND provider = 'meta_business' AND status = 'active'"
            ),
            {"t": tenant_id},
        )
        mandate = (
            await session.execute(
                text(
                    "SELECT version, daily_cap, weekly_cap, monthly_cap, watchdog_may_pause "
                    "FROM mandates ORDER BY version DESC LIMIT 1"
                )
            )
        ).first()
        # None: no switch. True: the client pressed theirs. False: only the operator did.
        stopped = await session.scalar(
            text(
                "SELECT bool_or(scope = 'tenant' AND NOT by_operator) FROM kill_switches "
                f"WHERE {COVERS}"
            ),
            {"a": account_id or ""},
        )
        token = await vault.load(ctx, vault.LocalKeys.from_env(), "meta_business")
    if stopped is not None:  # first, needing no mandate or spend: nothing may stand in its way
        await pause_ads(sessions, tenant_id, simulated)
        return ["client_pause" if stopped else "operator_stop"]
    if not account_id or mandate is None or token is None:
        return []  # nothing is connected or authorised

    guard = LiveGuard() if may_write_live(account_id) else simulated
    if guard is None:
        raise RuntimeError("live writes are off for this ad account: cannot guard it")

    reasons: list[str] = []
    today = now.astimezone(ZoneInfo(await guard.timezone(token, account_id))).date()
    # Stop short of each cap by what can be spent before it shows up here.
    rules = thresholds()
    budgets = await guard.daily_budgets(token, account_id)
    between = rules["check_minutes"] / 1440
    late = rules["report_lag_hours"] / 24 + between
    for name, since, cap, unseen_days in (
        ("daily", today, mandate.daily_cap, between),
        ("weekly", today - timedelta(days=today.weekday()), mandate.weekly_cap, late),
        ("monthly", today.replace(day=1), mandate.monthly_cap, late),
    ):
        held = math.ceil(budgets * rules["overspend"] * unseen_days)
        if await guard.spend(token, account_id, since, today) >= cap - held:
            reasons.append(f"cap_{name}")
    spiking = await spikes(guard, token, account_id, today)
    if not reasons and not spiking:
        return []

    running = await guard.active_campaigns(token, account_id)
    # A cap stops everything; a spike stops the campaign that is spiking.
    active = running if reasons else [c for c in running if c in spiking]
    reasons += [f"spike_{c}" for c in spiking]
    paused, failed = [], []
    if mandate.watchdog_may_pause:
        for campaign in active:
            try:
                await guard.pause(token, campaign)
                paused.append(campaign)
            except Exception:
                log.exception("could not pause campaign %s", campaign)
                failed.append(campaign)
    if active:
        log.error("tenant %s: %s, paused %s, failed %s", tenant_id, reasons, paused, failed)
        async with tenant_session(sessions, tenant_id) as session:
            # Alert-only repeats once a day; every actual pause is recorded.
            seen = not paused and await session.scalar(
                text(
                    "SELECT 1 FROM audit_log WHERE actor = 'watchdog' AND target = :a "
                    "AND created_at > now() - interval '1 day'"
                ),
                {"a": account_id},
            )
            if not seen:
                await audit.record(
                    session,
                    tenant_id,
                    "watchdog",
                    "watchdog.paused" if paused else "watchdog.alert",
                    account_id,
                    after={"reasons": reasons, "paused": paused, "failed": failed},
                    mandate_version=mandate.version,
                )
        if not seen:
            what = "spend spike" if spiking else "cap reached"
            outcome = f"paused {', '.join(paused)}"
            if failed or not paused:
                what += ", NOT paused"
                why = "pausing failed" if failed else "the mandate does not allow it"
                outcome = f"still running {', '.join(failed or active)}: {why}"
            await alerts.operator(
                f"Watchdog: {what}",
                f"Tenant {tenant_id}, account {account_id}: {', '.join(reasons)}; {outcome}.",
            )
    return reasons


async def unreadable(sessions: Sessions, tenant_id: UUID) -> None:
    """A tenant we cannot check is a tenant we are not guarding. Alerts once a day."""
    try:
        async with tenant_session(sessions, tenant_id) as session:
            if await session.scalar(
                text(
                    "SELECT 1 FROM audit_log WHERE action = 'watchdog.unreadable' "
                    "AND created_at > now() - interval '1 day'"
                )
            ):
                return
            await audit.record(session, tenant_id, "watchdog", "watchdog.unreadable", "")
    except Exception:
        log.exception("could not record the failed check for tenant %s", tenant_id)
    await alerts.operator(
        "Watchdog cannot read spend",
        f"Tenant {tenant_id} is not being guarded. Check the connection and Ads Manager.",
    )


async def run_once(
    sessions: Sessions, simulated: Guard | None = None, now: datetime | None = None
) -> dict[UUID, list[str]]:
    """Every connected tenant. One failure never stops the others."""
    async with sessions() as session:
        tenants = (
            await session.execute(
                text("SELECT tenant_id FROM connections WHERE provider = 'meta_business'")
            )
        ).scalars().all()
    results: dict[UUID, list[str]] = {}
    for tenant in tenants:
        tenant_id = UUID(str(tenant))
        try:
            results[tenant_id] = await check_tenant(
                sessions, tenant_id, simulated, now or datetime.now(UTC)
            )
        except Exception:
            log.exception("watchdog check failed for tenant %s", tenant_id)
            await unreadable(sessions, tenant_id)
    return results


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    redact.install()
    alerts.check_mail()
    sessions = make_sessions(os.environ["DATABASE_URL_WATCHDOG"])
    every = int(os.environ.get("WATCHDOG_EVERY_SECONDS", "900"))
    simulated = None if os.environ.get("META_LIVE_READ") == "1" else SimulatedAccount()
    while True:
        try:
            log.info("checked %s tenants", len(await run_once(sessions, simulated)))
        except Exception:
            log.exception("watchdog cycle failed")
        await asyncio.sleep(every)


if __name__ == "__main__":
    asyncio.run(main())
