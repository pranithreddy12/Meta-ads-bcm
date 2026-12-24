"""One section per issue of the 2026-12-24 audit. Each test failed before its fix."""

import io
import json
import logging
from collections.abc import Callable
from dataclasses import fields, replace
from datetime import UTC, date, datetime
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.set_mode import set_mode
from apps.watchdog.meta import LiveGuard
from core import ai, crm, killswitch, niche, redact
from core import alerts as alerts_module
from core.contract import Event, TenantContext
from core.db import Sessions, tenant_session
from core.registry import discover
from core.vault import Secret
from products.followup import product as followup
from products.meta_ads import launch, optimiser, reconcile, sync
from products.meta_ads.meta.account import AccountInfo, AdObject, LiveAccount
from products.meta_ads.meta.client import Kind, Status
from products.meta_ads.meta.leads import LiveLeads
from products.meta_ads.meta.write import LiveMeta, payload
from simulator.meta import Fault
from tests.conftest import Database
from tests.smtp_server import Server, certificate
from tests.test_ads import World as AdsWorld
from tests.test_ads import today
from tests.test_ads import world as ads_world
from tests.test_launch import World, world  # noqa: F401 - fixture

FAKE = "EAAfaketokenfaketokenfaketoken0123456789"
# The phase 3 world: one live campaign "100" and a simulated account.
ads = pytest.fixture(ads_world._get_wrapped_function())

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


# --- 2: forms and score rules share keys ---------------------------------------------------


async def scored(sessions: dict[str, Sessions], tenant: UUID, answers: dict[str, str]) -> Any:
    """The real path: a lead arrives, the follow-up consumer scores it."""
    await niche.load_packs(sessions["admin"])
    async with sessions["admin"]() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_at) VALUES "
                "(:t, 'niche_pack', '\"care_software_au\"', 'client', now()) "
                "ON CONFLICT (tenant_id, key) DO NOTHING"
            ),
            {"t": tenant},
        )
    async with tenant_session(sessions["app"], tenant) as session:
        ctx = TenantContext(tenant, session)
        lead_id = await crm.add_lead(
            ctx, crm.NewLead(uuid4().hex, "meta", "Ann", None, None, answers, None)
        )
        await followup.on_lead(
            ctx, Event(uuid4(), tenant, "lead.created", {"lead_id": str(lead_id)})
        )
        return await session.scalar(text("SELECT score FROM leads WHERE id = :i"), {"i": lead_id})


def form_keys() -> list[str]:
    """The question keys a launched lead form sends to Meta."""
    pack = niche.read(Path("niches/care_software_au.yaml")).model_dump()
    spec = {
        "questions": pack["form_questions"][:3], "privacy_url": "https://x/p",
        "follow_up_url": "https://x/b", "consent_key": "k", "consent_text": "t",
    }
    sent = json.loads(payload(Kind.LEAD_FORM, "n", spec, "1")["questions"])
    return [q["key"] for q in sent if q["type"] == "CUSTOM"]


async def test_a_perfect_answer_to_the_launched_form_scores(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    keys = form_keys()
    answers = {keys[0]: "200", keys[1]: "Excel", keys[2]: "within_3_months"}
    assert await scored(sessions, tenants[0], answers) == 60


@pytest.mark.parametrize(
    "change",
    [{"staff_count": None}, {"something_else": "x"}, {"timeline": "no idea"}],
    ids=["missing", "unknown-key", "unknown-option"],
)
async def test_an_unreadable_answer_needs_review_not_zero(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID], change: dict[str, str | None]
) -> None:
    given = {"staff_count": "200", "current_system": "Excel", "timeline": "within_3_months"}
    answers = {k: v for k, v in {**given, **change}.items() if v is not None}
    assert await scored(sessions, tenants[0], answers) is None


