"""Phase 9: what Meta's App Review asks of the app itself."""

import base64
import hashlib
import hmac
import json
from datetime import date
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from apps.api import deps
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.vault import Secret
from products.meta_ads import dashboard
from products.meta_ads.meta.account import LiveAccount
from tests.test_ads import World, world  # noqa: F401 - fixture
from tests.test_api import app, auth, client  # noqa: F401 - fixture

SECRET = "app-secret"


def signed(payload: dict[str, Any], key: str = SECRET) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    mac = hmac.new(key.encode(), body.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=") + "." + body


@pytest.fixture
def review_env(monkeypatch: pytest.MonkeyPatch, sessions: dict[str, Sessions]) -> None:
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("PUBLIC_URL", "https://api.example.test")
    monkeypatch.setenv("OPERATOR_USER_IDS", "op")
    app.dependency_overrides[deps.get_console] = lambda: sessions["console"]


async def test_meta_can_ask_for_deletion_and_follow_it(
    client: AsyncClient, review_env: None  # noqa: F811
) -> None:
    form = {"signed_request": signed({"algorithm": "HMAC-SHA256", "user_id": "218471"})}
    reply = await client.post("/meta/data-deletion", data=form)
    assert reply.status_code == 200, reply.text
    code = reply.json()["confirmation_code"]
    assert code.isalnum()
    assert reply.json()["url"] == f"https://api.example.test/meta/data-deletion/{code}"
    status = await client.get(f"/meta/data-deletion/{code}")
    assert status.status_code == 200 and "received" in status.text

    listed = await client.get("/operator/data-deletions", headers=auth("op"))
    assert [(r["code"], r["meta_user_id"]) for r in listed.json()] == [(code, "218471")]
    done = await client.post(f"/operator/data-deletions/{code}/done", headers=auth("op"))
    assert done.status_code == 204
    assert "completed" in (await client.get(f"/meta/data-deletion/{code}")).text
    assert (await client.get("/meta/data-deletion/nope")).status_code == 404


@pytest.mark.parametrize(
    "value",
    [
        "",
        "junk",
        signed({"algorithm": "HMAC-SHA256", "user_id": "1"}, "wrong-secret"),
        signed({"algorithm": "none", "user_id": "1"}),
        signed({"algorithm": "HMAC-SHA256"}),
    ],
)
async def test_an_unsigned_deletion_request_is_refused(
    client: AsyncClient, review_env: None, value: str, sessions: dict[str, Sessions]  # noqa: F811
) -> None:
    reply = await client.post("/meta/data-deletion", data={"signed_request": value})
    assert reply.status_code == 401
    async with sessions["admin"]() as session:
        assert await session.scalar(text("SELECT count(*) FROM deletion_requests")) == 0


async def test_a_replayed_deletion_request_is_recorded_once(
    client: AsyncClient, review_env: None, sessions: dict[str, Sessions]  # noqa: F811
) -> None:
    form = {"signed_request": signed({"algorithm": "HMAC-SHA256", "user_id": "9"})}
    replies = [await client.post("/meta/data-deletion", data=form) for _ in range(3)]
    assert len({r.json()["confirmation_code"] for r in replies}) == 1
    async with sessions["admin"]() as session:
        assert await session.scalar(text("SELECT count(*) FROM deletion_requests")) == 1


async def test_a_replay_with_an_added_field_is_recorded_once(
    client: AsyncClient, review_env: None, sessions: dict[str, Sessions]  # noqa: F811
) -> None:
    value = signed({"algorithm": "HMAC-SHA256", "user_id": "9"})
    for extra in ({}, {"x": "1"}, {"x": "2"}):
        await client.post("/meta/data-deletion", data={"signed_request": value, **extra})
    async with sessions["admin"]() as session:
        assert await session.scalar(text("SELECT count(*) FROM deletion_requests")) == 1


async def test_live_reach_and_clicks_cover_the_whole_period() -> None:
    """Reach cannot be added up day by day, so it is asked for once for the period."""
    seen: list[dict[str, str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        row = {"ad_id": "7", "reach": "90", "clicks": "4"}
        return httpx.Response(200, json={"data": [row]})

    reader = LiveAccount(transport=httpx.MockTransport(answer))
    found = await reader.period(Secret("t"), "act_1", date(2026, 12, 18), date(2026, 12, 24))
    assert found == {"7": (90, 4)}
    assert seen[0]["fields"] == "ad_id,reach,clicks" and "time_increment" not in seen[0]


async def test_the_dashboard_shows_what_app_review_must_see(world: World) -> None:  # noqa: F811
    world.spend("202", 3000)
    world.meta.reached["202"] = (900, 40)
    await world.sync()
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        summary = await dashboard.summary(TenantContext(world.tenant, session), 7)
    good = next(a for a in summary["ads"] if a["id"] == "202")
    assert (good["impressions"], good["reach"], good["clicks"]) == (1000, 900, 40)
