"""One section per issue of the 2026-12-24 audit. Each test failed before its fix."""

import io
import logging
from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.watchdog.meta import LiveGuard
from core import redact
from core.db import Sessions, tenant_session
from core.vault import Secret
from products.meta_ads.meta.account import LiveAccount
from products.meta_ads.meta.client import Status
from products.meta_ads.meta.leads import LiveLeads
from products.meta_ads.meta.write import LiveMeta
from tests.conftest import Database

FAKE = "EAAfaketokenfaketokenfaketoken0123456789"

# --- 1: tokens ---------------------------------------------------------------------------


async def test_no_meta_client_puts_the_token_in_the_url() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(400, json={"error": {}})

    transport = httpx.MockTransport(answer)
    token = Secret(FAKE)
    calls: list[Callable[[], Any]] = [
        lambda: LiveAccount(transport).account(token, "act_1"),
        lambda: LiveLeads(transport).get_lead(token, "1"),
        lambda: LiveGuard(transport).spend(token, "act_1", date.today(), date.today()),
        lambda: LiveGuard(transport).pause(token, "1"),
        lambda: LiveMeta(token, "1", transport).set_status("1", Status.PAUSED),
    ]
    for call in calls:
        try:
            await call()
        except Exception as error:
            assert FAKE not in str(error)
    assert len(seen) == len(calls)
    for request in seen:
        assert FAKE not in str(request.url) and FAKE.encode() not in request.content
        assert request.headers["authorization"] == f"Bearer {FAKE}"


async def test_secrets_are_scrubbed_before_they_are_stored(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a = tenants[0]
    dirty = f"400 for url https://graph.facebook.com/x?access_token={FAKE}"
    async with tenant_session(sessions["app"], a) as session:
        await session.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor, action, target, after) VALUES "
                "(:t, 'x', 'x', :target, CAST(:a AS jsonb))"
            ),
            {"t": a, "target": dirty, "a": f'{{"reasons": "{dirty}"}}'},
        )
    async with sessions["admin"]() as session:
        row = (await session.execute(text("SELECT target, after::text FROM audit_log"))).one()
    assert FAKE not in row[0] + row[1] and "[REDACTED]" in row[0]


async def test_api_replies_are_scrubbed() -> None:
    from fastapi import HTTPException
    from httpx import ASGITransport, AsyncClient

    from apps.api.main import app

    @app.get("/test-leak")
    async def leak(fail: bool = False) -> dict[str, str]:
        if fail:
            raise HTTPException(400, f"access_token={FAKE}")
        return {"error": f"access_token={FAKE}"}

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            for url in ("/test-leak", "/test-leak?fail=true"):
                reply = await client.get(url)
                assert FAKE not in reply.text and reply.json()
    finally:
        app.router.routes.pop()


def test_access_log_lines_still_format_and_are_scrubbed() -> None:
    from uvicorn.logging import AccessFormatter

    before = logging.getLogRecordFactory()
    redact.install()
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(AccessFormatter("%(request_line)s %(status_code)s"))
    log = logging.getLogger("test.access")
    log.handlers.clear()
    log.addHandler(handler)
    log.propagate = False
    try:
        log.warning('%s - "%s %s HTTP/%s" %d', "1.2.3.4", "GET",
                    f"/hook?hub.verify_token={FAKE}", "1.1", 200)
    finally:
        log.removeHandler(handler)
        logging.setLogRecordFactory(before)
    assert "GET /hook?hub.verify_token=[REDACTED]" in out.getvalue()
    assert FAKE not in out.getvalue()


async def test_existing_rows_can_be_cleaned(
    database: Database, sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    from apps.scrub import scrub

    plain = async_sessionmaker(create_async_engine(database.admin))
    async with plain() as session, session.begin():
        # Written past the shared guard, as rows from before the fix were.
        await session.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor, action, target) "
                f"VALUES ('{tenants[0]}', 'x', 'x', 'access_token={FAKE}')"
            )
        )
    assert await scrub(sessions["admin"]) == {"audit_log.target": 1}
    async with sessions["admin"]() as session:
        assert FAKE not in await session.scalar(text("SELECT target FROM audit_log"))
