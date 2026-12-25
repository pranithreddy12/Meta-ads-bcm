"""Email to the client. These are service messages about their own account, so they carry no
unsubscribe link. What happened is read from the audit log, so the watchdog need not change."""

import json
import os
from typing import Any
from uuid import UUID

from sqlalchemy import text

from core import audit, email
from core.db import Sessions, tenant_session

mailer: email.Mailer | None = None  # tests replace it; otherwise chosen from the environment

STOPPED = (
    "Your ads were paused",
    "We paused your ads: a spending limit, unusual spend or a stop switch. Open Autopilot to "
    "see why. They do not start again by themselves.",
)
RUNNING = (
    "Your ads may still be running",
    "Your ads should have been paused and we could not confirm it. Please pause them in Meta "
    "Ads Manager now.",
)
RESTRICTED = (
    "Meta restricted your ad account",
    "Meta has restricted your ad account. We have stopped making changes. Open Meta Business "
    "Support Home to see why; do not create another ad account.",
)
NOTICES = (
    "'watchdog.paused', 'watchdog.alert', 'pause.confirmed', 'pause.failed', 'account.restricted'"
)


def notice(action: str, after: dict[str, Any]) -> tuple[str, str]:
    if action == "account.restricted":
        return RESTRICTED
    if action in ("watchdog.alert", "pause.failed") or after.get("failed"):
        return RUNNING
    return STOPPED


async def send(app: Sessions, tenant_id: UUID, subject: str, body: str) -> bool:
    """To the contact address the client confirmed. False if there is none."""
    async with tenant_session(app, tenant_id) as session:
        to = await session.scalar(
            text(
                "SELECT value #>> '{}' FROM brain_facts "
                "WHERE key = 'contact_email' AND confirmed_at IS NOT NULL"
            )
        )
    if not to:
        return False
    reply_to = os.environ.get("OPERATOR_EMAIL") or os.environ.get("EMAIL_FROM") or to
    await (mailer or email.mailer_from_env()).send(
        email.Email(to, "Autopilot", reply_to, subject, body, "")
    )
    return True


async def tell(app: Sessions, tenant_id: UUID) -> None:
    """Each notice of the last day, once. A failed send is tried again on the next run."""
    async with tenant_session(app, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    "SELECT a.id::text AS id, a.action, a.after FROM audit_log a "
                    f"WHERE a.action IN ({NOTICES}) AND a.created_at > now() - interval '1 day' "
                    "AND NOT EXISTS (SELECT FROM audit_log t WHERE t.action = 'client.told' "
                    "AND t.target = a.id::text) ORDER BY a.created_at"
                )
            )
        ).all()
    for row in rows:
        after = json.loads(row.after) if isinstance(row.after, str) else row.after or {}
        subject, body = notice(row.action, after)
        if not await send(app, tenant_id, subject, body):
            return  # no address yet
        async with tenant_session(app, tenant_id) as session:
            await audit.record(session, tenant_id, "launcher", "client.told", row.id)
