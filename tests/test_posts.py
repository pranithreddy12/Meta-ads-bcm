"""Posts from the plan or typed by the owner. Nothing here reaches Meta or a model."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from apps.connect_meta import connect
from core import ai, vault
from core.db import Sessions
from products.meta_ads import posts
from products.meta_ads.meta.page import LivePage
from simulator.page import SimulatedPage
from tests.test_api import auth, client, make_tenant  # noqa: F401 - fixture


def test_posts_are_spread_over_the_rest_of_the_month() -> None:
    got = posts.times(3, date(2026, 12, 1), "Australia/Sydney")
    assert [t.day for t in got] == [2, 12, 22] and {t.hour for t in got} == {10}
    assert [t.day for t in posts.times(2, date(2026, 12, 31), "UTC")] == [1, 2]


@pytest.fixture
async def shop(
    client: AsyncClient, sessions: dict[str, Sessions], monkeypatch: pytest.MonkeyPatch
) -> "Shop":
    monkeypatch.setenv("VAULT_KEYS", json.dumps({"v1": "A" * 43 + "="}))
    monkeypatch.setenv("VAULT_KEY_ID", "v1")
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.delenv("META_LIVE_WRITE", raising=False)
    tenant = await make_tenant(client, "owner", "Cafe")
    ids = {"page_id": "77", "ad_account_id": "act_1", "consent_key": "ok", "consent_text": "Yes"}
    await connect(sessions["admin"], UUID(tenant), ids, vault.Secret("system-token"))
    return Shop(client, sessions, tenant)


class Shop:
    def __init__(self, client: AsyncClient, sessions: dict[str, Sessions], tenant: str) -> None:
        self.client, self.sessions, self.tenant = client, sessions, tenant
        self.url = f"/tenants/{tenant}/posts"

    async def add(self, body: str, when: datetime | None = None) -> str:
        sent = {"body": body, "publish_at": (when or datetime.now(UTC)).isoformat()}
        reply = await self.client.post(self.url, json=sent, headers=auth("owner"))
        assert reply.status_code == 201, reply.text
        return str(reply.json()["id"])

    async def sql(self, statement: str, **values: Any) -> Any:
        async with self.sessions["admin"]() as session, session.begin():
            result = await session.execute(text(statement), values)
            return result.scalar() if result.returns_rows else None

    async def publish(self) -> None:
        await posts.publish(self.sessions["app"], UUID(self.tenant))

    async def status(self, post_id: str) -> str:
        return str(await self.sql("SELECT status FROM posts WHERE id = :id", id=post_id))


async def test_only_what_is_due_and_approved_goes_out_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = SimulatedPage()
    monkeypatch.setattr(posts, "publisher", page)
    await shop.add("due")
    await shop.add("later", datetime.now(UTC) + timedelta(days=1))
    draft = await shop.add("draft")
    await shop.sql("UPDATE posts SET status = 'draft' WHERE id = :id", id=draft)

    await shop.publish()
    await shop.publish()
    assert page.posts == [("77", "due")]

    reply = await shop.client.post(f"{shop.url}/{draft}/approve", json={}, headers=auth("owner"))
    assert reply.status_code == 204
    stop = await shop.client.post(
        f"/tenants/{shop.tenant}/kill-switches", json={}, headers=auth("owner")
    )
    assert stop.status_code == 201
    await shop.publish()
    assert len(page.posts) == 1  # stopped


async def test_late_cancelled_and_interrupted_posts_never_go_out(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = SimulatedPage()
    monkeypatch.setattr(posts, "publisher", page)
    late, gone, cut = [await shop.add(b) for b in ("late", "gone", "cut")]
    await shop.sql("UPDATE posts SET publish_at = now() - interval '2 days' WHERE id = :i", i=late)
    reply = await shop.client.post(f"{shop.url}/{gone}/cancel", headers=auth("owner"))
    assert reply.status_code == 204
    await shop.sql(
        "UPDATE posts SET status = 'publishing', claimed_at = now() - interval '1 hour' "
        "WHERE id = :i",
        i=cut,
    )
    await shop.publish()
    assert not page.posts
    got = [await shop.status(i) for i in (late, gone, cut)]
    assert got == ["failed", "cancelled", "unknown"]


def real(monkeypatch: pytest.MonkeyPatch, feed: Any) -> list[httpx.Request]:
    """Live flags on, and Meta answered by a fake."""
    seen: list[httpx.Request] = []

    def meta(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"access_token": "page-token"})
        return feed(request)  # type: ignore[no-any-return]

    transport = httpx.MockTransport(meta)
    monkeypatch.setattr(posts, "live_page", lambda token: LivePage(token, transport))
    monkeypatch.setenv("META_LIVE_READ", "1")
    monkeypatch.setenv("META_LIVE_WRITE", "1")
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    return seen


async def ready(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(posts.policy, "effective_mode", lambda controls: "supervised")
    await shop.sql("UPDATE connections SET created_at = now() - interval '4 days'")


def answers(status: int) -> Any:
    return lambda request: httpx.Response(status, json={"id": "77_1"})


def silent(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("no answer")


@pytest.mark.parametrize(
    ("feed", "status"),
    [(answers(200), "published"), (answers(400), "failed"), (answers(500), "unknown"),
     (silent, "unknown")],
    ids=["ok", "refused", "broken", "silent"],
)  # fmt: skip
async def test_a_live_post_is_sent_once_with_the_pages_own_token(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, feed: Any, status: str
) -> None:
    seen = real(monkeypatch, feed)
    await ready(shop, monkeypatch)
    post = await shop.add("hello")
    await shop.publish()
    await shop.publish()
    assert await shop.status(post) == status
    assert [r.method for r in seen] == ["GET", "POST"]
    assert seen[1].url.path.endswith("/77/feed") and b"message=hello" in seen[1].content
    assert seen[1].headers["authorization"] == "Bearer page-token"


@pytest.mark.parametrize("why", ["writes off", "not allowed", "no mandate", "warming up"])
async def test_nothing_reaches_meta_until_everything_allows_it(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    seen = real(monkeypatch, answers(200))
    if why != "no mandate":
        await ready(shop, monkeypatch)
    else:
        await shop.sql("UPDATE connections SET created_at = now() - interval '4 days'")
    if why == "writes off":
        monkeypatch.setenv("META_LIVE_WRITE", "0")
    if why == "not allowed":
        monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_2")
    if why == "warming up":
        await shop.sql("UPDATE connections SET created_at = now()")
    post = await shop.add("hello")
    await shop.publish()
    assert not seen and await shop.status(post) == "scheduled"
    shown = await shop.client.get(shop.url, headers=auth("owner"))
    assert shown.json()["blocked"]


async def test_an_interrupted_writing_run_can_be_asked_for_again(shop: Shop) -> None:
    await shop.sql(
        "INSERT INTO strategies (tenant_id, month, status, chosen, chosen_at, posts_status, "
        "posts_started_at) VALUES (:t, '2026-12-01', 'ready', 0, now(), 'working', now())",
        t=shop.tenant,
    )

    async def ask() -> int:
        return (await shop.client.post(f"{shop.url}/write", headers=auth("owner"))).status_code

    assert await ask() == 409
    await shop.sql("UPDATE strategies SET posts_started_at = now() - interval '2 hours'")
    shown = await shop.client.get(shop.url, headers=auth("owner"))
    assert shown.json()["writing"] == "failed"
    assert await ask() == 202


async def test_picking_again_while_posts_are_written_gets_the_new_ones(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    option = {"audience": "a", "offer": "demo", "messages": [{"angle": "x", "idea": "y"}]}
    await shop.sql(
        "INSERT INTO strategies (tenant_id, month, status, chosen, chosen_at, posts_status, "
        "content) VALUES (:t, '2026-12-01', 'ready', 0, now(), 'wanted', CAST(:c AS jsonb))",
        t=shop.tenant,
        c=json.dumps({"options": [option, option]}),
    )

    async def written(*args: Any) -> posts.Written:
        await shop.sql("UPDATE strategies SET chosen = 1, posts_status = 'wanted'")
        return posts.Written(posts=[posts.Post(body="for the old pick", claim_ids=[])])

    monkeypatch.setattr(ai, "backend", object())
    monkeypatch.setattr(posts.strategy, "ask_twice", written)
    await posts.write(shop.sessions["app"], UUID(shop.tenant))
    assert await shop.sql("SELECT posts_status FROM strategies") == "wanted"
    assert await shop.sql("SELECT count(*) FROM posts") == 0


async def test_a_live_video_post_uploads_the_file_then_publishes_it(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, files: Any
) -> None:
    def feed(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/uploads"):
            return httpx.Response(200, json={"id": "upload:abc"})
        if "upload:abc" in request.url.path:
            return httpx.Response(200, json={"h": "handle"})
        return httpx.Response(200, json={"id": "900"})

    seen = real(monkeypatch, feed)
    await ready(shop, monkeypatch)
    monkeypatch.setenv("META_APP_ID", "123")
    files.files["reel.mp4"] = b"video"
    reel = await shop.sql(
        "INSERT INTO reels (tenant_id, clip_id, form, photo_ids, status, video_key) "
        "VALUES (:t, gen_random_uuid(), '{}', '[]', 'ready', 'reel.mp4') RETURNING id",
        t=shop.tenant,
    )
    sent = {"body": "hello", "publish_at": datetime.now(UTC).isoformat(), "reel_id": str(reel)}
    early = await shop.client.post(shop.url, json=sent, headers=auth("owner"))
    assert early.status_code == 404  # not approved yet
    await shop.sql("UPDATE reels SET status = 'approved'")
    made = await shop.client.post(shop.url, json=sent, headers=auth("owner"))
    assert made.status_code == 201
    await shop.publish()

    assert await shop.status(made.json()["id"]) == "published"
    assert [r.url.path.split("/", 2)[2] for r in seen] == [
        "77",
        "123/uploads",
        "upload:abc",
        "77/videos",
    ]
    assert seen[2].content == b"video" and seen[2].headers["file_offset"] == "0"
    assert b"fbuploader_video_file_chunk=handle" in seen[3].content
    assert seen[3].headers["authorization"] == "Bearer page-token"


async def test_a_removed_reel_is_not_posted(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    page = SimulatedPage()
    monkeypatch.setattr(posts, "publisher", page)
    post = await shop.add("hello")
    await shop.sql(
        "WITH r AS (INSERT INTO reels (tenant_id, clip_id, form, photo_ids, status) VALUES "
        "(:t, gen_random_uuid(), '{}', '[]', 'discarded') RETURNING id) "
        "UPDATE posts SET reel_id = r.id FROM r",
        t=shop.tenant,
    )
    await shop.publish()
    assert not page.posts and await shop.status(post) == "cancelled"


async def test_reactions_and_comments_are_counted_on_published_posts(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def meta(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path.split('/', 2)[2]}")
        if request.url.path.endswith(("/reactions", "/comments")):
            total = 3 if request.url.path.endswith("/reactions") else 2
            return httpx.Response(200, json={"data": [], "summary": {"total_count": total}})
        return httpx.Response(200, json={"access_token": "page-token"})

    monkeypatch.setattr(
        posts, "live_page", lambda token: LivePage(token, httpx.MockTransport(meta))
    )
    monkeypatch.setenv("META_LIVE_READ", "1")
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_2")
    post = await shop.add("hello")
    await shop.sql(
        "UPDATE posts SET status = 'published', external_id = '77_1', published_at = now() "
        "WHERE id = :i",
        i=post,
    )
    await posts.count(shop.sessions["app"], UUID(shop.tenant))
    assert seen == []  # not an account we may read
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    await posts.count(shop.sessions["app"], UUID(shop.tenant))
    got = [await shop.sql(f"SELECT {c} FROM posts WHERE id = :i", i=post) for c in
           ("reactions", "comments")]  # fmt: skip
    assert got == [3, 2] and seen == ["GET 77", "GET 77_1/reactions", "GET 77_1/comments"]


async def test_page_messages_are_read_counted_and_kept_nowhere(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    old = (now - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    new = now.strftime("%Y-%m-%dT%H:%M:%S+0000")

    def said(who: str, when: str) -> dict[str, Any]:
        return {"message": "hi", "from": {"id": who}, "created_time": when}

    def meta(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/conversations"):
            return httpx.Response(200, json={"access_token": "page-token"})
        assert request.headers["authorization"] == "Bearer page-token"
        threads = [[said("5", new), said("77", new)], [said("77", new), said("6", old)]]
        data = [{"updated_time": new, "messages": {"data": t}} for t in threads]
        return httpx.Response(200, json={"data": data})

    monkeypatch.setattr(
        posts, "live_page", lambda token: LivePage(token, httpx.MockTransport(meta))
    )
    monkeypatch.setenv("META_LIVE_READ", "1")
    url = f"/tenants/{shop.tenant}/messages"
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_2")
    closed = await shop.client.get(url, headers=auth("owner"))
    assert closed.status_code == 409 and "not switched on" in closed.json()["detail"]
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    got = (await shop.client.get(url, headers=auth("owner"))).json()
    assert got["last_week"] == 1 and len(got["conversations"]) == 2
    assert [m["from_you"] for m in got["conversations"][0]["messages"]] == [False, True]

    monkeypatch.setattr(
        posts,
        "live_page",
        lambda token: LivePage(token, httpx.MockTransport(lambda r: httpx.Response(403))),
    )
    refused = await shop.client.get(url, headers=auth("owner"))
    assert refused.status_code == 409 and "permission" in refused.json()["detail"]


def test_the_api_has_a_simulated_page_to_read_messages_from() -> None:
    code = (
        "import apps.api.main\n"
        "from products.meta_ads import posts\n"
        "assert type(posts.publisher).__name__ == 'SimulatedPage'"
    )
    subprocess.run(
        [sys.executable, "-c", code], env={**os.environ, "META_SIMULATOR": "1"}, check=True
    )
