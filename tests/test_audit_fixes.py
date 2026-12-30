"""One test per gap found in the audit of phases 7 to 9."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from apps import connect_meta
from apps.api import deps
from apps.api.main import app
from apps.watchdog import pause
from core import billing, vault
from core.db import Sessions
from core.registry import discover
from tests.test_api import auth, client, make_tenant  # noqa: F401 - fixture
from tests.test_launch import World, world  # noqa: F401 - fixture
from tests.test_onboarding import Fake, connect, fake, unique_page  # noqa: F401 - fixture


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


async def business(client: AsyncClient, user: str) -> str:
    base = f"/tenants/{await make_tenant(client, user, user)}"
    for path, body in (("products/meta_ads", None), ("legal-name", {"legal_name": "A Pty Ltd"})):
        method = "PUT" if body else "POST"
        reply = await client.request(method, f"{base}/{path}", json=body, headers=auth(user))
        assert reply.status_code == 204, reply.text
    return base


async def routes_of(sessions: dict[str, Sessions]) -> list[tuple[str, str]]:
    async with sessions["admin"]() as session:
        found = await session.execute(
            text("SELECT provider, external_id FROM webhook_routes ORDER BY 1, 2")
        )
        return [tuple(r) for r in found]


async def test_two_businesses_cannot_run_the_same_ad_account(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    first = await business(client, "amy")
    assert (await connect(client, first, "amy", unique_page(fake))).status_code == 200
    second = await business(client, "ben")
    refused = await connect(client, second, "ben", unique_page(fake))
    assert refused.status_code == 409 and "ad account" in refused.json()["detail"]


async def test_reconnecting_with_another_page_lets_go_of_the_old_one(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    base = await business(client, "amy")
    assert (await connect(client, base, "amy", unique_page(fake))).status_code == 200
    page = unique_page(fake)
    assert (await connect(client, base, "amy", page)).status_code == 200
    assert await routes_of(sessions) == [("meta", page), ("meta_ad_account", "act_1")]


async def test_an_abandoned_facebook_login_is_forgotten(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    base = await business(client, "amy")
    tenant = UUID(base.rsplit("/", 1)[1])
    url = (await client.get(f"{base}/connect/meta", headers=auth("amy"))).json()["url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    unique_page(fake)
    await client.post(
        f"{base}/connect/meta", json={"code": "c", "state": state}, headers=auth("amy")
    )
    job = next(j for j in discover()["meta_ads"].jobs() if j.name == "pending_logins")

    async def held() -> int:
        async with sessions["admin"]() as session:
            query = text("SELECT count(*) FROM connections WHERE provider = 'meta_pending'")
            return int(await session.scalar(query) or 0)

    await job.run(sessions["app"], tenant)
    assert await held() == 1  # still choosing
    async with sessions["admin"]() as session, session.begin():
        old = "UPDATE connections SET created_at = now() - interval '2 hours'"
        await session.execute(text(old))
    await job.run(sessions["app"], tenant)
    assert await held() == 0


async def test_the_client_chooses_the_lead_form_questions(
    world: World, client: AsyncClient
) -> None:
    await world.sql(
        "INSERT INTO memberships (tenant_id, clerk_user_id, role) VALUES (:t, 'alice', 'owner')"
    )
    path = f"/tenants/{world.tenant}/meta-ads/lead-questions"
    first = (await client.get(path, headers=auth("alice"))).json()
    keys = [q["key"] for q in first["available"]]
    assert first["chosen"] == keys[:3] and len(keys) >= 3
    want = [keys[2], keys[0]]
    reply = await client.put(path, json={"keys": want}, headers=auth("alice"))
    assert reply.status_code == 204, reply.text
    for bad in ([], [*keys, "x"], ["nope"], [keys[0], keys[0]]):
        reply = await client.put(path, json={"keys": bad}, headers=auth("alice"))
        assert reply.status_code == 422, bad
    await world.sign()
    await world.launched()
    [(form,)] = await world.sql("SELECT spec FROM desired_objects WHERE kind = 'lead_form'")
    assert [q["key"] for q in form["questions"]] == want


async def test_the_operator_sees_margin_and_decisions_to_review(
    client: AsyncClient, console_api: None, sessions: dict[str, Sessions]
) -> None:
    tenant = await make_tenant(client, "alice", "Mine")
    async with sessions["admin"]() as session, session.begin():
        for statement in (
            "INSERT INTO invoices (tenant_id, item, amount_minor, currency, due, status) "
            "VALUES (:t, 'setup', 100000, 'USD', now(), 'paid')",
            "INSERT INTO llm_usage (tenant_id, purpose, model, reserved, actual) "
            "VALUES (:t, 'x', 'm', 3000000, 2500000)",
            "INSERT INTO decisions (tenant_id, rule, target, day, inputs, reason, mode) "
            "VALUES (:t, 'dead_ad', '201', now(), '{}', 'No leads', 'shadow')",
        ):
            await session.execute(text(statement), {"t": tenant})
    [row] = (await client.get("/operator/clients", headers=auth("op"))).json()
    assert (row["searches"], row["search_cap"], row["ai_cap_micro_usd"]) == (0, 30, 10_000_000)
    assert row["margin_usd_minor"] == 100000 - 250
    reply = await client.get(f"/operator/tenants/{tenant}/decisions", headers=auth("op"))
    assert [(d["rule"], d["reason"]) for d in reply.json()] == [("dead_ad", "No leads")]


async def test_a_product_the_operator_switched_off_stays_off(
    client: AsyncClient, console_api: None, sessions: dict[str, Sessions]
) -> None:
    tenant = await make_tenant(client, "alice", "Mine")
    install_path = f"/tenants/{tenant}/products/meta_ads"
    await client.post(install_path, headers=auth("alice"))
    path = f"/operator/tenants/{tenant}/products/meta_ads"

    async def status() -> str:
        [row] = (await client.get("/operator/clients", headers=auth("op"))).json()
        return str(row["products"]["meta_ads"])

    assert (await client.put(path, json={"on": False}, headers=auth("op"))).status_code == 204
    await client.post(install_path, headers=auth("alice"))  # the client cannot undo it
    assert await status() == "off"
    assert (await client.put(path, json={"on": True}, headers=auth("op"))).status_code == 204
    assert await status() == "installed"


async def test_the_command_line_cannot_share_an_ad_account_either(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    async def run(user: str) -> None:
        tenant = UUID((await business(client, user)).rsplit("/", 1)[1])
        ids = {"page_id": unique_page(fake), "ad_account_id": "act_1", "dataset_id": "555"}
        await connect_meta.connect(sessions["admin"], tenant, ids, vault.Secret("t"))

    await run("amy")
    with pytest.raises(ValueError, match="ad account"):
        await run("ben")


async def test_a_question_that_scoring_needs_cannot_be_left_out(
    world: World, client: AsyncClient
) -> None:
    await world.sql(
        "INSERT INTO memberships (tenant_id, clerk_user_id, role) VALUES (:t, 'alice', 'owner')"
    )
    path = f"/tenants/{world.tenant}/meta-ads/lead-questions"
    offered = (await client.get(path, headers=auth("alice"))).json()["available"]
    needed = {q["key"] for q in offered if q.get("required")}
    assert needed == {"staff_count", "timeline"}
    for left_out in needed:
        keys = [q["key"] for q in offered if q["key"] != left_out]
        reply = await client.put(path, json={"keys": keys}, headers=auth("alice"))
        assert reply.status_code == 422, left_out
    reply = await client.put(path, json={"keys": sorted(needed)}, headers=auth("alice"))
    assert reply.status_code == 204, reply.text


async def test_the_command_line_lets_go_of_the_old_page_too(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    tenant = UUID((await business(client, "amy")).rsplit("/", 1)[1])
    for page in (unique_page(fake), unique_page(fake)):
        ids = {"page_id": page, "ad_account_id": "act_1", "dataset_id": "555"}
        await connect_meta.connect(sessions["admin"], tenant, ids, vault.Secret("t"))
    assert await routes_of(sessions) == [("meta", page), ("meta_ad_account", "act_1")]


async def test_deleting_stops_automation_before_it_pauses(
    world: World, client: AsyncClient, console_api: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    [(name,)] = await world.sql("SELECT name FROM tenants WHERE id = :t")
    await world.sign()
    await world.launched()
    stopped: list[int] = []

    async def pause_ads(sessions: Any, tenant_id: UUID) -> str:
        [(count,)] = await world.sql("SELECT count(*) FROM kill_switches WHERE active")
        stopped.append(count)
        return "not_confirmed"

    monkeypatch.setattr(pause, "pause_ads", pause_ads)
    path = f"/operator/tenants/{world.tenant}"
    assert await delete(client, path, "op", confirm_name=name) == 409
    assert await delete(client, path, "op", confirm_name=name) == 409
    assert stopped == [1, 1]  # stopped first, and a second try adds no second stop
