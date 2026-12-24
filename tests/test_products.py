"""Phase 0 gate: a second product installs and works with no change to core/."""

from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.events import MAX_ATTEMPTS, dispatch_pending, emit
from core.registry import discover, install, load_manifest

from .conftest import FIXTURE_PRODUCTS


async def publish(app: Sessions, tenant: UUID, key: str, **payload: object) -> None:
    async with tenant_session(app, tenant) as session:
        await emit(TenantContext(tenant, session), "lead.created", {"lead": key, **payload}, key)


async def rows(sessions: dict[str, Sessions], sql: str) -> list[tuple[object, ...]]:
    async with sessions["admin"]() as session:
        return [tuple(r) for r in await session.execute(text(sql))]


def test_core_never_mentions_the_dummy_product() -> None:
    assert not [p for p in Path("core").rglob("*.py") if "dummy" in p.read_text("utf-8")]


def test_meta_ads_manifest_is_valid() -> None:
    assert load_manifest(Path("products/meta_ads")).key == "meta_ads"


async def test_dummy_installs_and_consumes_each_event_once(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    products = discover(FIXTURE_PRODUCTS)
    await install(sessions["app"], a, products["dummy"])
    await install(sessions["app"], a, products["dummy"])  # idempotent
    await publish(sessions["app"], a, "L1")
    await publish(sessions["app"], a, "L1")  # duplicate is dropped
    await publish(sessions["app"], b, "L2")  # b has not installed the product

    await dispatch_pending(sessions["relay"], sessions["app"], products)
    # Redelivery, as after a crash before the event was marked published.
    async with sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE outbox SET published_at = NULL"))
    await dispatch_pending(sessions["relay"], sessions["app"], products)

    assert await rows(sessions, "SELECT tenant_id, note FROM dummy_notes") == [(a, "L1")]


async def test_failing_consumer_rolls_back_then_goes_to_dead_letters(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    products = discover(FIXTURE_PRODUCTS)
    await install(sessions["app"], a, products["dummy"])
    await publish(sessions["app"], a, "bad", explode=True)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        done = await dispatch_pending(sessions["relay"], sessions["app"], products)
        assert done == (attempt == MAX_ATTEMPTS)

    assert await rows(sessions, "SELECT * FROM dummy_notes") == []
    assert await rows(sessions, "SELECT type FROM outbox") == [("lead.created",)]
    assert await rows(sessions, "SELECT consumer, error FROM dead_letters") == [
        ("dummy", "RuntimeError")
    ]
