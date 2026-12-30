"""Phase 8: a new client signs up, connects, signs and starts with no operator and no code."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from apps.api import deps
from apps.api import onboarding as routes
from core import ai, billing
from core.db import Sessions
from core.events import dispatch_pending
from core.niche import load_packs
from core.registry import discover
from core.scheduler import run_job
from products.followup import product as followup
from products.meta_ads import generate, ingest, launch, sync
from products.meta_ads.meta.leads import RawLead
from products.meta_ads.meta.login import LiveLogin
from simulator.account import SimulatedAccount
from simulator.leads import SimulatedLeads
from simulator.login import SimulatedLogin
from simulator.meta import SimulatedMeta
from tests.test_api import app, auth, client, make_tenant  # noqa: F401 - fixture
from tests.test_creative import PLAN, drawn, live_link
from tests.test_creative import Fake as Model
from tests.test_leads import Outbox


class Fake:
    def __init__(self) -> None:
        self.account = SimulatedAccount()
        self.login = SimulatedLogin()
        self.leads = SimulatedLeads()


@pytest.fixture
async def fake(
    sessions: dict[str, Sessions], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Fake]:
    made = Fake()
    monkeypatch.setenv("VAULT_KEYS", json.dumps({"v1": "A" * 43 + "="}))
    monkeypatch.setenv("VAULT_KEY_ID", "v1")
    monkeypatch.setenv("META_APP_SECRET", "s")
    monkeypatch.setenv("UNSUBSCRIBE_SECRET", "u")
    monkeypatch.setenv("PUBLIC_URL", "https://api.example.test")
    monkeypatch.setenv("WEB_URL", "http://localhost:3000")
    monkeypatch.setenv("OPERATOR_USER_IDS", "op")
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.setattr(sync, "simulated_account", made.account)
    monkeypatch.setattr(launch, "simulated_writer", SimulatedMeta(made.account))
    monkeypatch.setattr(ingest, "simulated_source", made.leads)
    monkeypatch.setattr(routes, "simulated_login", made.login)
    monkeypatch.setattr(followup, "mailer", Outbox())
    await load_packs(sessions["admin"])
    app.dependency_overrides[deps.get_console] = lambda: sessions["console"]
    yield made


async def ok(response: httpx.Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if response.content else None


def unique_page(fake: Fake) -> str:
    page = str(uuid4().int)[:15]  # the database is shared, and a Page has one owner
    fake.login.pages_granted = [{"id": page, "name": "Care Co"}]
    return page


async def connect(client: AsyncClient, base: str, user: str, page: str) -> Any:
    url = (await ok(await client.get(f"{base}/connect/meta", headers=auth(user))))["url"]
    query = parse_qs(urlsplit(url).query)
    reply = await client.post(
        f"{base}/connect/meta",
        json={"code": "abc", "state": query["state"][0]},
        headers=auth(user),
    )
    assert (await ok(reply))["pages"] == [{"id": page, "name": "Care Co"}]
    return await client.post(
        f"{base}/connect/meta/finish",
        json={"page_id": page, "ad_account_id": "act_1", "dataset_id": "555"},
        headers=auth(user),
    )


async def test_a_new_client_goes_live_without_code_changes(
    client: AsyncClient,
    fake: Fake,
    sessions: dict[str, Sessions],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = f"new-{uuid4().hex}"
    tenant = await make_tenant(client, user, "Care Co")
    base = f"/tenants/{tenant}"

    async def put(path: str, body: Any) -> None:
        await ok(await client.put(f"{base}/{path}", json=body, headers=auth(user)), 204)

    async def post(path: str, body: Any = None, status: int = 200) -> Any:
        return await ok(await client.post(f"{base}/{path}", json=body, headers=auth(user)), status)

    async def steps() -> dict[str, bool]:
        state = await ok(await client.get(f"{base}/onboarding", headers=auth(user)))
        return {s["key"]: s["done"] for s in state["steps"]}

    assert not any((await steps()).values())
    for product in ("meta_ads", "followup"):
        await post(f"products/{product}", status=204)
    await put("legal-name", {"legal_name": "Care Co Pty Ltd"})
    for key, value in (
        ("offer", "product demo"),
        ("booking_link", "https://x.example/b"),
        ("contact_email", "hello@x.example"),
        ("privacy_url", "https://x.example/p"),
        ("niche_pack", "care_software_au"),
        ("audience", "care providers"),
        ("locations", ["AU"]),
    ):
        await put(f"brain/facts/{key}", {"value": value})
    assert not (await steps())["business"]  # no brand colours yet, so no ad could be made
    colours = {"background": "#0b2545", "text": "#ffffff", "accent": "#13c4a3"}
    await put("brain/facts/brand_kit", {"value": {"name": "Care Co", **colours}})
    assert (await steps())["business"]

    page = unique_page(fake)
    assert (await ok(await connect(client, base, user, page)))["subscribed"] is False
    assert (await steps())["meta"]

    fit = await post(
        "onboarding/budget", {"monthly_budget_minor": 400_000, "target_cpl_minor": 4000}
    )
    assert fit["result"] == "slow"
    await put(
        "meta-ads/settings",
        {"target_cpl_minor": 4000, "offer": "product demo", "locations": ["AU"]},
    )
    now = datetime.now(UTC)
    terms = {
        **fit["mandate"],
        "max_step_pct": 20,
        "cooldown_hours": 72,
        "offers": ["product demo"],
        "locations": ["AU"],
        "mode": "supervised",
        "watchdog_may_pause": True,
        "starts_at": (now - timedelta(days=1)).isoformat(),
        "ends_at": (now + timedelta(days=300)).isoformat(),
    }
    await post("mandates", {"accept": True, "signer_name": "Ada", "terms": terms}, 201)

    # Starting is refused, and says why, until a test lead has had its follow-up.
    refused = await post("onboarding/start", status=409)
    assert "test_lead" in refused["detail"]

    fake.leads.add(
        RawLead(
            str(uuid4().int)[:16],
            "form1",
            {"full_name": "Test", "work_email": "t@x.example", "timeline": "just_looking"},
            frozenset({"email_consent"}),
        )
    )
    relay, application = sessions["relay"], sessions["app"]
    await ingest.backfill(application, uuid_of(tenant))
    await dispatch_pending(relay, application, discover())
    await run_job(relay, application, discover(), "followup", "send")

    assert await post("onboarding/start") == {"mode": "supervised"}
    state = await ok(await client.get(f"{base}/onboarding", headers=auth(user)))
    assert state["next"] is None and [c for c in state["checks"] if not c["ok"]] == []
    await post("onboarding/start", status=409)  # later mode changes are the operator's

    # Live: approve a claim, make ads, and launch them with a click.
    claim = await post("claims", {"text": "Rosters are kept in one place", "proof": "demo"}, 201)
    await post(f"claims/{claim['id']}/approve", status=204)
    words = {
        "angle": "pain",
        "primary_text": "Keep rosters in one place.",
        "headline": "Book a demo",
        "description": "See it work",
        "image_headline": "One place for rosters",
        "image_subline": "Book a product demo",
        "claim_ids": [claim["id"]],
    }
    monkeypatch.setattr(
        ai,
        "backend",
        Model(
            Plan={**PLAN, "offer": "product demo"},
            Batch={"ads": [words]},
            Reviews={"reviews": [{"index": 0, "verdict": "pass", "reasons": []}]},
        ),
    )
    plan = await post("meta-ads/plans", {"ads": 1}, 202)
    await generate.run(application, uuid_of(tenant), link=live_link, draw=drawn)
    made = await post_get(client, f"{base}/meta-ads/plans", user)
    assert made[0]["status"] == "ready" and made[0]["creatives"][0]["verdict"] == "pass"
    await post(
        "meta-ads/launches",
        {"plan_id": plan["id"], "daily_budget_minor": fit["daily_budget_minor"]},
        202,
    )

    async def launched() -> Any:
        for _ in range(3):
            await launch.run(application, uuid_of(tenant))
        return (await post_get(client, f"{base}/meta-ads/launches", user))[0]

    # A new connection is read-only for 3 days: the launch is held and says why.
    held = await launched()
    assert (held["status"], held["error"]) == ("blocked", "account:warming_up")
    async with sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE connections SET created_at = now() - interval '4 days'"))
    await post(f"meta-ads/launches/{held['id']}/retry", status=204)
    live = await launched()
    assert live["status"] == "live", live
    campaigns = [o for o in fake.account.things.values() if o.kind == "campaign"]
    assert [c.status for c in campaigns] == ["ACTIVE"]


def uuid_of(value: str) -> UUID:
    return UUID(value)


async def post_get(client: AsyncClient, path: str, user: str) -> Any:
    return await ok(await client.get(path, headers=auth(user)))


async def test_a_page_the_login_does_not_list_cannot_be_claimed(
    client: AsyncClient, fake: Fake
) -> None:
    tenant = await make_tenant(client, "claimer", "A")
    base = f"/tenants/{tenant}"

    async def named(path: str, user: str) -> None:
        body = {"legal_name": "Care Co Pty Ltd"}
        await ok(await client.put(f"{path}/legal-name", json=body, headers=auth(user)), 204)

    await named(base, "claimer")
    page = unique_page(fake)
    await ok(await connect(client, base, "claimer", page))
    reply = await client.post(
        f"{base}/connect/meta/finish",
        json={"page_id": "999", "ad_account_id": "act_1"},
        headers=auth("claimer"),
    )
    assert reply.status_code == 409

    other = await make_tenant(client, "second", "B")
    await named(f"/tenants/{other}", "second")
    taken = await connect(client, f"/tenants/{other}", "second", page)
    assert taken.status_code == 409 and "another" in taken.json()["detail"]


async def test_a_login_reply_meant_for_another_business_is_refused(
    client: AsyncClient, fake: Fake
) -> None:
    mine = await make_tenant(client, "mine", "Mine")
    theirs = await make_tenant(client, "theirs", "Theirs")
    unique_page(fake)
    reply = await ok(await client.get(f"/tenants/{theirs}/connect/meta", headers=auth("theirs")))
    state = parse_qs(urlsplit(reply["url"]).query)["state"][0]
    stolen = await client.post(
        f"/tenants/{mine}/connect/meta", json={"code": "c", "state": state}, headers=auth("mine")
    )
    assert stolen.status_code == 409


@pytest.mark.parametrize(
    ("monthly", "cpl", "result"),
    [(3_000_000, 2000, "fits"), (400_000, 4000, "slow"), (20_000, 4000, "refuse")],
)
async def test_budget_fit(
    client: AsyncClient, fake: Fake, monthly: int, cpl: int, result: str
) -> None:
    tenant = await make_tenant(client, "budget", "B")
    reply = await client.post(
        f"/tenants/{tenant}/onboarding/budget",
        json={"monthly_budget_minor": monthly, "target_cpl_minor": cpl},
        headers=auth("budget"),
    )
    body = await ok(reply)
    assert body["result"] == result
    assert body["mandate"]["monthly_cap"] == monthly


async def test_a_business_without_a_target_can_still_set_up(
    client: AsyncClient, fake: Fake
) -> None:
    base = f"/tenants/{await make_tenant(client, 'budget', 'B')}"
    owner = auth("budget")
    sent = {"monthly_budget_minor": 3_000_000}
    body = await ok(await client.post(f"{base}/onboarding/budget", json=sent, headers=owner))
    assert body["result"] == "measure" and body["mandate"]["monthly_cap"] == 3_000_000
    assert body["daily_budget_to_leave_learning_minor"] is None

    assert (await client.post(f"{base}/products/meta_ads", headers=owner)).is_success
    goal = {"target_cpl_minor": None, "offer": "demo", "locations": ["IN"]}
    saved = await client.put(f"{base}/meta-ads/settings", json=goal, headers=owner)
    assert saved.is_success, saved.text
    state = await ok(await client.get(f"{base}/onboarding", headers=owner))
    assert {s["key"]: s["done"] for s in state["steps"]}["goal"]


async def test_the_login_calls_are_the_documented_ones() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("access_token"):
            return httpx.Response(200, json={"access_token": "tok"})
        if request.url.path.endswith("accounts"):
            row = {"id": "7", "name": "P", "access_token": "page-tok"}
            return httpx.Response(200, json={"data": [row]})
        return httpx.Response(200, json={"success": True})

    login = LiveLogin("app1", "sec", "cfg", httpx.MockTransport(answer))
    url = urlsplit(login.url("https://w.example/onboarding", "st"))
    assert url.netloc == "www.facebook.com" and url.path.endswith("/dialog/oauth")
    assert parse_qs(url.query) == {
        "client_id": ["app1"],
        "config_id": ["cfg"],
        "state": ["st"],
        "redirect_uri": ["https://w.example/onboarding"],
        "response_type": ["code"],
        "override_default_response_type": ["true"],
    }
    token = await login.exchange("code1", "https://w.example/onboarding")
    assert token.reveal() == "tok"
    assert [p["id"] for p in await login.pages(token)] == ["7"]
    await login.subscribe(token, "7")
    assert seen[-1].method == "POST" and seen[-1].url.path.endswith("/7/subscribed_apps")
    assert b"leadgen" in seen[-1].content and b"page-tok" not in seen[-1].content
    assert seen[-1].headers["authorization"] == "Bearer page-tok"


# --- billing ---------------------------------------------------------------------------------


async def test_a_plan_bills_setup_once_and_each_month(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    tenant = await make_tenant(client, "payer", "Payer")
    base = f"/tenants/{tenant}/billing"
    refused = await client.post(f"{base}/subscribe", json={"plan": "pilot"}, headers=auth("payer"))
    assert refused.status_code == 422  # a pilot is the operator's to give
    for status in (204, 409):
        reply = await client.post(
            f"{base}/subscribe", json={"plan": "growth"}, headers=auth("payer")
        )
        assert reply.status_code == status

    start = date.today()
    for days in (0, 1, 31, 31, 62):
        await billing.invoice_due(sessions["console"], start + timedelta(days=days))
    body = await ok(await client.get(base, headers=auth("payer")))
    assert body["plan"] == "growth"
    mine = sorted((i["item"], i["amount_minor"], i["status"]) for i in body["invoices"])
    assert mine == [
        ("month 1", 50_000, "due"),
        ("month 2", 50_000, "due"),
        ("month 3", 50_000, "due"),
        ("setup", 100_000, "due"),
    ]
    async with sessions["app"]() as session, session.begin():
        with pytest.raises(Exception, match="permission denied"):
            await session.execute(text("UPDATE invoices SET status = 'paid'"))


async def test_a_pilot_bills_two_months_only(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    tenant = await make_tenant(client, "pilot", "Pilot")
    reply = await client.put(
        f"/operator/tenants/{tenant}/plan", json={"plan": "pilot"}, headers=auth("op")
    )
    assert reply.status_code == 204
    await billing.invoice_due(sessions["console"], date.today() + timedelta(days=300))
    body = await ok(await client.get(f"/tenants/{tenant}/billing", headers=auth("pilot")))
    assert sorted(i["item"] for i in body["invoices"]) == ["month 1", "month 2", "setup"]


# --- operator console -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/operator/clients", None),
        ("POST", "/operator/kill-switch", {"on": True, "reason": "x"}),
        ("PUT", f"/operator/tenants/{uuid4()}/plan", {"plan": "scale"}),
        ("POST", f"/operator/tenants/{uuid4()}/mode", {"mode": "autopilot"}),
        ("POST", f"/operator/invoices/{uuid4()}/paid", None),
    ],
)
async def test_only_the_operator_reaches_the_console(
    client: AsyncClient, fake: Fake, method: str, path: str, body: Any
) -> None:
    reply = await client.request(method, path, json=body, headers=auth("someone"))
    assert reply.status_code == 404


async def test_the_console_shows_clients_and_acts(
    client: AsyncClient, fake: Fake, sessions: dict[str, Sessions]
) -> None:
    tenant = await make_tenant(client, "watched", "Watched Co")
    await client.post(
        f"/tenants/{tenant}/billing/subscribe", json={"plan": "scale"}, headers=auth("watched")
    )

    async def row() -> dict[str, Any]:
        rows = await ok(await client.get("/operator/clients", headers=auth("op")))
        [found] = [r for r in rows if r["id"] == tenant]
        return dict(found)

    before = await row()
    assert before["name"] == "Watched Co" and before["plan"] == "scale"
    assert before["due_minor"] == 350_000 and before["paid_minor"] == 0  # setup and month 1
    [invoice] = [i for i in before["unpaid"] if i["item"] == "setup"]
    paid = await client.post(f"/operator/invoices/{invoice['id']}/paid", headers=auth("op"))
    assert paid.status_code == 204
    assert (await row())["paid_minor"] == 250_000

    switch = {"reason": "drill", "scope": "global"}
    for on, count in ((True, 1), (False, 0)):
        reply = await client.post(
            "/operator/kill-switch", json={**switch, "on": on}, headers=auth("op")
        )
        assert reply.status_code == 204
        seen = await client.get(f"/tenants/{tenant}/kill-switches", headers=auth("watched"))
        assert len(seen.json()) == count

    # Autopilot still has to pass preflight, and a move down never does.
    await client.post(f"/tenants/{tenant}/products/meta_ads", headers=auth("watched"))
    up = await client.post(
        f"/operator/tenants/{tenant}/mode", json={"mode": "autopilot"}, headers=auth("op")
    )
    assert up.status_code == 409 and "preflight" in up.json()["detail"]
    down = await client.post(
        f"/operator/tenants/{tenant}/mode", json={"mode": "shadow"}, headers=auth("op")
    )
    assert down.status_code == 204


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM leads",
        "SELECT * FROM contacts",
        "SELECT * FROM messages",
        "SELECT ciphertext FROM connections",
        "SELECT * FROM mandates",
        "UPDATE tenants SET name = 'x'",
    ],
)
async def test_the_console_role_cannot_read_client_data(
    sessions: dict[str, Sessions], sql: str
) -> None:
    async with sessions["console"]() as session, session.begin():
        with pytest.raises(Exception, match="permission denied"):
            await session.execute(text(sql))


def test_hmac_helper_is_not_guessable() -> None:
    a, b = uuid4(), uuid4()
    with_a = routes.sign_state(a, "u", "key")
    assert routes.read_state(with_a, a, "u", "key")
    assert not routes.read_state(with_a, b, "u", "key")
    assert not routes.read_state(with_a, a, "v", "key")
    assert not routes.read_state(with_a, a, "u", "other")
    old = f"1.{hmac.new(b'key', f'oauth|{a}|u|1'.encode(), hashlib.sha256).hexdigest()}"
    assert not routes.read_state(old, a, "u", "key")
