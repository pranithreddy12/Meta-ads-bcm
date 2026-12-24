"""Operator step until the console exists (phase 8). Uses DATABASE_URL_MIGRATOR.

python -m apps.set_mode TENANT_ID shadow|supervised|autopilot
The mandate still wins when it is stricter."""

import asyncio
import os
import sys
from uuid import UUID

from sqlalchemy import text

from core import audit
from core.db import Sessions, make_sessions, tenant_session


async def set_mode(admin: Sessions, tenant_id: UUID, mode: str) -> None:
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
        # The operator has looked: a write queue stopped by errors starts again.
        await session.execute(text("UPDATE ad_accounts SET consecutive_errors = 0"))
        await audit.record(
            session, tenant_id, "operator", "meta.mode", "meta_ads", after={"mode": mode}
        )


if __name__ == "__main__":
    tenant, mode = sys.argv[1:]
    admin = make_sessions(os.environ["DATABASE_URL_MIGRATOR"])
    asyncio.run(set_mode(admin, UUID(tenant), mode))
