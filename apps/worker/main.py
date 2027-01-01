"""Two processes: `celery -A apps.worker.main worker` and `... beat` (-B fails on Windows)."""

import asyncio
import os
from collections.abc import Awaitable, Callable

from celery import Celery

from core import ai, billing, email, redact
from core.db import Sessions, make_sessions
from core.events import dispatch_pending
from core.registry import discover
from core.scheduler import run_job
from products.meta_ads import ingest, launch, posts, sync
from simulator.account import SimulatedAccount
from simulator.leads import SimulatedLeads
from simulator.meta import SimulatedMeta
from simulator.page import SimulatedPage

redact.install()
email.require_real_mail()
if os.environ.get("AI_MODE") == "live":
    ai.backend = ai.claude
    ai.searcher = ai.claude_search
if os.environ.get("META_LIVE_READ") != "1":
    ingest.simulated_source = SimulatedLeads()
    world = SimulatedAccount()
    sync.simulated_account = world
    launch.simulated_writer = SimulatedMeta(world)
    posts.publisher = SimulatedPage()

celery = Celery("platform", broker=os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
celery.conf.beat_schedule = {
    "outbox": {"task": "outbox.dispatch", "schedule": 5.0},
    "webhooks": {"task": "webhooks.meta", "schedule": 5.0},
    "invoices": {"task": "billing.invoice", "schedule": 3600.0},
    **{
        f"{key}.{job.name}": {"task": "product.job", "schedule": job.every, "args": (key, job.name)}
        for key, product in discover().items()
        for job in product.jobs()
    },
}


def _run(work: Callable[[Sessions, Sessions], Awaitable[int]]) -> int:
    async def go() -> int:
        # New engines per run: asyncpg connections cannot cross event loops.
        relay = make_sessions(os.environ["DATABASE_URL_RELAY"])
        app = make_sessions(os.environ["DATABASE_URL"])
        try:
            return await work(relay, app)
        finally:
            await relay.kw["bind"].dispose()
            await app.kw["bind"].dispose()

    return asyncio.run(go())


@celery.task(name="outbox.dispatch")  # type: ignore[untyped-decorator]
def dispatch() -> int:
    return _run(lambda relay, app: dispatch_pending(relay, app, discover()))


@celery.task(name="webhooks.meta")  # type: ignore[untyped-decorator]
def webhooks() -> int:
    return _run(lambda relay, app: ingest.process_webhooks(app))


@celery.task(name="product.job")  # type: ignore[untyped-decorator]
def product_job(key: str, name: str) -> int:
    return _run(lambda relay, app: run_job(relay, app, discover(), key, name))


@celery.task(name="billing.invoice")  # type: ignore[untyped-decorator]
def invoice() -> None:
    async def go() -> None:
        console = make_sessions(os.environ["DATABASE_URL_CONSOLE"])
        try:
            await billing.invoice_due(console)
        finally:
            await console.kw["bind"].dispose()

    asyncio.run(go())

