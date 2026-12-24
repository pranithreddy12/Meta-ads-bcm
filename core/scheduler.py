"""Runs one product job for every tenant that has the product installed."""

import logging
from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import text

from core.contract import Product
from core.db import Sessions

log = logging.getLogger(__name__)


async def run_job(
    relay: Sessions, app: Sessions, products: Mapping[str, Product], key: str, name: str
) -> int:
    """Returns how many tenants completed. One tenant's failure does not stop the others."""
    # ponytail: one tenant after another. Fan out into a task each when a run nears its interval.
    [job] = [j for j in products[key].jobs() if j.name == name]
    async with relay() as session:
        tenants = (
            await session.execute(
                text(
                    "SELECT tenant_id FROM product_installs "
                    "WHERE product_key = :k AND status = 'installed'"
                ),
                {"k": key},
            )
        ).scalars().all()
    done = 0
    for tenant_id in tenants:
        try:
            await job.run(app, UUID(str(tenant_id)))
            done += 1
        except Exception:
            log.exception("job %s.%s failed for tenant %s", key, name, tenant_id)
    return done
