import time
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from apps.api.auth import key_source
from apps.api.main import app, get_sessions
from core.db import Sessions

ISSUER = "https://test.clerk.accounts.dev"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

MANDATE = {
    "accept": True,
    "signer_name": "Ada Owner",
    "terms": {
        "daily_cap": 10_000,
        "weekly_cap": 70_000,
        "monthly_cap": 300_000,
        "max_step_pct": 20,
        "cooldown_hours": 72,
        "offers": ["product demo"],
        "locations": ["AU"],
        "mode": "supervised",
        "watchdog_may_pause": True,
        "starts_at": "2026-01-01T00:00:00Z",
        "ends_at": "2027-12-31T00:00:00Z",
    },
}


def token(user: str, **overrides: Any) -> str:
    now = int(time.time())
    claims = {"sub": user, "iss": ISSUER, "nbf": now - 5, "exp": now + 60, **overrides}
    return jwt.encode(claims, KEY, algorithm="RS256")


def auth(user: str, **overrides: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(user, **overrides)}"}


@pytest.fixture
async def client(
    sessions: dict[str, Sessions], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    monkeypatch.setenv("CLERK_ISSUER", ISSUER)
    monkeypatch.setenv("CLERK_AUTHORIZED_PARTIES", "http://localhost:3000")
    app.dependency_overrides = {
        get_sessions: lambda: sessions["app"],
        key_source: lambda: lambda token, issuer: KEY.public_key(),
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides = {}


async def make_tenant(client: AsyncClient, user: str, name: str) -> str:
    body = {"name": name, "timezone": "Australia/Sydney", "currency": "AUD"}
    response = await client.post("/tenants", json=body, headers=auth(user))
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer nonsense"},
        auth("u", exp=int(time.time()) - 1),
        auth("u", iss="https://evil.example"),
        auth("u", azp="https://evil.example"),
        auth("u", sts="pending"),
    ],
    ids=["none", "garbage", "expired", "issuer", "azp", "pending"],
)
async def test_bad_tokens_are_401(client: AsyncClient, headers: dict[str, str]) -> None:
    assert (await client.get(f"/tenants/{uuid4()}", headers=headers)).status_code == 401


async def test_every_tenant_endpoint_is_404_for_outsiders(client: AsyncClient) -> None:
    """Generated from the route table, so a new endpoint is covered without editing this."""
    a = await make_tenant(client, "alice", "A")
    await make_tenant(client, "bob", "B")
    routes = [r for r in app.routes if isinstance(r, APIRoute) and "{tenant_id}" in r.path]
    assert len(routes) >= 12
    ids = {"{tenant_id}": a, "{claim_id}": str(uuid4()), "{switch_id}": str(uuid4())}
    ids |= {"{key}": "offer", "{step}": "approve", "{lead_id}": str(uuid4())}
    ids |= {"{product_key}": "followup", "{creative_id}": str(uuid4())}
    ids |= {"{launch_id}": str(uuid4()), "{change_id}": str(uuid4())}
    ids |= {
        "{finding_id}": str(uuid4()),
        "{strategy_id}": str(uuid4()),
        "{recommendation_id}": str(uuid4()),
        "{post_id}": str(uuid4()),
        "{media_id}": str(uuid4()),
        "{reel_id}": str(uuid4()),
    }
    for route in routes:
        path = route.path
        for name, value in ids.items():
            path = path.replace(name, value)
        assert "{" not in path, f"teach this test about {route.path}"
        for method in route.methods:
            response = await client.request(method, path, headers=auth("bob"))
            assert response.status_code == 404, (method, route.path, response.text)


async def test_foreign_record_ids_are_404(client: AsyncClient) -> None:
    a = await make_tenant(client, "alice", "A")
    b = await make_tenant(client, "bob", "B")
    claim = (
        await client.post(
            f"/tenants/{a}/claims", json={"text": "t", "proof": "p"}, headers=auth("alice")
        )
    ).json()["id"]
    switch = (
        await client.post(f"/tenants/{a}/kill-switches", json={}, headers=auth("alice"))
    ).json()["id"]
    for path in (
        f"claims/{claim}/approve",
        f"claims/{claim}/revoke",
        f"kill-switches/{switch}/release",
    ):
        response = await client.post(f"/tenants/{b}/{path}", headers=auth("bob"))
        assert response.status_code == 404, path
    assert (await client.get(f"/tenants/{b}/claims", headers=auth("bob"))).json() == []