def test_a_score_rule_must_name_a_form_question() -> None:
    data = niche.read(Path("niches/care_software_au.yaml")).model_dump()
    data["score_rules"] = [{"question": "nothing_asks_this", "equals": "x", "points": 1}]
    with pytest.raises(ValueError, match="nothing_asks_this"):
        niche.NichePack.model_validate(data)


# --- 3: currencies -------------------------------------------------------------------------


async def test_launch_is_blocked_when_currencies_differ(world: World) -> None:  # noqa: F811
    await world.sign()
    await world.sql("UPDATE tenants SET currency = 'USD' WHERE id = :t")  # the account is AUD
    launch_id = await world.launched()
    await world.run()
    status, error = await world.status(launch_id)
    assert status == "blocked" and "currency" in error
    assert not world.meta.objects


# --- 4: "Pause everything" -----------------------------------------------------------------


@pytest.fixture
async def alerts(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Operator emails that would have gone out."""
    sent: list[Any] = []

    class Box:
        status = "sent"

        async def send(self, message: Any) -> None:
            sent.append(message)

    monkeypatch.setenv("OPERATOR_EMAIL", "ops@example.test")
    monkeypatch.setattr("core.email.mailer_from_env", Box)
    return sent


async def press_pause(ads: AdsWorld, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The button, through the API, as a member of the tenant."""
    from httpx import ASGITransport, AsyncClient

    from apps.api.auth import current_user
    from apps.api.main import app, get_sessions

    async with ads.sessions["admin"]() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO memberships (tenant_id, clerk_user_id, role) "
                "VALUES (:t, 'mel', 'member') ON CONFLICT DO NOTHING"
            ),
            {"t": ads.tenant},
        )
    monkeypatch.setitem(app.dependency_overrides, get_sessions, lambda: ads.sessions["app"])
    monkeypatch.setitem(app.dependency_overrides, current_user, lambda: "mel")
    if find_spec("apps.watchdog.pause"):  # absent before the fix
        monkeypatch.setattr("apps.watchdog.pause.simulated", ads.meta)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        reply = await client.post(f"/tenants/{ads.tenant}/kill-switches", json={})
        summary = await client.get(f"/tenants/{ads.tenant}/dashboard?days=7")
    assert reply.status_code == 201, reply.text
    return {"ads": None, **reply.json(), "dashboard": summary.json().get("ads_paused")}


