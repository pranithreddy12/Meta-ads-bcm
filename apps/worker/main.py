"""celery -A apps.worker.main worker -B"""

import asyncio
import os

from celery import Celery

from core import redact
from core.db import make_sessions
from core.events import dispatch_pending
from core.registry import discover

redact.install()
celery = Celery("platform", broker=os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
celery.conf.beat_schedule = {"outbox": {"task": "outbox.dispatch", "schedule": 5.0}}


async def _dispatch() -> int:
    # New engines per run: asyncpg connections cannot cross event loops.
    relay = make_sessions(os.environ["DATABASE_URL_RELAY"])
    app = make_sessions(os.environ["DATABASE_URL"])
    try:
        return await dispatch_pending(relay, app, discover())
    finally:
        await relay.kw["bind"].dispose()
        await app.kw["bind"].dispose()


@celery.task(name="outbox.dispatch")  # type: ignore[untyped-decorator]
def dispatch() -> int:
    return asyncio.run(_dispatch())
