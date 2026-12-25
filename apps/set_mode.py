"""Operator step until the console exists (phase 8). Uses DATABASE_URL_MIGRATOR for the change
and DATABASE_URL for preflight, which must pass before a move to supervised or autopilot.
Moving to shadow, and "Pause everything", never need it.

python -m apps.set_mode TENANT_ID shadow|supervised|autopilot [reviewed]
Autopilot needs `reviewed`: you have read the decision log.
The mandate still wins when it is stricter."""

import asyncio
import os
import sys
from uuid import UUID

from sqlalchemy import text

from core import audit, redact
from core.contract import TenantContext
from core.db import Sessions, make_sessions, tenant_session
from products.meta_ads import launch, preflight
from simulator.account import SimulatedAccount
from simulator.meta import SimulatedMeta


async def set_mode(
    admin: Sessions, app: Sessions, tenant_id: UUID, mode: str, actor: str = "operator",
    reviewed: bool = False,
) -> None:
    """`admin` is a role that may change modes: the migrator, or the console."""
    if mode != "shadow":  # shadow only takes rights away, so nothing may hold it back
        async with tenant_session(app, tenant_id) as session:
            ctx = TenantContext(tenant_id, session)
            checks = await preflight.run(ctx)
            missing = await preflight.promotion(ctx) if mode == "autopilot" else []
        if failed := preflight.failures(checks):
            raise ValueError(f"mode not changed: {failed}")
        if mode == "autopilot" and not reviewed:
            missing.append("confirm that you have reviewed the decision log")
        if missing:
            raise ValueError(f"mode not changed: {'; '.join(missing)}")
    async with tenant_session(admin, tenant_id) as session:
        found = await session.scalar(
            text(
                "UPDATE product_installs SET mode = :m "
                "WHERE tenant_id = :t AND product_key = 'meta_ads' RETURNING 1"
            ),
            {"m": mode, "t": tenant_id},
        )
        if not found:
            raise ValueError("Meta Ads is not installed for that tenant")
        # After a passed preflight, a write queue stopped by errors starts again.
        # Named: the migrator's role may not be held back by row security.
        if mode != "shadow":
            await session.execute(
                text("UPDATE ad_accounts SET consecutive_errors = 0 WHERE tenant_id = :t"),
                {"t": tenant_id},
            )
        await audit.record(
            session, tenant_id, actor, "meta.mode", "meta_ads", after={"mode": mode}
        )


if __name__ == "__main__":
    tenant, mode, *rest = sys.argv[1:]
    redact.install()
    if os.environ.get("META_SIMULATOR") == "1":  # local runs: check the fake account
        launch.simulated_writer = SimulatedMeta(SimulatedAccount())
    admin = make_sessions(os.environ["DATABASE_URL_MIGRATOR"])
    app = make_sessions(os.environ["DATABASE_URL"])
    asyncio.run(set_mode(admin, app, UUID(tenant), mode, reviewed=rest == ["reviewed"]))
