"""Each campaign's Meta spend cap: what it has spent over its life plus its share of what is
still allowed this month. Shares are by daily budget and never add up to more than that.

Meta counts a campaign's cap over its whole life, so it is set again each month, and whenever a
campaign or budget is added or changed or a new mandate is signed. If an update fails the old
cap stays and the operator is told."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text

from core import alerts, audit, policy
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import ingest, launch, optimiser, sync
from products.meta_ads.meta.client import AccountRestricted, Kind, MetaClient, MetaError

log = logging.getLogger(__name__)


class Failed(Exception): ...


@dataclass(frozen=True)
class _Campaign:
    id: str
    meta_id: str
    budget: int


_OURS = text(
    "SELECT d.id, d.meta_id, (d.spec->>'daily_budget_minor')::bigint AS budget "
    "FROM desired_objects d LEFT JOIN ad_objects o ON o.meta_id = d.meta_id "
    "WHERE d.kind = 'campaign' AND d.meta_id IS NOT NULL "
    "AND coalesce(o.status, '') NOT IN ('DELETED', 'ARCHIVED') "
    "AND coalesce(o.effective_status, '') <> 'GONE' ORDER BY d.meta_id"
)


def share(left: int, budget: int, total: int) -> int:
    return left * budget // total if total else 0


async def _campaigns(ctx: TenantContext) -> list[_Campaign]:
    return [_Campaign(str(r.id), r.meta_id, r.budget) for r in await ctx.session.execute(_OURS)]


async def _state(app: Sessions, tenant_id: UUID, now: datetime) -> policy.Snapshot:
    async with tenant_session(app, tenant_id) as session:
        return await optimiser.snapshot(TenantContext(tenant_id, session), now)


def _may_write(state: policy.Snapshot) -> bool:
    """Shadow writes nothing, and a restricted or odd-currency account is left as it is."""
    a = state.account
    return (
        state.mandate is not None
        and policy.effective_mode(state) in ("supervised", "autopilot")
        and a is not None
        and a.active
        and not a.restricted
        and not a.currency_differs
    )


def _left(state: policy.Snapshot, total: int) -> int:
    """What the month still allows, less the reserve for what cannot be seen yet."""
    if state.spend is None or state.mandate is None:
        raise Failed("this month's spend cannot be read")
    held = policy.reserve(total, policy.load_config())
    return max(state.mandate.monthly_cap - state.spend.month - held, 0)


async def apply(
    app: Sessions,
    tenant_id: UUID,
    client: MetaClient,
    ours: list[_Campaign],
    left: int,
    total: int,
    currency: str,
    paused_by_switch: bool,
) -> None:
    """Set each campaign to its share of `left`. Caps come down first; none goes up unless all
    of those came down, so a failure never adds to what can be spent."""
    wanted: list[tuple[int, int, _Campaign]] = []  # change, new cap, campaign
    for c in ours:
        now_cap = (await client.get(Kind.CAMPAIGN, c.meta_id)).details.get("spend_cap_minor")
        life = await client.lifetime_spend(c.meta_id, currency)
        new = life + share(left, c.budget, total)
        if new != now_cap:
            wanted.append((new - (now_cap or 2**62), new, c))
    errors: list[str] = []
    for change, new, c in sorted(wanted, key=lambda w: w[0]):
        if change > 0 and (errors or paused_by_switch):
            continue
        try:
            await client.set_spend_cap(c.meta_id, new)
            read = await client.get(Kind.CAMPAIGN, c.meta_id)
            if read.details.get("spend_cap_minor") != new:
                raise MetaError("Meta shows a different spend cap")
        except AccountRestricted:
            raise
        except (MetaError, httpx.HTTPError) as error:
            errors.append(f"campaign {c.meta_id}: {error}")
            continue
        async with tenant_session(app, tenant_id) as session:
            # Read-back and the reconciler compare with what is stored.
            await session.execute(
                text(
                    "UPDATE desired_objects SET spec = jsonb_set(spec, '{spend_cap_minor}', "
                    "to_jsonb(CAST(:cap AS bigint))) WHERE id = :id"
                ),
                {"cap": new, "id": c.id},
            )
    if errors:
        raise Failed("; ".join(errors))


async def run(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        ours = await _campaigns(ctx)
        account = await optimiser.account_row(ctx)
        conn = await ingest.connection(ctx)
        version = await session.scalar(text("SELECT max(version) FROM mandates"))
        done: Any = await session.scalar(
            text(
                "SELECT after->>'key' FROM audit_log WHERE action = 'spend_cap.set' "
                "ORDER BY created_at DESC LIMIT 1"
            )
        )
    if not ours or account is None or conn is None:
        return
    month = now.astimezone(ZoneInfo(account.timezone)).strftime("%Y-%m")
    key = f"{month} v{version} " + " ".join(f"{c.meta_id}:{c.budget}" for c in ours)
    if key == done:
        return
    # The same one-writer-per-account lock as the launcher.
    async with app() as lock, lock.begin():
        if not await lock.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:a, 2))"),
            {"a": account.external_id},
        ):
            return
        try:
            client = launch.client_for(conn)
            await sync.sync(app, tenant_id, now)
            state = await _state(app, tenant_id, now)
            if not _may_write(state):
                return
            await apply(
                app,
                tenant_id,
                client,
                ours,
                _left(state, sum(c.budget for c in ours)),
                sum(c.budget for c in ours),
                account.currency,
                any(k.matches("meta_ads", account.external_id) for k in state.kill_switches or ()),
            )
        except AccountRestricted:
            await launch.freeze(app, tenant_id, account.external_id)
            return
        except (Failed, MetaError, httpx.HTTPError, ingest.NotAllowed) as error:
            await _failed(app, tenant_id, key, str(error))
            return
    async with tenant_session(app, tenant_id) as session:
        await audit.record(
            session,
            tenant_id,
            "launcher",
            "spend_cap.set",
            account.external_id,
            after={"key": key},
        )


async def _failed(app: Sessions, tenant_id: UUID, key: str, why: str) -> None:
    log.error("spend caps of tenant %s not updated: %s", tenant_id, why)
    async with tenant_session(app, tenant_id) as session:
        told = await session.scalar(
            text(
                "SELECT 1 FROM audit_log WHERE action = 'spend_cap.failed' "
                "AND after->>'key' = :k AND created_at > now() - interval '1 day' LIMIT 1"
            ),
            {"k": key},
        )
        await audit.record(
            session,
            tenant_id,
            "launcher",
            "spend_cap.failed",
            key.split()[0],
            after={"key": key, "reasons": why},
        )
    if not told:
        await alerts.operator(
            "Spend cap NOT updated",
            f"Tenant {tenant_id}: {why}. The old cap stays. Check it in Ads Manager.",
        )


async def make_room(
    app: Sessions, tenant_id: UUID, client: MetaClient, budget: int, now: datetime
) -> int:
    """Lower the other campaigns' caps so that a new one with this budget fits. Returns the
    new campaign's cap."""
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        ours = await _campaigns(ctx)
        account = await optimiser.account_row(ctx)
    state = await _state(app, tenant_id, now)
    total = budget + sum(c.budget for c in ours)
    left = _left(state, total)
    if ours:
        await apply(app, tenant_id, client, ours, left, total, account.currency, False)
    return share(left, budget, total)
