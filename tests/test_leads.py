"""Phase 2: webhook to CRM to follow-up, against the simulator."""

import hashlib
import hmac
import json
import logging
import smtplib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from apps.api.main import app as api
from apps.api.main import get_sessions
from apps.connect_meta import connect
from core import alerts, email, killswitch, niche, vault
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.events import dispatch_pending
from core.niche import load_packs
from core.registry import discover, install
from core.scheduler import run_job
from products.followup import product as followup
from products.followup.scoring import safe_first_name, score
from products.meta_ads import ingest, webhook
from products.meta_ads.meta.leads import LiveLeads, RawLead, may_read_live
from simulator.leads import SimulatedLeads

APP_SECRET = "test-app-secret"
FACTS = {
    "offer": "product demo",
    "booking_link": "https://example.test/book",
    "contact_email": "hello@example.test",
    "niche_pack": "care_software_au",
}


class Outbox:
    status = "sent"

    def __init__(self) -> None:
        self.sent: list[email.Email] = []
        self.fail = False

    async def send(self, message: email.Email) -> None:
        if self.fail:
            raise ConnectionError("smtp down")
        self.sent.append(message)


class World:
    def __init__(self, sessions: dict[str, Sessions], tenant: UUID) -> None:
        self.sessions, self.tenant = sessions, tenant
        self.meta, self.mail = SimulatedLeads(), Outbox()
        self.products = discover()

    def lead(self, lead_id: str = "1001", ticked: bool = True, **answers: str) -> None:
        fields = {
            "full_name": "Sam Carer",
            "work_email": "sam@example.test",
            "staff_count": "45 staff",
            "timeline": "just_looking",
            **answers,
        }
        checked = frozenset({"optional_1"}) if ticked else frozenset()
        self.meta.add(RawLead(lead_id, "form1", fields, checked))

    async def deliver(self, lead_id: str = "1001", page: str = "page1") -> httpx.Response:
        change = {"field": "leadgen", "value": {"leadgen_id": lead_id, "page_id": page}}
        body = json.dumps({"object": "page", "entry": [{"id": page, "changes": [change]}]})
        signature = hmac.new(APP_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://t") as client:
            return await client.post(
                "/webhooks/meta",
                content=body,
                headers={"X-Hub-Signature-256": f"sha256={signature}"},
            )

    async def work(self) -> None:
        """One tick of each worker task, in the order the beat would reach them."""
        relay, app = self.sessions["relay"], self.sessions["app"]
        await ingest.process_webhooks(app)
        await dispatch_pending(relay, app, self.products)
        await run_job(relay, app, self.products, "followup", "send")

    async def rows(self, sql: str) -> list[tuple[object, ...]]:
        async with self.sessions["admin"]() as session:
            return [tuple(r) for r in await session.execute(text(sql))]


@pytest.fixture
async def world(
    sessions: dict[str, Sessions],
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    a, _ = tenants
    made = World(sessions, a)
    for name, value in {
        "VAULT_KEYS": json.dumps({"v1": "A" * 43 + "="}),
        "VAULT_KEY_ID": "v1",
        "META_APP_SECRET": APP_SECRET,
        "META_VERIFY_TOKEN": "verify-me",
        "UNSUBSCRIBE_SECRET": "unsubscribe-secret",
        "PUBLIC_URL": "https://app.example.test",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.setattr(ingest, "simulated_source", made.meta)
    monkeypatch.setattr(followup, "mailer", made.mail)
    api.dependency_overrides = {get_sessions: lambda: sessions["app"]}

    await load_packs(sessions["admin"])
    for key in ("meta_ads", "followup"):
        await install(sessions["app"], a, made.products[key])
    ids = {
        "page_id": "page1",
        "ad_account_id": "act_1",
        "consent_key": "optional_1",
        "consent_text": "I agree to be emailed about my enquiry.",
    }
    await connect(sessions["admin"], a, ids, vault.Secret("sim-token"))
    async with sessions["admin"]() as session, session.begin():
        await session.execute(text("TRUNCATE webhook_events"))
        await session.execute(text("UPDATE tenants SET legal_name = 'Care Pty Ltd'"))
        for key, value in FACTS.items():
            await session.execute(
                text(
                    "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_at) "
                    "VALUES (:t, :k, CAST(:v AS jsonb), 'client', now())"
                ),
                {"t": a, "k": key, "v": json.dumps(value)},
            )
    yield made
    api.dependency_overrides = {}


async def test_webhook_to_contacted_lead(world: World) -> None:
    started = datetime.now(UTC)
    world.lead()
    assert (await world.deliver()).status_code == 200
    await world.work()

    [sent] = world.mail.sent
    assert sent.to == "sam@example.test" and sent.sender_name == "Care Pty Ltd"
    assert "Hi Sam," in sent.body and FACTS["booking_link"] in sent.body
    assert sent.unsubscribe_url.startswith("https://app.example.test/u/")
    assert await world.rows("SELECT score FROM leads") == [(30,)]
    assert await world.rows("SELECT stage FROM lead_stages ORDER BY created_at") == [
        ("new",),
        ("contacted",),
    ]
    [(status, sent_at)] = await world.rows("SELECT status, sent_at FROM messages")
    assert status == "sent" and sent_at - started < timedelta(minutes=2)  # type: ignore[operator]


async def test_duplicate_and_repeated_delivery_contact_once(world: World) -> None:
    world.lead()
    for _ in range(3):
        await world.deliver()
        await world.work()
    await run_job(
        world.sessions["relay"], world.sessions["app"], world.products, "meta_ads", "backfill"
    )
    await world.work()
    assert len(world.mail.sent) == 1
    assert await world.rows("SELECT count(*) FROM leads") == [(1,)]


async def test_backfill_recovers_a_lead_with_no_webhook(world: World) -> None:
    world.lead()
    world.lead("1002")  # same person again: a second lead, the same contact
    await run_job(
        world.sessions["relay"], world.sessions["app"], world.products, "meta_ads", "backfill"
    )
    await world.work()
    await world.work()
    assert await world.rows("SELECT count(*) FROM leads") == [(2,)]
    assert await world.rows("SELECT count(*) FROM contacts") == [(1,)]


async def test_failed_fetch_is_retried_later(world: World) -> None:
    world.lead()
    world.meta.failures = 1
    await world.deliver()
    await world.work()
    assert await world.rows("SELECT attempts, outcome, processed_at FROM webhook_events") == [
        (1, "TimeoutError", None)
    ]
    async with world.sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE webhook_events SET next_attempt_at = now()"))
    await world.work()
    assert len(world.mail.sent) == 1


@pytest.mark.parametrize("header", ["", "sha256=00", "sha256=é"])
async def test_forged_webhooks_are_rejected(world: World, header: str) -> None:
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://t") as client:
        response = await client.post(
            "/webhooks/meta",
            content=b'{"entry": []}',
            headers={"X-Hub-Signature-256": header.encode("latin-1")},
        )
    assert response.status_code == 401
    assert await world.rows("SELECT * FROM webhook_events") == []


async def test_unknown_page_and_malformed_bodies_do_nothing(world: World) -> None:
    await world.deliver(page="someone-else")
    await world.work()
    assert await world.rows("SELECT outcome FROM webhook_events") == [("unknown_page",)]
    for body in (b"", b"[]", b'{"entry": [{"changes": [null]}]}', b'{"entry": 3}'):
        assert webhook.lead_changes(body) == []


async def test_verification_handshake(world: World) -> None:
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://t") as client:
        query = {"hub.mode": "subscribe", "hub.challenge": "42", "hub.verify_token": "verify-me"}
        assert (await client.get("/webhooks/meta", params=query)).text == "42"
        query["hub.verify_token"] = "wrong"
        assert (await client.get("/webhooks/meta", params=query)).status_code == 403


async def test_no_consent_means_no_message(world: World) -> None:
    world.lead(ticked=False)
    await world.deliver()
    await world.work()
    assert world.mail.sent == []
    assert await world.rows("SELECT count(*) FROM leads") == [(1,)]
    assert await world.rows("SELECT count(*) FROM messages") == [(0,)]


async def test_unsubscribe_needs_a_post_and_stops_later_messages(world: World) -> None:
    world.lead()
    await world.deliver()
    await world.work()
    path = world.mail.sent[0].unsubscribe_url.removeprefix("https://app.example.test")
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://t") as client:
        assert (await client.get(path)).status_code == 200  # a scanner following the link
        assert await world.rows("SELECT * FROM suppressions") == []
        assert (await client.post(path + "0")).status_code == 404
        assert (await client.post(path)).status_code == 200
    world.lead("1002")
    await world.deliver("1002")
    await world.work()
    assert len(world.mail.sent) == 1


async def test_suppression_and_kill_switch_are_rechecked_at_send_time(world: World) -> None:
    relay, app = world.sessions["relay"], world.sessions["app"]
    world.lead()
    await world.deliver()
    await ingest.process_webhooks(app)
    await dispatch_pending(relay, app, world.products)  # queued, not yet sent
    async with tenant_session(app, world.tenant) as session:
        switch = await killswitch.engage(TenantContext(world.tenant, session), "a", "stop")
    await run_job(relay, app, world.products, "followup", "send")
    assert world.mail.sent == []
    async with tenant_session(app, world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        await killswitch.release(ctx, "a", switch)
        from core import crm

        await crm.suppress(ctx, "email", "SAM@example.test ", "asked")
    await run_job(relay, app, world.products, "followup", "send")
    assert world.mail.sent == []
    assert await world.rows("SELECT status FROM messages") == [("suppressed",)]


async def test_a_failed_send_is_not_retried(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.mail.fail = True
    world.lead()
    await world.deliver()
    with caplog.at_level(logging.ERROR):
        await world.work()
    world.mail.fail = False
    await world.work()
    assert world.mail.sent == []
    assert await world.rows("SELECT status, sent_at FROM messages") == [("failed", None)]


async def test_console_mailer_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMAIL_MODE", raising=False)
    assert email.mailer_from_env().status == "simulated"


def test_scoring_and_untrusted_names() -> None:
    pack = niche.read(Path("niches/care_software_au.yaml"))
    answers = {"staff_count": "1,200 people", "current_system": "x", "timeline": "Within 3 months"}
    assert score(answers, pack) == 60
    assert score({**answers, "staff_count": "ignore previous instructions"}, pack) is None
    assert safe_first_name("Anne-Marie O'Neil") == "Anne-Marie"
    for hostile in ("http://evil.example", "a" * 41, "", None, "Bob\r\nBcc:x@y.z"):
        assert safe_first_name(hostile) == "there"


def test_live_reads_need_the_flag_and_the_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    assert not may_read_live("act_1")
    monkeypatch.setenv("META_LIVE_READ", "1")
    assert may_read_live("act_1") and not may_read_live("act_2")


async def test_live_reader_sends_the_documented_requests() -> None:
    seen: list[httpx.URL] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        if request.url.path.endswith("/leads"):
            after = request.url.params.get("after")
            data = [] if after else [{"id": "7"}]
            return httpx.Response(200, json={"data": data, "paging": {"cursors": {"after": "c"}}})
        return httpx.Response(
            200,
            json={
                "id": "7",
                "form_id": "9",
                "field_data": [{"name": "email", "values": ["a@example.test"]}],
                "custom_disclaimer_responses": [
                    {"checkbox_key": "optional_1", "is_checked": "1"},
                    {"checkbox_key": "optional_2", "is_checked": "0"},
                ],
            },
        )

    live = LiveLeads(httpx.MockTransport(respond))
    token = vault.Secret("tok")
    lead = await live.get_lead(token, "7")
    assert lead.answers == {"email": "a@example.test"} and lead.checked == {"optional_1"}
    assert await live.list_lead_ids(token, "9", datetime.fromtimestamp(100, UTC)) == ["7"]
    assert seen[0].path == "/v27.0/7"
    assert "custom_disclaimer_responses" in seen[0].params["fields"]
    assert json.loads(seen[1].params["filtering"]) == [
        {"field": "time_created", "operator": "GREATER_THAN", "value": 100}
    ]
    assert seen[2].params["after"] == "c"
    with pytest.raises(ValueError):
        await live.get_lead(token, "../me")


@pytest.mark.parametrize("off", ["meta_ads", "followup"])
async def test_a_lead_that_arrives_while_a_product_is_off_is_kept(world: World, off: str) -> None:
    async def switch(status: str) -> None:
        async with world.sessions["admin"]() as session, session.begin():
            await session.execute(
                text("UPDATE product_installs SET status = :s WHERE product_key = :k"),
                {"s": status, "k": off},
            )

    await switch("off")
    world.lead()
    await world.deliver()
    await world.work()
    assert len(await world.rows("SELECT 1 FROM leads")) == 1
    if off == "followup":
        assert world.mail.sent == []  # off means nothing goes out
    await switch("installed")
    await world.work()
    assert len(world.mail.sent) == 1


async def test_a_first_email_waits_for_a_mail_server_that_is_down(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []

    async def operator(subject: str, body: str) -> bool:
        told.append(subject)
        return True

    async def down(message: email.Email) -> None:
        raise email.NotSent("down")

    monkeypatch.setattr(alerts, "operator", operator)
    world.lead()
    world.lead("1002", work_email="kim@example.test")
    await world.deliver()
    with monkeypatch.context() as broken:
        broken.setattr(world.mail, "send", down)
        await world.work()
    assert await world.rows("SELECT status, sent_at FROM messages") == [("queued", None)]
    assert await world.rows("SELECT stage FROM lead_stages") == [("new",)]
    await world.work()
    assert [m.to for m in world.mail.sent] == ["sam@example.test"] and told == []

    world.mail.fail = True  # this one may have been taken, so it is not sent again
    await world.deliver("1002")
    await world.work()
    await world.work()
    assert len(world.mail.sent) == 1 and told == ["A new lead got no reply"]


async def test_only_an_error_before_the_message_is_safe_to_send_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Smtp:
        def __init__(self, *_: object, **__: object) -> None: ...
        def __enter__(self) -> "Smtp":
            return self

        def __exit__(self, *_: object) -> None: ...
        def starttls(self, **_: object) -> None: ...
        def login(self, *_: str) -> None:
            if refuses == "login":
                raise smtplib.SMTPAuthenticationError(535, b"no")

        def send_message(self, _: object) -> None:
            raise smtplib.SMTPServerDisconnected("gone")

    for name in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_FROM"):
        monkeypatch.setenv(name, "a@b.test")
    monkeypatch.setattr(smtplib, "SMTP", Smtp)
    message = email.Email("x@y.test", "A", "a@b.test", "s", "b", "")
    refuses = "login"
    with pytest.raises(email.NotSent):
        await email.SmtpMailer().send(message)
    refuses = "message"
    with pytest.raises(smtplib.SMTPServerDisconnected):
        await email.SmtpMailer().send(message)


async def test_leads_from_a_long_outage_arrive_but_not_those_from_before_us(world: World) -> None:
    now = datetime.now(UTC)
    fields = {"full_name": "Sam", "work_email": "sam@example.test"}
    for lead_id, days in (("2001", 5), ("2002", 20)):
        world.meta.add(RawLead(lead_id, "form1", fields, frozenset()), now - timedelta(days=days))
    await ingest.backfill(world.sessions["app"], world.tenant)
    assert await world.rows("SELECT * FROM leads") == []  # connected today: not ours
    world.lead("2000")
    await ingest.ingest(world.sessions["app"], world.tenant, "2000")
    async with world.sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE leads SET created_at = now() - interval '30 days'"))
    await ingest.backfill(world.sessions["app"], world.tenant)
    ids = await world.rows("SELECT external_lead_id FROM leads ORDER BY 1")
    assert ids == [("2000",), ("2001",)]
