"""DESIGN section 1: what must be true before an account runs on autopilot."""

import pytest

from apps.set_mode import set_mode
from core.contract import TenantContext
from core.db import tenant_session
from products.meta_ads import optimiser

from .test_launch import World, world  # noqa: F401  (fixture)


async def move(w: World, mode: str, reviewed: bool = True) -> None:
    await set_mode(w.sessions["admin"], w.sessions["app"], w.tenant, mode, reviewed=reviewed)


async def test_autopilot_needs_the_decision_log_reviewed(world: World) -> None:  # noqa: F811
    await move(world, "supervised")
    with pytest.raises(ValueError, match="decision log"):
        await move(world, "autopilot", reviewed=False)


async def test_autopilot_needs_ten_leads_followed_up(world: World) -> None:  # noqa: F811
    await move(world, "supervised")
    await world.sql(
        "UPDATE messages SET status = 'queued' WHERE id IN "
        "(SELECT id FROM messages ORDER BY id LIMIT 2)"
    )
    with pytest.raises(ValueError, match="10 leads"):
        await move(world, "autopilot")


async def test_autopilot_waits_for_rejected_ads(world: World) -> None:  # noqa: F811
    await move(world, "supervised")
    await world.sql(
        "INSERT INTO ad_objects (tenant_id, account_id, kind, meta_id, name, status, "
        "effective_status) VALUES (:t, 'act_1', 'ad', '9', 'x', 'ACTIVE', 'DISAPPROVED')"
    )
    with pytest.raises(ValueError, match="rejected"):
        await move(world, "autopilot")


async def test_the_other_modes_need_none_of_it(world: World) -> None:  # noqa: F811
    await world.sql("DELETE FROM messages WHERE id IN (SELECT id FROM messages LIMIT 3)")
    await move(world, "shadow", reviewed=False)


async def test_tired_ads_get_one_new_batch(world: World) -> None:  # noqa: F811
    for _ in range(2):
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            await optimiser.new_batch(TenantContext(world.tenant, session))
    assert await world.sql("SELECT status, ads FROM ad_plans") == [("requested", 4)]