async def test_the_button_pauses_at_once_whatever_the_mandate_says(
    ads: AdsWorld, alerts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    await ads.sign(watchdog_may_pause=False)
    answer = await press_pause(ads, monkeypatch)
    assert ads.status() == "PAUSED"
    assert answer["ads"] == "paused" and answer["dashboard"] == "paused"
    assert not alerts


@pytest.mark.parametrize("how", ["ignored", "refused"])
async def test_an_unconfirmed_pause_says_so_and_alerts(
    ads: AdsWorld, alerts: list[Any], monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    async def pause(token: Secret, campaign: str) -> None:
        if how == "refused":
            raise httpx.HTTPError("Meta said no")

    monkeypatch.setattr(ads.meta, "pause", pause)
    await ads.sign()
    answer = await press_pause(ads, monkeypatch)
    assert ads.status() == "ACTIVE"
    assert answer["ads"] == "not_confirmed" and answer["dashboard"] == "not_confirmed"
    assert len(alerts) == 1 and "pause" in alerts[0].subject.lower()


async def test_the_watchdog_honours_the_button_without_a_mandate_or_spend(
    ads: AdsWorld, alerts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreadable(*_: Any) -> int:
        raise httpx.HTTPError("insights are down")

    monkeypatch.setattr(ads.meta, "spend", unreadable)
    async with tenant_session(ads.sessions["app"], ads.tenant) as session:
        await killswitch.engage(TenantContext(ads.tenant, session), "mel", "stop")
    await ads.guard()
    assert ads.status() == "PAUSED"


# --- 5: all spend counts -------------------------------------------------------------------


async def judged(ads: AdsWorld) -> Any:
    async with tenant_session(ads.sessions["app"], ads.tenant) as session:
        return await optimiser.snapshot(TenantContext(ads.tenant, session), datetime.now(UTC))


@pytest.mark.parametrize("status", ["WITH_ISSUES", "IN_PROCESS", "PENDING_REVIEW"])
async def test_a_campaign_that_is_on_counts_whatever_meta_calls_it(
    ads: AdsWorld, status: str
) -> None:
    ads.meta.put(AdObject("300", "campaign", "d", "ACTIVE", status, daily_budget=7000))
    await ads.sync()
    assert (await judged(ads)).committed == {"100": 5000, "300": 7000}


async def test_a_lifetime_budget_counts_in_full(ads: AdsWorld) -> None:
    budget = {"lifetime_budget": 90_000}
    known = {f.name for f in fields(AdObject)}
    extra = budget if budget.keys() <= known else {}
    ads.meta.put(AdObject("300", "campaign", "d", "ACTIVE", "ACTIVE", **extra))
    await ads.sync()
    assert (await judged(ads)).committed == {"100": 5000, "300": 90_000}


async def test_spend_missing_from_the_ad_rows_still_counts(ads: AdsWorld) -> None:
    """Meta leaves deleted and archived ads out of ad-level rows, not out of the account."""
    ads.spend("201", 100)
    ads.meta.hidden = [(today(), 4000)]
    await ads.sync()
    assert (await judged(ads)).spend.today == 4100


async def test_unreadable_spend_blocks_increases_and_alerts_once(
    ads: AdsWorld, alerts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    await ads.sync()
    real = ads.meta.insights

    async def down(*_: Any) -> Any:
        raise httpx.HTTPError("insights are down")

    monkeypatch.setattr(ads.meta, "insights", down)
    for _ in range(2):
        with pytest.raises(httpx.HTTPError):
            await ads.sync()
    assert (await judged(ads)).spend is None and len(alerts) == 1
    monkeypatch.setattr(ads.meta, "insights", real)
    await ads.sync()
    assert (await judged(ads)).spend is not None


async def test_the_watchdog_alerts_when_it_cannot_read_spend(
    ads: AdsWorld, alerts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_: Any) -> int:
        raise httpx.HTTPError("insights are down")

    monkeypatch.setattr(ads.meta, "spend", down)
    await ads.sign()
    await ads.guard()
    await ads.guard()
    assert len(alerts) == 1 and "spend" in alerts[0].subject.lower()


# --- 6: a spend limit held by Meta ---------------------------------------------------------


async def test_each_campaign_we_create_carries_a_meta_spend_cap(world: World) -> None:  # noqa: F811
    await world.sign(monthly_cap=700_000)
    launch_id = await world.launched()
    await world.run()
    assert (await world.status(launch_id))[0] == "live"
    [(spec,)] = await world.sql("SELECT spec FROM desired_objects WHERE kind = 'campaign'")
    [campaign] = world.made(Kind.CAMPAIGN)
    held = 700_000 - 8842  # the reserve for late reporting
    assert spec.get("spend_cap_minor") == campaign.details.get("spend_cap_minor") == held
    sent = payload(Kind.CAMPAIGN, "n", spec, "1")
    assert sent["spend_cap"] == str(held)


# --- 7: the form and the ad category -------------------------------------------------------


async def reword(world: World, plan_id: UUID, text_: str) -> None:  # noqa: F811
    await world.sql(
        "UPDATE creatives SET content = jsonb_set(content, '{primary_text}', "
        "to_jsonb(CAST(:x AS text))) WHERE plan_id = :p",
        x=text_, p=plan_id,
    )


async def category(world: World, launch_id: UUID) -> str:  # noqa: F811
    await world.run()
    assert (await world.status(launch_id))[0] == "live"
    return str(world.made(Kind.CAMPAIGN)[0].details["special_ad_category"])


@pytest.mark.parametrize(
    "question", ["Do you have a disability?", "What is your date of birth?", "Guaranteed savings?"]
)
async def test_a_form_that_fails_the_checks_is_not_launched(
    world: World, question: str  # noqa: F811
) -> None:
    pack = niche.read(Path("niches/care_software_au.yaml")).model_dump(mode="json")
    pack |= {"key": "bad_form", "score_rules": [], "version": 1 + len(question)}
    pack["form_questions"] = [{"key": "q", "label": question, "options": []}]
    await world.sql(
        "INSERT INTO niche_pack_versions (key, version, data) VALUES "
        "('bad_form', :v, CAST(:d AS jsonb)) ON CONFLICT DO NOTHING",
        v=pack["version"], d=json.dumps(pack),
    )
    await world.sql(
        "UPDATE brain_facts SET value = '\"bad_form\"' WHERE tenant_id = :t AND key = 'niche_pack'"
    )
    await world.sign()
    try:
        with pytest.raises(ValueError, match="form"):
            await world.launched()
    finally:  # the table is shared by every test
        await world.sql("DELETE FROM niche_pack_versions WHERE key = 'bad_form'")


async def test_recruitment_wording_makes_it_an_employment_ad(world: World) -> None:  # noqa: F811
    await world.sign()
    plan_id = await world.plan()  # the planner said NONE
    await reword(world, plan_id, "We're hiring support workers in Sydney")
    assert await category(world, await world.request(plan_id)) == "EMPLOYMENT"


async def test_an_unsure_category_stops_and_asks_a_person(world: World) -> None:  # noqa: F811
    await world.sign()
    plan_id = await world.plan()
    await reword(world, plan_id, "A career in care starts with good rosters")
    with pytest.raises(ValueError, match="person"):
        await world.request(plan_id)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        launch_id = await launch.request(ctx, plan_id, 5000, "alice", "NONE")
    assert await category(world, launch_id) == "NONE"


async def test_wording_changed_after_the_request_blocks_the_launch(
    world: World,  # noqa: F811
) -> None:
    await world.sign()
    plan_id = await world.plan()
    launch_id = await world.request(plan_id)
    await reword(world, plan_id, "We are hiring now")
    await world.run()
    status, error = await world.status(launch_id)
    assert status == "blocked" and "category" in error
    assert not world.meta.objects


# --- 8: read-back compares everything we send ----------------------------------------------

QUESTION = {"key": "staff_count", "label": "How many staff?", "options": []}
SPECS: list[tuple[Kind, dict[str, Any]]] = [
    (Kind.LEAD_FORM, {"questions": [QUESTION], "privacy_url": "https://x/p",
                      "follow_up_url": "https://x/b", "consent_key": "ok",
                      "consent_text": "You may email me."}),
    (Kind.CAMPAIGN, {"objective": "leads", "daily_budget_minor": 5000,
                     "spend_cap_minor": 700_000, "special_ad_category": "NONE"}),
    (Kind.AD_SET, {"countries": ["AU"]}),
    (Kind.CREATIVE, {"primary_text": "Rosters", "headline": "Demo", "description": "See",
                     "image_key": "k", "image_hash": "abc"}),
    (Kind.AD, {"creative_id_of": "c"}),
]
OPT_OUT = {"enroll_status": "OPT_OUT"}


def as_meta_returns_it() -> dict[str, dict[str, Any]]:
    """What a faithful Meta reads back, in Meta's read-side names, by object id."""
    return {
        "1": {"id": "1", "name": "n0", "is_optimized_for_quality": True,
              "follow_up_action_url": "https://x/b", "privacy_policy_url": "https://x/p",
              "questions": [
                  {"type": "FULL_NAME", "key": "full_name", "id": "q1"},
                  {"type": "EMAIL", "key": "email", "id": "q2"},
                  {"type": "CUSTOM", "key": "staff_count", "label": "How many staff?"}],
              "legal_content": {
                  "privacy_policy": {"url": "https://x/p", "link_text": "Privacy policy"},
                  "custom_disclaimer": {
                      "title": "Contact consent", "body": {"text": "You may email me."},
                      "checkboxes": [{"text": "You may email me.", "key": "ok",
                                      "is_required": False, "is_checked_by_default": False}]}}},
        "2": {"id": "2", "name": "n1", "status": "PAUSED", "objective": "OUTCOME_LEADS",
              "buying_type": "AUCTION", "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
              "daily_budget": "5000", "spend_cap": "700000", "special_ad_categories": []},
        "3": {"id": "3", "name": "n2", "status": "PAUSED", "campaign_id": "2",
              "optimization_goal": "LEAD_GENERATION", "billing_event": "IMPRESSIONS",
              "destination_type": "ON_AD", "promoted_object": {"page_id": "77"},
              "targeting": {"geo_locations": {"countries": ["AU"],
                                              "location_types": ["home", "recent"]},
                            "age_min": 18, "age_max": 65,
                            "targeting_automation": {"advantage_audience": 1}}},
        "4": {"id": "4", "name": "n3",
              "object_story_spec": {"page_id": "77", "link_data": {
                  "message": "Rosters", "name": "Demo", "description": "See",
                  "image_hash": "abc", "link": "https://fb.me/",
                  "call_to_action": {"type": "SIGN_UP", "value": {"lead_gen_form_id": "1"}}}},
              "degrees_of_freedom_spec": {"creative_features_spec": {
                  f: OPT_OUT for f in ("add_text_overlay", "adapt_to_placement",
                                       "description_automation", "inline_comment",
                                       "product_extensions")}}},
        "5": {"id": "5", "name": "n4", "status": "PAUSED", "adset_id": "3",
              "creative": {"id": "4"}},
    }


async def read_back(replies: dict[str, dict[str, Any]]) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=replies[request.url.path.rsplit("/", 1)[1]])

    client = LiveMeta(Secret(FAKE), "77", httpx.MockTransport(answer))
    run = launch.Run(None, uuid4(), {"account_id": "act_1"}, client)  # type: ignore[arg-type]
    run.objects = [
        {"seq": i, "kind": kind.value, "name": f"n{i}", "spec": spec, "meta_id": str(i + 1)}
        for i, (kind, spec) in enumerate(SPECS)
    ]
    await run.verify()


async def test_a_faithful_read_back_passes() -> None:
    await read_back(as_meta_returns_it())


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("1.follow_up_action_url", "https://evil.example"),
        ("1.questions.2.label", "Something else?"),
        ("1.legal_content.custom_disclaimer.checkboxes.0.is_checked_by_default", True),
        ("2.bid_strategy", "COST_CAP"),
        ("2.spend_cap", None),
        ("3.targeting.age_min", 25),
        ("3.targeting.geo_locations.cities", [{"key": "1"}]),
        ("3.targeting.flexible_spec", [{}]),
        ("3.promoted_object.page_id", "88"),
        ("4.object_story_spec.link_data.message", "Guaranteed results"),
        ("4.object_story_spec.link_data.image_hash", "other"),
        ("4.degrees_of_freedom_spec.creative_features_spec.product_extensions",
         {"enroll_status": "OPT_IN"}),
        ("5.creative.id", "9"),
    ],
)
async def test_any_changed_field_stops_activation(path: str, value: Any) -> None:
    replies: Any = as_meta_returns_it()
    *steps, last = path.split(".")
    at = replies
    for step in steps:
        at = at[int(step) if isinstance(at, list) else step]
    if value is None:
        del at[last]
    else:
        at[last] = value
    with pytest.raises(launch.Mismatch):
        await read_back(replies)


# --- 9: spend spikes are the watchdog's job ------------------------------------------------


def history(ads: AdsWorld, today_spend: int, days: int = 4) -> None:
    for ago in range(1, days + 1):
        ads.spend("201", 1000, days_ago=ago)
    ads.spend("201", today_spend)


async def test_the_watchdog_pauses_a_campaign_spending_far_above_usual(ads: AdsWorld) -> None:
    await ads.sign()
    history(ads, 2001)  # caps are far away: only the pace is wrong
    assert await ads.guard() == ["spike_100"]
    assert ads.status() == "PAUSED"
    [(after,)] = await ads.rows("SELECT after FROM audit_log WHERE action = 'watchdog.paused'")
    assert after["paused"] == ["100"]


@pytest.mark.parametrize(("spent", "days"), [(2000, 4), (9000, 2)], ids=["within", "too-new"])
async def test_ordinary_or_unjudgeable_spend_is_left_alone(
    ads: AdsWorld, spent: int, days: int
) -> None:
    await ads.sign()
    history(ads, spent, days)
    assert await ads.guard() == []
    assert ads.status() == "ACTIVE"


# --- 10: the operator hears about it -------------------------------------------------------


def told(alerts: list[Any], word: str) -> bool:
    return any(word in m.subject.lower() for m in alerts)


@pytest.fixture
def mail_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    server = Server(*certificate(tmp_path))
    for name, value in {
        "EMAIL_MODE": "smtp", "EMAIL_FROM": "alerts@example.test", "SMTP_HOST": "localhost",
        "SMTP_PORT": str(server.server_address[1]), "SMTP_USER": "u", "SMTP_PASSWORD": "p",
        "OPERATOR_EMAIL": "ops@example.test",
    }.items():
        monkeypatch.setenv(name, value)
    server.trust = lambda: monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "cert.pem"))
    yield server
    server.shutdown()
    server.server_close()


