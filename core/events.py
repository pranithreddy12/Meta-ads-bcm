"""Transactional outbox. Delivery is at least once; DB effects of a consumer happen once."""

import json
import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text

from core.contract import Event, EventHandler, Product, TenantContext
from core.db import Sessions, tenant_session

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5


async def emit(
    ctx: TenantContext, type_: str, payload: Mapping[str, Any], dedupe_key: str
) -> None:
    """Write inside the caller's transaction, so the event exists only if the change does."""
    await ctx.session.execute(
        text(
            "INSERT INTO outbox (tenant_id, type, payload, dedupe_key) "
            "VALUES (:t, :type, CAST(:p AS jsonb), :k) ON CONFLICT (tenant_id, dedupe_key) "
            "DO NOTHING"
        ),
        {"t": ctx.tenant_id, "type": type_, "p": json.dumps(payload), "k": dedupe_key},
    )


# Upsert that changes nothing: it returns the row and locks it against a second worker.
CLAIM = text(
    "INSERT INTO event_deliveries (tenant_id, event_id, consumer) VALUES (:t, :e, :c) "
    "ON CONFLICT (event_id, consumer) DO UPDATE SET status = event_deliveries.status "
    "RETURNING status"
)
FINISH = text(
    "UPDATE event_deliveries SET status = :s, attempts = attempts + 1 "
    "WHERE event_id = :e AND consumer = :c"
)


async def _deliver(app: Sessions, event: Event, key: str, handler: EventHandler) -> bool:
    """True when this consumer needs no further attempts."""
    ids = {"t": event.tenant_id, "e": event.id, "c": key}
    try:
        async with tenant_session(app, event.tenant_id) as session:
            # A product switched off still takes in its events: consumers only record and
            # queue, and the jobs that act on them do not run. Nothing is lost meanwhile.
            installed = await session.scalar(
                text(
                    "SELECT 1 FROM product_installs "
                    "WHERE product_key = :k AND status IN ('installed', 'off')"
                ),
                {"k": key},
            )
            if not installed or await session.scalar(CLAIM, ids) != "pending":
                return True
            await handler(TenantContext(event.tenant_id, session), event)
            await session.execute(FINISH, {**ids, "s": "done"})
        return True
    except Exception as error:
        log.exception("consumer %s failed on event %s", key, event.id)
        return await _record_failure(app, event, key, type(error).__name__)


async def _record_failure(app: Sessions, event: Event, key: str, error: str) -> bool:
    ids = {"t": event.tenant_id, "e": event.id, "c": key}
    async with tenant_session(app, event.tenant_id) as session:
        if await session.scalar(CLAIM, ids) != "pending":
            return True
        attempts = await session.scalar(
            text(
                "UPDATE event_deliveries SET attempts = attempts + 1 "
                "WHERE event_id = :e AND consumer = :c RETURNING attempts"
            ),
            ids,
        )
        if attempts < MAX_ATTEMPTS:
            return False
        await session.execute(
            text("UPDATE event_deliveries SET status = 'dead' WHERE event_id = :e "
                 "AND consumer = :c"),
            ids,
        )
        # Only the exception class: messages can carry tokens or lead data.
        await session.execute(
            text(
                "INSERT INTO dead_letters (tenant_id, event_id, consumer, error) "
                "VALUES (:t, :e, :c, :err)"
            ),
            {**ids, "err": error},
        )
    return True


async def dispatch_pending(relay: Sessions, app: Sessions, products: Mapping[str, Product]) -> int:
    """Deliver pending events. Returns how many were completed."""
    # ponytail: retries run at the relay's cadence with no backoff, one event at a time.
    # Add next_attempt_at and a Celery task per delivery when volume needs it.
    async with relay() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT id, tenant_id, type, payload FROM outbox "
                    "WHERE published_at IS NULL ORDER BY created_at LIMIT 100"
                )
            )
        ).all()
    completed = 0
    for row in rows:
        event = Event(UUID(str(row.id)), UUID(str(row.tenant_id)), row.type, row.payload)
        results = [
            await _deliver(app, event, key, product.consumers()[event.type])
            for key, product in products.items()
            if event.type in product.consumers()
        ]
        if all(results):
            async with relay() as session, session.begin():
                await session.execute(
                    text("UPDATE outbox SET published_at = now() WHERE id = :id"),
                    {"id": event.id},
                )
            completed += 1
    return completed
