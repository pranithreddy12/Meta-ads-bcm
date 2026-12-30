"""Compare what should be in Meta with what is. Reports hand changes; never writes to Meta."""

import json
from uuid import UUID

from sqlalchemy import text

from core import alerts, audit
from core.db import Sessions, tenant_session
from products.meta_ads import sync


async def reconcile(app: Sessions, tenant_id: UUID) -> None:
    drifted: list[str] = []
    async with tenant_session(app, tenant_id) as session:
        if not await session.scalar(text("SELECT 1 FROM launches WHERE status = 'live' LIMIT 1")):
            return
    await sync.sync(app, tenant_id)
    async with tenant_session(app, tenant_id) as session:
        rows = await session.execute(
            text(
                "SELECT d.id, d.kind, d.name, d.meta_id, d.spec, d.drift, o.name AS now_name, "
                "o.status, o.effective_status, o.daily_budget FROM desired_objects d "
                "JOIN launches l ON l.id = d.launch_id AND l.status = 'live' "
                "LEFT JOIN ad_objects o ON o.meta_id = d.meta_id "
                "WHERE d.kind IN ('campaign', 'ad_set', 'ad') "
                "AND d.meta_id IS NOT NULL"  # not made yet, so it cannot have gone
            )
        )
        for row in rows.all():
            found: list[str] = []
            if row.status is None or row.effective_status == "GONE":
                found.append("it no longer exists")
            else:
                expected = row.spec.get("status", "ACTIVE")
                if row.status != expected:
                    found.append(f"it is {row.status.lower()}, not {expected.lower()}")
                if row.now_name != row.name:
                    found.append("it was renamed")
                budget = row.spec.get("daily_budget_minor")
                if budget is not None and row.daily_budget != budget:
                    found.append(f"its daily budget is {row.daily_budget}, not {budget}")
            drift = found or None
            if drift == row.drift:
                continue
            await session.execute(
                text("UPDATE desired_objects SET drift = CAST(:d AS jsonb) WHERE id = :id"),
                {"d": json.dumps(drift) if drift else None, "id": row.id},
            )
            what = f"Your {row.kind.replace('_', ' ')} no longer matches what was launched: "
            again = "Your ads match what was launched again."
            reasons = what + "; ".join(found) if found else again
            await audit.record(
                session,
                tenant_id,
                "reconciler",
                "reconcile.drift" if found else "reconcile.ok",
                row.meta_id,
                after={"reasons": reasons},
            )
            if found:
                drifted.append(f"{row.meta_id}: {reasons}")
    if drifted:  # after the transaction: the record stands even if the mail server does not
        await alerts.operator(
            "Mismatch with what was launched", f"Tenant {tenant_id}. " + " ".join(drifted)
        )
