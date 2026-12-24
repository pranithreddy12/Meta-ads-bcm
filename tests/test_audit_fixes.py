"""One test per gap found in the audit of phases 7 to 9."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from datetime import date
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from apps.api import deps
from apps.api.main import app
from apps.watchdog import pause
from core import billing
from core.db import Sessions
from tests.test_api import auth, client, make_tenant  # noqa: F401 - fixture
from tests.test_launch import World, world  # noqa: F401 - fixture


async def invoices(sessions: dict[str, Sessions]) -> list[tuple[str, date]]:
    async with sessions["admin"]() as session:
        found = await session.execute(text("SELECT item, due FROM invoices ORDER BY due, item"))
        return [(r.item, r.due) for r in found if r.item != "setup"]


async def test_cancelled_months_are_never_billed(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    console, tenant = sessions["console"], tenants[0]
    await billing.set_plan(console, tenant, "growth", "op", date(2026, 1, 1))
    await billing.set_plan(console, tenant, None, "op", date(2026, 1, 15))
    await billing.set_plan(console, tenant, "growth", "client", date(2026, 7, 2))
    await billing.invoice_due(console, date(2026, 8, 3))
    assert await invoices(sessions) == [
        ("month 1", date(2026, 1, 1)),
        ("month 2", date(2026, 7, 2)),
        ("month 3", date(2026, 8, 2)),
    ]


async def test_resubscribing_inside_a_paid_month_is_not_billed_twice(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    console, tenant = sessions["console"], tenants[0]
    await billing.set_plan(console, tenant, "growth", "op", date(2026, 1, 1))
    await billing.set_plan(console, tenant, None, "op", date(2026, 1, 10))
    await billing.set_plan(console, tenant, "growth", "client", date(2026, 1, 20))
    await billing.invoice_due(console, date(2026, 2, 2))
    assert await invoices(sessions) == [
        ("month 1", date(2026, 1, 1)),
        ("month 2", date(2026, 2, 1)),
    ]


async def test_a_month_that_started_on_the_31st_is_billed_on_time(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    console, tenant = sessions["console"], tenants[0]
    await billing.set_plan(console, tenant, "growth", "op", date(2027, 1, 31))
    await billing.invoice_due(console, date(2027, 2, 28))
    assert [item for item, _ in await invoices(sessions)] == ["month 1", "month 2"]


@pytest.fixture
def console_api(sessions: dict[str, Sessions], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPERATOR_USER_IDS", "op")
    app.dependency_overrides[deps.get_console] = lambda: sessions["console"]


async def test_a_returning_client_finds_their_own_businesses(
    client: AsyncClient, console_api: None
) -> None:
    mine = await make_tenant(client, "alice", "Mine")
    await make_tenant(client, "bob", "Theirs")
    reply = await client.get("/tenants", headers=auth("alice"))
    assert reply.status_code == 200, reply.text
    assert [(t["id"], t["name"]) for t in reply.json()] == [(mine, "Mine")]
    assert (await client.get("/tenants", headers=auth("carol"))).json() == []
    assert (await client.get("/tenants")).status_code == 401


async def delete(client: AsyncClient, path: str, user: str, **body: object) -> int:
    reply = await client.request("DELETE", path, json=body, headers=auth(user))
    return reply.status_code


async def test_the_operator_can_delete_a_business(
    client: AsyncClient, console_api: None, sessions: dict[str, Sessions], files: Any
) -> None:
    tenant = await make_tenant(client, "alice", "Mine")
    files.files[f"{tenant}/logo/x"] = b"x"
    path = f"/operator/tenants/{tenant}"
    assert await delete(client, path, "alice", confirm_name="Mine") == 404
    assert await delete(client, path, "op", confirm_name="Other") == 409
    assert await delete(client, path, "op", confirm_name="Mine") == 204
    assert not files.files
    async with sessions["admin"]() as session:
        assert await session.scalar(text("SELECT count(*) FROM tenants")) == 0
        assert await session.scalar(text("SELECT count(*) FROM deletion_log")) >= 1


async def test_deleting_never_leaves_our_ads_running_unwatched(
    world: World, client: AsyncClient, console_api: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.sql(
        "INSERT INTO memberships (tenant_id, clerk_user_id, role) VALUES (:t, 'alice', 'owner')"
    )
    [(name,)] = await world.sql("SELECT name FROM tenants WHERE id = :t")
    await world.sign()
    await world.launched()
    await world.run(3)
    assert world.delivering()
    path = f"/tenants/{world.tenant}"
    monkeypatch.setattr(pause, "simulated", None)  # Meta cannot confirm anything
    assert await delete(client, path, "alice", confirm_name=name) == 409
    monkeypatch.setattr(pause, "simulated", world.account)
    assert await delete(client, path, "alice", confirm_name=name) == 204
