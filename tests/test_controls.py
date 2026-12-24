"""The kill switch and mandate reach the policy engine through the database."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text

from core import killswitch, mandates, policy
from core.contract import ActionKind, Allowed, ProposedAction, TenantContext
from core.db import Sessions, tenant_session


async def test_decisions_are_loaded_checked_and_audited(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    now = datetime.now(UTC)
    config = policy.load_config()
    action = ProposedAction(
        "activate", ActionKind.SPEND, "c1", "act_1", daily_budget_minor=100, mandate_version=1
    )
    async with tenant_session(sessions["app"], a) as session:
        ctx = TenantContext(a, session)
        await killswitch.engage(ctx, "alice", "stop")
        verdict = await policy.decide(
            ctx, action, await policy.load_controls(ctx, "meta_ads", now), config
        )
        assert isinstance(verdict, policy.Denied)
        assert {"kill_switch", "unavailable:mandate", "unavailable:spend"} <= set(verdict.reasons)
        pause = ProposedAction("pause", ActionKind.REDUCE_RISK, "c1", "act_1")
        allowed = await policy.decide(
            ctx, pause, await policy.load_controls(ctx, "meta_ads", now), config
        )
        assert isinstance(allowed, Allowed)
        assert await mandates.latest(ctx) is None
        logged = await session.execute(
            text("SELECT action FROM audit_log WHERE actor = 'policy' ORDER BY action")
        )
        assert logged.scalars().all() == ["policy.allowed", "policy.denied"]