async def test_mandates_version_and_audit(
    client: AsyncClient, sessions: dict[str, Sessions]
) -> None:
    a = await make_tenant(client, "alice", "A")
    for version in (1, 2):
        response = await client.post(f"/tenants/{a}/mandates", json=MANDATE, headers=auth("alice"))
        assert response.json() == {"version": version}, response.text
    latest = await client.get(f"/tenants/{a}/mandates/latest", headers=auth("alice"))
    assert latest.json()["version"] == 2
    bad = {**MANDATE, "terms": {**MANDATE["terms"], "daily_cap": 80_000}}  # type: ignore[dict-item]
    response = await client.post(f"/tenants/{a}/mandates", json=bad, headers=auth("alice"))
    assert response.status_code == 422
    log = (await client.get(f"/tenants/{a}/audit", headers=auth("alice"))).json()
    assert [e["mandate_version"] for e in log if e["action"] == "mandate.signed"] == [2, 1]

    for sql in (
        "UPDATE mandates SET daily_cap = 1",
        "DELETE FROM audit_log",
        "UPDATE audit_log SET actor = 'x'",
        "UPDATE claims SET text = 'x'",
    ):
        with pytest.raises(Exception, match="permission denied"):
            async with sessions["app"]() as session:
                await session.execute(text(sql))


async def test_members_can_stop_but_not_sign_release_or_delete(
    client: AsyncClient, sessions: dict[str, Sessions]
) -> None:
    a = await make_tenant(client, "alice", "A")
    async with sessions["admin"]() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO memberships (tenant_id, clerk_user_id, role) "
                "VALUES (:t, 'mel', 'member')"
            ),
            {"t": a},
        )
    stop = await client.post(f"/tenants/{a}/kill-switches", json={}, headers=auth("mel"))
    assert stop.status_code == 201
    for method, path, body in (
        ("POST", f"kill-switches/{stop.json()['id']}/release", None),
        ("POST", "mandates", MANDATE),
        ("PUT", "brain/facts/offer", {"value": "x"}),
        ("DELETE", "", {"confirm_name": "A"}),
    ):
        url = f"/tenants/{a}/{path}".rstrip("/")
        response = await client.request(method, url, json=body, headers=auth("mel"))
        assert response.status_code == 403, path


async def test_client_cannot_release_an_operator_switch(
    client: AsyncClient, sessions: dict[str, Sessions]
) -> None:
    a = await make_tenant(client, "alice", "A")
    async with sessions["admin"]() as session, session.begin():
        ids = [
            await session.scalar(
                text(
                    "INSERT INTO kill_switches (tenant_id, scope, reason, set_by, by_operator) "
                    "VALUES (:t, :s, 'x', 'operator', true) RETURNING id"
                ),
                {"t": tenant, "s": scope},
            )
            for tenant, scope in ((a, "tenant"), (None, "global"))
        ]
    for switch in ids:
        response = await client.post(
            f"/tenants/{a}/kill-switches/{switch}/release", headers=auth("alice")
        )
        assert response.status_code == 404
    seen = (await client.get(f"/tenants/{a}/kill-switches", headers=auth("alice"))).json()
    assert len(seen) == 2
    async with sessions["admin"]() as session, session.begin():
        await session.execute(text("DELETE FROM kill_switches WHERE tenant_id IS NULL"))


async def test_account_deletion_removes_every_row_of_that_tenant_only(
    client: AsyncClient, sessions: dict[str, Sessions]
) -> None:
    a = await make_tenant(client, "alice", "A")
    b = await make_tenant(client, "bob", "B")
    for tenant, user in ((a, "alice"), (b, "bob")):
        h = auth(user)
        await client.post(f"/tenants/{tenant}/mandates", json=MANDATE, headers=h)
        await client.put(f"/tenants/{tenant}/brain/facts/offer", json={"value": 1}, headers=h)
        await client.post(f"/tenants/{tenant}/claims", json={"text": "t", "proof": "p"}, headers=h)
        await client.post(f"/tenants/{tenant}/kill-switches", json={}, headers=h)

    wrong = await client.request(
        "DELETE", f"/tenants/{a}", json={"confirm_name": "nope"}, headers=auth("alice")
    )
    assert wrong.status_code == 409
    gone = await client.request(
        "DELETE", f"/tenants/{a}", json={"confirm_name": "A"}, headers=auth("alice")
    )
    assert gone.status_code == 204, gone.text

    async with sessions["admin"]() as session:
        tables = (
            (
                await session.execute(
                    text(
                        "SELECT table_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND column_name = 'tenant_id'"
                    )
                )
            )
            .scalars()
            .all()
        )
        for table in tables:
            count = text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t")
            assert await session.scalar(count, {"t": a}) == 0, table
        for table in ("mandates", "claims", "brain_facts", "audit_log", "kill_switches"):
            count = text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t")
            assert await session.scalar(count, {"t": b}) > 0, table


async def test_notes_are_short_text(client: AsyncClient) -> None:
    url = f"/tenants/{await make_tenant(client, 'owner', 'Cafe')}/brain/facts/notes"

    async def put(value: Any) -> int:
        return (await client.put(url, json={"value": value}, headers=auth("owner"))).status_code

    assert await put("We sell lunch.") == 204 and await put("") == 204
    assert await put("x" * 8001) == 422 and await put(["a list"]) == 422
