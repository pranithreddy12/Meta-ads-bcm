"""Pause everything in one tenant's ad account, then read Meta back to see that it happened.

Used by the button (API) and by the watchdog, for the client's switch and the operator's.
Like the watchdog, it shares no code with the optimiser or the launcher, and it asks no mandate:
stopping is always allowed."""

import logging
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.watchdog.meta import Guard, LiveGuard, may_write_live
from core import alerts, audit, vault
from core.contract import TenantContext
from core.db import Sessions, tenant_session

log = logging.getLogger(__name__)
simulated: Guard | None = None  # set by the process entry point

# A switch that covers this tenant's Meta ads: its own, or one the operator set on the
# platform, on this product or on this ad account (:a).
COVERS = (
    "active AND NOT (scope = 'product' AND target <> 'meta_ads') "
    "AND NOT (scope = 'account' AND target <> :a)"
)
_OURS = "active AND scope = 'tenant' AND NOT by_operator"


def _latest_outcome(moment: str, switches: str) -> str:
    """The last pause outcome recorded since `moment` of the switches. No row: none is active."""
    return (
        f"SELECT a.action FROM (SELECT {moment}(created_at) AS at FROM kill_switches WHERE "
        f"{switches}) k LEFT JOIN LATERAL (SELECT action FROM audit_log WHERE actor = 'pause' "
        "AND created_at >= k.at ORDER BY created_at DESC LIMIT 1) a ON true "
        "WHERE k.at IS NOT NULL"
    )


_SINCE_PRESSED = text(_latest_outcome("min", _OURS))
# Since the newest switch, so that each new press gets its own record.
_SINCE_NEWEST = text(_latest_outcome("max", COVERS))


async def state(session: AsyncSession) -> str | None:
    """None if the button is not pressed. 'paused' only after Meta confirmed it."""
    row = (await session.execute(_SINCE_PRESSED)).first()
    if row is None:
        return None
    return "paused" if row.action == "pause.confirmed" else "not_confirmed"


async def _stop(guard: Guard | None, token: vault.Secret | None, account_id: str | None) -> tuple[
    list[str], str
]:
    """(campaigns paused, why it is not confirmed)."""
    if not account_id or token is None:
        return [], "there is no working Meta connection"
    guard = LiveGuard() if may_write_live(account_id) else guard
    if guard is None:
        return [], "this process may not write to the ad account"
    paused: list[str] = []
    try:
        for campaign in await guard.active_campaigns(token, account_id):
            try:
                await guard.pause(token, campaign)
                paused.append(campaign)
            except Exception:
                log.exception("could not pause campaign %s", campaign)
        left = await guard.active_campaigns(token, account_id)  # read back
    except Exception:
        log.exception("could not read the campaigns of %s", account_id)
        return paused, "Meta could not be read"
    return paused, f"still running: {', '.join(left)}" if left else ""


async def pause_ads(sessions: Sessions, tenant_id: UUID, guard: Guard | None = None) -> str:
    account_id, problem = None, "the Meta connection could not be opened"
    paused: list[str] = []
    try:
        async with tenant_session(sessions, tenant_id) as session:
            account_id = await session.scalar(
                text(
                    "SELECT external_ids->>'ad_account_id' FROM connections "
                    "WHERE tenant_id = :t AND provider = 'meta_business' AND status = 'active'"
                ),
                {"t": tenant_id},
            )
            token = await vault.load(
                TenantContext(tenant_id, session), vault.LocalKeys.from_env(), "meta_business"
            )
        paused, problem = await _stop(guard or simulated, token, account_id)
    except Exception:  # whatever broke, the answer is "not confirmed", never an error page
        log.exception("pause failed for tenant %s", tenant_id)
    action = "pause.failed" if problem else "pause.confirmed"
    async with tenant_session(sessions, tenant_id) as session:
        row = (await session.execute(_SINCE_NEWEST, {"a": account_id or ""})).first()
        news = bool(paused) or row is None or row.action != action
        if news:
            await audit.record(
                session,
                tenant_id,
                "pause",
                action,
                account_id or "",
                after={"reasons": problem or "Your ads are paused.", "paused": paused},
            )
    if news and problem:
        await alerts.operator(
            "Pause NOT confirmed",
            f"Tenant {tenant_id}, account {account_id}: {problem}. Pause it in Ads Manager.",
        )
    return "not_confirmed" if problem else "paused"