async def test_an_alert_is_delivered_over_smtp(mail_server: Any) -> None:
    mail_server.trust()
    assert await alerts_module.operator("Write queue stopped", "details here") is True
    [message] = mail_server.messages
    assert "Subject: Write queue stopped" in message and "To: ops@example.test" in message
    assert "details here" in message and "Unsubscribe" not in message


async def test_no_password_goes_to_a_server_we_cannot_verify(mail_server: Any) -> None:
    assert await alerts_module.operator("x", "y") is False
    assert not mail_server.logins and not mail_server.messages


async def test_a_restricted_account_alerts(world: World, alerts: list[Any]) -> None:  # noqa: F811
    await world.sign()
    await world.launched()
    world.meta.restricted.add("act_1")
    await world.run()
    assert told(alerts, "restricted")


async def test_an_account_found_inactive_by_sync_alerts_once(
    ads: AdsWorld, alerts: list[Any]
) -> None:
    await ads.sync()
    ads.meta.info = AccountInfo(2, "AUD", "Australia/Sydney")
    await ads.sync()
    await ads.sync()
    assert len(alerts) == 1 and told(alerts, "not active")


async def test_a_stopped_write_queue_alerts(world: World, alerts: list[Any]) -> None:  # noqa: F811
    await world.sign()
    await world.launched()
    world.meta.faults = [Fault.RATE_LIMIT] * 3
    await world.run(3)
    assert told(alerts, "queue")


