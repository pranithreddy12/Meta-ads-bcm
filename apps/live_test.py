"""The commands behind stages A and C of docs/LIVE_TEST.md. Needs DATABASE_URL and the vault
keys; with META_SIMULATOR=1 they run against the fake account.

python -m apps.live_test check TENANT_ID
    Stage A. Reads only: every preflight check, then this month's spend.
python -m apps.live_test paused TENANT_ID PLAN_ID DAILY_BUDGET_MINOR
    Stage C. Creates the plan's campaign PAUSED, compares every field, deletes it. There is no
    step here that switches anything on."""

import asyncio
import os
import sys
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text

from core import redact
from core.contract import TenantContext
from core.db import Sessions, make_sessions, tenant_session
from products.meta_ads import ingest, launch, optimiser, preflight, sync
from products.meta_ads.meta.client import Kind
from simulator.account import SimulatedAccount
from simulator.meta import SimulatedMeta

DONE = "live test: created paused, compared, deleted"


async def check(app: Sessions, tenant_id: UUID) -> None:
    await sync.sync(app, tenant_id)
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        results = await preflight.run(ctx)
        state = await optimiser.snapshot(ctx, datetime.now(UTC))
        account = await optimiser.account_row(ctx)
    for r in results:
        print(f"{'ok  ' if r.ok else 'FAIL'} {r.name} {r.fix}".rstrip())
    spend = state.spend.month if state.spend else "unreadable"
    print(f"account {account.external_id} {account.currency} {account.timezone}")
    print(f"spend this month, minor units: {spend}  (compare with Ads Manager)")


async def paused(app: Sessions, tenant_id: UUID, plan_id: UUID, budget: int) -> None:
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        conn = await ingest.connection(ctx)
        if conn is None:
            raise SystemExit("Meta is not connected")
        if failed := preflight.failures(await preflight.run(ctx)):  # as a launch would
            raise SystemExit(failed)
        launch_id = await launch.request(ctx, plan_id, budget, "live test")
        # Out of the worker's reach in the same transaction: its job would switch it on.
        row = (
            await session.execute(
                text(
                    "UPDATE launches SET not_before = 'infinity' WHERE id = :id RETURNING *"
                ),
                {"id": launch_id},
            )
        ).one()
    client = launch.client_for(conn)
    work = launch.Run(app, tenant_id, dict(row._mapping), client)
    await sync.sync(app, tenant_id)
    await work.load()
    outcome = "live test stopped, see its output"
    try:
        for obj in work.objects:
            await work.ensure(obj)
        for obj in work.objects:
            try:
                await work.verify([obj])
                print(f"{obj['kind']} {obj['meta_id']} matches every field sent")
            except launch.Mismatch as why:
                print(f"MISMATCH {why}")
        outcome = DONE
    finally:
        campaign = work.meta_id(1)
        if campaign:
            await client.delete(campaign)
            print(f"{Kind.CAMPAIGN} {campaign} deleted, with its ad set and ads")
            async with tenant_session(app, tenant_id) as session:
                # Gone at Meta, so nothing may look for it or try to cap it again.
                await session.execute(
                    text("UPDATE desired_objects SET meta_id = NULL WHERE meta_id = :m"),
                    {"m": campaign},
                )
        await launch._finish(app, tenant_id, launch_id, "blocked", outcome)


if __name__ == "__main__":
    command, tenant, *rest = sys.argv[1:]
    redact.install()
    if os.environ.get("META_SIMULATOR") == "1":
        world = SimulatedAccount()
        sync.simulated_account = world
        launch.simulated_writer = SimulatedMeta(world)
    sessions = make_sessions(os.environ["DATABASE_URL"])
    if command == "check":
        asyncio.run(check(sessions, UUID(tenant)))
    elif command == "paused" and len(rest) == 2:
        asyncio.run(paused(sessions, UUID(tenant), UUID(rest[0]), int(rest[1])))
    else:
        raise SystemExit(__doc__)
