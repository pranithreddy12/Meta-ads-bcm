"""What the client is told by email."""

import json
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text

from core import email
from core.db import Sessions
from core.registry import discover, install
from products.meta_ads import launch, notify


class Outbox:
    status = "sent"

    def __init__(self) -> None:
        self.sent: list[email.Email] = []
        self.broken = False

    async def send(self, message: email.Email) -> None:
        if self.broken:
            raise OSError("mail server down")
        self.sent.append(message)


class Client:
    def __init__(self, sessions: dict[str, Sessions], tenant: UUID, out: Outbox) -> None:
        self.sessions, self.tenant, self.out = sessions, tenant, out

    async def sql(self, statement: str, **params: Any) -> None:
        async with self.sessions["admin"]() as session, session.begin():
            await session.execute(text(statement), {"t": self.tenant, **params})

    async def happened(self, actor: str, action: str, after: dict[str, Any]) -> None:
        await self.sql(
            "INSERT INTO audit_log (tenant_id, actor, action, target, after) "
            "VALUES (:t, :who, :what, 'act_1', CAST(:a AS jsonb))",
            who=actor, what=action, a=json.dumps(after),
        )

    async def tell(self) -> list[str]:
        self.out.sent.clear()
        await notify.tell(self.sessions["app"], self.tenant)
        return [m.subject for m in self.out.sent]


@pytest.fixture
async def client(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> Client:
    out = Outbox()
    monkeypatch.setattr(notify, "mailer", out)
    made = Client(sessions, tenants[0], out)
    await install(sessions["app"], made.tenant, discover()["meta_ads"])
    await made.sql(
        "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, confirmed_at) "
        "VALUES (:t, 'contact_email', CAST('\"owner@x.test\"' AS jsonb), 'client', 'a', now())"
    )
    return made


async def test_the_client_hears_of_a_pause_once(client: Client) -> None:
    await client.happened("watchdog", "watchdog.paused", {"paused": ["1"], "failed": []})
    assert await client.tell() == ["Your ads were paused"]
    assert client.out.sent[0].to == "owner@x.test"
    assert await client.tell() == []


async def test_a_pause_that_failed_is_not_reported_as_done(client: Client) -> None:
    await client.happened("watchdog", "watchdog.paused", {"paused": ["1"], "failed": ["2"]})
    await client.happened("pause", "pause.failed", {"paused": []})
    assert await client.tell() == ["Your ads may still be running"] * 2


async def test_mail_that_did_not_go_is_tried_again(client: Client) -> None:
    await client.happened("pause", "pause.confirmed", {"paused": ["1"]})
    client.out.broken = True
    with pytest.raises(OSError):
        await client.tell()
    client.out.broken = False
    assert await client.tell() == ["Your ads were paused"]


async def test_a_restricted_account_is_told_once_a_day(client: Client) -> None:
    await launch.freeze(client.sessions["app"], client.tenant, "act_1")
    await launch.freeze(client.sessions["app"], client.tenant, "act_1")
    assert await client.tell() == ["Meta restricted your ad account"]


async def test_the_weekly_report_gives_the_numbers_once(client: Client) -> None:
    app, tenant = client.sessions["app"], client.tenant
    await notify.report(app, tenant)
    assert client.out.sent == []  # a quiet week sends nothing
    await client.sql(
        "INSERT INTO insights_daily (tenant_id, account_id, ad_id, campaign_id, date, spend, "
        "impressions, frequency, actions) "
        "VALUES (:t, 'act_1', '1', '2', current_date, 12345, 10, 1, '{}')"
    )
    await notify.report(app, tenant)
    await notify.report(app, tenant)
    [message] = client.out.sent
    assert message.subject == "Your week: 0 leads"
    assert "123.45" in message.body and "Leads: 0" in message.body