async def test_a_read_back_mismatch_alerts(
    world: World, alerts: list[Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await world.sign()
    await world.launched()
    monkeypatch.setattr(world.meta, "differences", lambda *_: ["name"])
    await world.run()
    assert told(alerts, "mismatch")


async def test_a_hand_edit_of_a_live_campaign_alerts(
    world: World, alerts: list[Any]  # noqa: F811
) -> None:
    await world.sign()
    await world.launched()
    await world.run()
    [campaign] = world.made(Kind.CAMPAIGN)
    world.account.things[campaign.id] = replace(
        world.account.things[campaign.id], daily_budget=9999
    )
    await sync.sync(world.sessions["app"], world.tenant)
    await reconcile.reconcile(world.sessions["app"], world.tenant)
    assert told(alerts, "mismatch")


@pytest.mark.parametrize("how", ["works", "fails"])
async def test_a_watchdog_stop_alerts(
    ads: AdsWorld, alerts: list[Any], monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    async def refused(*_: Any) -> None:
        raise httpx.HTTPError("no")

    if how == "fails":
        monkeypatch.setattr(ads.meta, "pause", refused)
    await ads.sign()
    history(ads, 5000)
    await ads.guard()
    assert told(alerts, "spike")
    assert told(alerts, "not paused") == (how == "fails")


# --- 11: preflight before launch and before every mode change ------------------------------


async def unknown(*_: Any) -> Any:
    raise httpx.ConnectTimeout("no answer")


BREAKS: dict[str, tuple[str, Any]] = {
    "token_and_permissions": ("permissions", {"ads_management"}),
    "asset_roles": ("account", {"user_tasks": ["ANALYZE"]}),
    "account_active": ("account", {"account_status": 2}),
    "payment_method": ("account", {"funding_source": None}),
    "restriction": ("account", {"disable_reason": 1}),
    "currency_timezone": ("account", {"timezone_name": ""}),
    "page_published": ("page", {"is_published": False}),
    "lead_terms": ("page", {"leadgen_tos_accepted": False}),
    "privacy_url": ("url", False),
    "test_lead": ("lead", None),
    "unknown": ("raise", "page_facts"),
}


async def break_it(world: World, monkeypatch: pytest.MonkeyPatch, check: str) -> str:  # noqa: F811
    what, how = BREAKS[check]
    if what == "lead":
        await world.sql("UPDATE messages SET status = 'queued'")
    elif what == "raise":
        monkeypatch.setattr(world.meta, how, unknown, raising=False)
        return "page_published"
    else:
        world.meta.broken = {what: how}  # type: ignore[attr-defined]
    return check


async def mode_of(world: World) -> str:  # noqa: F811
    [(mode,)] = await world.sql("SELECT mode FROM product_installs WHERE product_key = 'meta_ads'")
    return str(mode)


@pytest.mark.parametrize("check", BREAKS)
async def test_a_failed_or_unknown_check_blocks_the_launch(
    world: World, monkeypatch: pytest.MonkeyPatch, check: str  # noqa: F811
) -> None:
    await world.sign()
    launch_id = await world.launched()
    named = await break_it(world, monkeypatch, check)
    await world.run()
    status, error = await world.status(launch_id)
    assert status == "blocked" and f"preflight:{named}" in error
    assert world.meta.writes == 0


@pytest.mark.parametrize("check", BREAKS)
async def test_a_failed_or_unknown_check_blocks_a_mode_change(
    world: World, monkeypatch: pytest.MonkeyPatch, check: str  # noqa: F811
) -> None:
    named = await break_it(world, monkeypatch, check)
    with pytest.raises(ValueError, match=f"preflight:{named}"):
        await set_mode(world.sessions["admin"], world.sessions["app"], world.tenant, "supervised")
    assert await mode_of(world) == "autopilot"


@pytest.mark.parametrize(
    ("url", "replies", "works"),
    [
        ("https://93.184.216.34/p", [200], True),
        ("https://93.184.216.34/p", [404], False),
        ("http://93.184.216.34/p", [200], False),
        ("https://127.0.0.1/p", [200], False),
        ("https://169.254.169.254/latest", [200], False),
        ("https://93.184.216.34/p", ["https://10.0.0.1/admin", 200], False),
    ],
)
async def test_the_privacy_link_check_stays_outside_our_network(
    url: str, replies: list[Any], works: bool
) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        reply = replies.pop(0)
        if isinstance(reply, str):
            return httpx.Response(302, headers={"location": reply})
        return httpx.Response(reply)

    client = LiveMeta(Secret(FAKE), "77", httpx.MockTransport(answer))
    assert await client.url_works(url) is works
    assert set(asked) <= {"93.184.216.34"}


# --- warm-up, daily health check, rejected ads ---------------------------------------------


async def job(world: World, name: str) -> None:  # noqa: F811
    jobs = {j.name: j for j in discover()["meta_ads"].jobs()}
    await jobs[name].run(world.sessions["app"], world.tenant)


async def test_nothing_is_written_for_three_days_after_connecting(
    world: World,  # noqa: F811
) -> None:
    await world.sign()
    await world.sql("UPDATE connections SET created_at = now() - interval '2 days'")
    early = await world.launched()
    await world.run()
    status, error = await world.status(early)
    assert status == "blocked" and "account:warming_up" in error
    assert world.meta.writes == 0

    await world.sql("UPDATE connections SET created_at = now() - interval '73 hours'")
    later = await world.launched()
    await world.run()
    assert await world.status(later) == ("live", "")


async def test_the_daily_health_check_tells_the_operator(
    world: World, alerts: list[Any]  # noqa: F811
) -> None:
    await job(world, "health")
    assert alerts == []
    world.meta.broken = {"permissions": set(), "account": {"disable_reason": 1}}
    await job(world, "health")
    [message] = alerts
    assert "health" in message.subject.lower()
    assert "token_and_permissions" in message.body and "restriction" in message.body


def reject(world: World, ad_id: str) -> None:  # noqa: F811
    world.account.things[ad_id] = replace(
        world.account.things[ad_id], effective_status="DISAPPROVED"
    )


@pytest.fixture
def rewriter(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def ask(*args: Any) -> Any:
        _, _, purpose, _, data, schema = args
        asked.append(purpose)
        return schema(**{k: data["ad"][k] for k in ("primary_text", "headline")},
                      description="See how it works")

    monkeypatch.setattr(ai, "ask", ask)
    return asked


async def live(world: World, mode: str = "autopilot") -> None:  # noqa: F811
    await world.sign(mode=mode)
    await world.launched()
    await world.run()


async def test_a_rejected_ad_gets_one_fix_and_then_the_operator(
    world: World, alerts: list[Any], rewriter: list[str]  # noqa: F811
) -> None:
    await live(world)
    first = world.made(Kind.AD)[0].id
    reject(world, first)
    await job(world, "rejections")
    await job(world, "rejections")  # handled once
    [fixed] = [a for a in world.made(Kind.AD)[2:]]
    assert fixed.status is Status.ACTIVE and rewriter == ["ads.fix"] and alerts == []

    reject(world, fixed.id)
    await job(world, "rejections")
    await job(world, "rejections")
    assert len(world.made(Kind.AD)) == 3 and rewriter == ["ads.fix"]
    assert len(alerts) == 1 and "rejected" in alerts[0].subject.lower()


@pytest.mark.parametrize("why", ["shadow", "supervised", "kill_switch", "paused_by_hand"])
async def test_a_fix_never_writes_when_it_should_not(
    world: World, alerts: list[Any], rewriter: list[str], why: str  # noqa: F811
) -> None:
    await live(world, "supervised" if why == "supervised" else "autopilot")
    if why == "shadow":
        await set_mode(world.sessions["admin"], world.sessions["app"], world.tenant, "shadow")
    elif why == "supervised":
        pass  # a person approved the old words, not the new ones
    elif why == "kill_switch":
        await world.sql(
            "INSERT INTO kill_switches (tenant_id, scope, by_operator, active, reason, set_by) "
            "VALUES (:t, 'tenant', false, true, 'r', 'a')"
        )
    else:
        [campaign] = world.made(Kind.CAMPAIGN)
        await world.meta.set_status(campaign.id, Status.PAUSED)
    writes = world.meta.writes
    reject(world, world.made(Kind.AD)[0].id)
    await job(world, "rejections")
    assert world.meta.writes == writes
    assert len(alerts) == (0 if why == "paused_by_hand" else 1)
    reason = {"shadow": "mode:shadow", "supervised": "mode:approval_required"}.get(why, why)
    assert why == "paused_by_hand" or reason in alerts[0].body
