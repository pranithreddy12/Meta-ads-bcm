"""A client's clip out to Reel Studio and back. A stand-in answers for Reel Studio here."""

import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from core.db import Sessions, tenant_session
from products.meta_ads import reels
from tests.test_api import auth, client, make_tenant  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 20
BRAND = {
    "name": "Corner Cafe",
    "background": "#ffffff",
    "text": "#000000",
    "primary": "#112233",
    "accent": "#C8F751",
}


class Studio:
    """Answers the three calls the platform makes."""

    def __init__(self, said: str) -> None:
        self.said, self.sent, self.status = said, [], "working"  # type: str, list[bytes], str

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer rs_test"
        if request.method == "POST":
            self.sent.append(request.read())
            return httpx.Response(201, json={"id": "job1"})
        if request.url.path.endswith("/download"):
            return httpx.Response(200, content=MP4)
        result = {"transcript": self.said, "on_screen_text": ["Corner Cafe", "$18"]}
        return httpx.Response(
            200, json={"status": self.status, "result": result, "reasons": ["no speech"]}
        )


@pytest.mark.parametrize(
    "said,ends", [("lunch is $18", "ready"), ("guaranteed best lunch", "blocked")]
)
async def test_a_clip_comes_back_as_a_reel_to_approve(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions],
    monkeypatch: pytest.MonkeyPatch,
    said: str,
    ends: str,
) -> None:
    monkeypatch.setenv("REEL_URL", "http://studio")
    monkeypatch.setenv("REEL_KEY", "rs_test")
    studio = Studio(said)
    monkeypatch.setattr(reels, "transport", httpx.MockTransport(studio))
    tenant = await make_tenant(client, "owner", "Cafe")
    base, owner = f"/tenants/{tenant}", auth("owner")

    async def upload(data: bytes, name: str) -> str:
        url = f"{base}/media?rights=true&name={name}"
        return str((await client.put(url, content=data, headers=owner)).json()["id"])

    ask: dict[str, Any] = {"offering": "lunch menu", "price": "$18", "facts_are_correct": True}
    ask["clip_id"] = await upload(MP4, "talk.mp4")
    ask["photos"] = [{"id": await upload(PNG, "a.png"), "label": "our place"}]
    assert (await client.post(f"{base}/reels", json=ask, headers=owner)).status_code == 409
    brand = {"value": BRAND}
    assert (await client.put(f"{base}/brain/facts/brand_kit", json=brand, headers=owner)).is_success
    logo = await client.put(f"{base}/brand-assets/logo", content=PNG, headers=owner)
    assert logo.is_success
    made = await client.post(f"{base}/reels", json=ask, headers=owner)
    reel_id = made.json()["id"]

    async def step() -> None:
        await reels.run(sessions["app"], UUID(tenant))

    async def approve() -> int:
        return (await client.post(f"{base}/reels/{reel_id}/approve", headers=owner)).status_code

    await step()
    form = studio.sent[0]
    assert reel_id.encode() in form and b'"vertical": "general"' in form
    await step()  # still being edited
    assert await approve() == 409
    studio.status = "done"
    await step()
    assert len(studio.sent) == 1

    shown = (await client.get(f"{base}/reels", headers=owner)).json()["reels"][0]
    assert shown["status"] == ends, json.dumps(shown)
    video = await client.get(f"{base}/reels/{reel_id}/video", headers=owner)
    assert video.content == MP4
    assert await approve() == (204 if ends == "ready" else 409)
    async with tenant_session(sessions["app"], UUID(tenant)) as session:
        status = await session.scalar(text("SELECT status FROM reels"))
    assert status == ("approved" if ends == "ready" else "blocked")
    if ends != "ready":
        return

    async with tenant_session(sessions["app"], UUID(tenant)) as session:
        plan_id = await session.scalar(
            text(
                "INSERT INTO ad_plans (tenant_id, ads, status, content) "
                "VALUES (:t, 1, 'ready', CAST('{}' AS jsonb)) RETURNING id"
            ),
            {"t": tenant},
        )
    words = {"plan_id": str(plan_id), "headline": "Lunch", "description": "Come in"}

    async def use(primary_text: str) -> int:
        sent = {**words, "primary_text": primary_text}
        url = f"{base}/reels/{reel_id}/ad"
        return (await client.post(url, json=sent, headers=auth("owner"))).status_code

    assert await use("Guaranteed best lunch") == 409
    assert await use("We are hiring") == 409  # a special category
    assert await use("Fresh lunch every day") == 201
    assert await use("Fresh lunch every day") == 409  # already in the plan


def test_a_number_matches_however_it_was_written() -> None:
    assert reels.plain("$1.2 million, 1.2M and $1,200,000") == "$1200000, 1200000 and $1200000"
    assert reels.plain("a 5 minute walk") == "a 5 minute walk"


async def test_a_reel_reel_studio_keeps_refusing_fails_after_a_day(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REEL_URL", "http://studio")
    monkeypatch.setenv("REEL_KEY", "wrong")
    refuse = httpx.MockTransport(lambda r: httpx.Response(401, json={"detail": "bad key"}))
    monkeypatch.setattr(reels, "transport", refuse)
    told: list[Any] = []

    async def tell(*args: Any) -> None:
        told.append(args)

    monkeypatch.setattr(reels.alerts, "operator", tell)
    tenant = await make_tenant(client, "owner", "Cafe")
    base, owner = f"/tenants/{tenant}", auth("owner")
    url = f"{base}/media?rights=true&name=talk.mp4"
    clip = (await client.put(url, content=MP4, headers=owner)).json()["id"]
    await client.put(f"{base}/brain/facts/brand_kit", json={"value": BRAND}, headers=owner)
    await client.put(f"{base}/brand-assets/logo", content=PNG, headers=owner)
    ask = {"clip_id": clip, "offering": "lunch", "facts_are_correct": True}
    assert (await client.post(f"{base}/reels", json=ask, headers=owner)).status_code == 202

    async def status(age: str) -> str:
        async with sessions["admin"]() as session, session.begin():
            await session.execute(
                text("UPDATE reels SET created_at = now() - CAST(CAST(:a AS text) AS interval)"),
                {"a": age},
            )
        await reels.run(sessions["app"], UUID(tenant))
        async with tenant_session(sessions["app"], UUID(tenant)) as session:
            return str(await session.scalar(text("SELECT status FROM reels")))

    assert await status("1 hour") == "wanted" and not told
    assert await status("25 hours") == "failed" and len(told) == 1
