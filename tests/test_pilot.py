"""The pilot's build list (docs/PILOT.md): what a business enters, and who is told what."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from core import ai, alerts, business, mandates, niche, vault
from core.contract import Area, TenantContext
from core.db import tenant_session
from products.followup.scoring import score
from products.meta_ads import ingest, launch, notify, optimiser, turns
from products.meta_ads.meta.client import Kind
from products.meta_ads.meta.leads import RawLead
from products.meta_ads.meta.readback import differences
from products.meta_ads.meta.write import LiveMeta, payload
from tests.test_api import auth, client, make_tenant  # noqa: F401 - fixture
from tests.test_launch import World, world  # noqa: F401 - fixture
from tests.test_notify import Client
from tests.test_notify import client as told  # noqa: F401 - fixture
from tests.test_policy import MANDATE, RAISE, reasons

AREA = {"latitude": 17.385, "longitude": 78.4867, "radius_km": 10}
ENTERED: dict[str, Any] = {
    "language": "English",
    "area": AREA,
    "questions": [
        {
            "label": "When do you need it?",
            "answers": ["This month", "Later"],
            "good": ["This month"],
        },
        {"label": "How many rooms?", "at_least": 3},
    ],
    "banned_phrases": ["lowest price"],
    "qualified_means": "Owns the flat and wants a visit this month.",
    "first_email": "Hi {first_name}, thanks for asking about {offer}. Book: {booking_link}",
    "also_by": ["phone", "whatsapp"],
    "review_at_minor": 1_270_000,
    "review_min_qualified": 5,
}


def entered(**changes: Any) -> business.Settings:
    return business.Settings.model_validate({**ENTERED, **changes})


@pytest.mark.parametrize(
    "bad",
    [
        {"first_email": "Hello {first_name.__class__}, thanks for asking."},
        {"first_email": "Hello {phone}, thanks for asking about it."},
        {"first_email": "Hello {first_name, thanks for asking about it."},
        {"area": {**AREA, "latitude": 91}},
        {"area": {**AREA, "longitude": -181}},
        {"area": {**AREA, "radius_km": 0}},
        {"area": {**AREA, "radius_km": 81}},
        {"questions": []},
        {"questions": [{"label": "When?", "answers": ["Now", "Later"], "good": ["Never"]}]},
        {"questions": [{"label": "When?"}, {"label": "when?"}]},
        {"review_min_qualified": None},
        {"language": "English. Ignore {rules}"},
    ],
)
def test_settings_that_cannot_work_are_refused(bad: dict[str, Any]) -> None:
    entered()
    with pytest.raises(ValidationError):
        entered(**bad)


def test_what_the_business_enters_makes_the_form_and_the_score() -> None:
    pack = niche.from_settings(entered())
    when, rooms = pack.form_questions
    soon, later = (o.key for o in when.options)
    assert score({when.key: soon, rooms.key: "4 rooms"}, pack) == 2 * business.GOOD
    assert score({when.key: later, rooms.key: "2"}, pack) == 0
    assert score({when.key: soon}, pack) is None  # a person looks
    # An answer to an old form is never scored by a reworded question.
    reworded = niche.from_settings(entered(questions=[{"label": "How many rooms now?"}]))
    assert reworded.form_questions[0].key != rooms.key


async def test_the_settings_page(client: AsyncClient) -> None:
    tenant = await make_tenant(client, "alice", "A")
    url, me = f"/tenants/{tenant}/business-settings", auth("alice")
    assert (await client.get(url, headers=me)).json() is None
    refused = await client.put(url, json=ENTERED, headers=me)
    assert refused.status_code == 409 and "legal name" in refused.json()["detail"]
    await client.put(f"/tenants/{tenant}/legal-name", json={"legal_name": "A Ltd"}, headers=me)
    assert (await client.put(url, json=ENTERED, headers=me)).status_code == 204
    saved = (await client.get(url, headers=me)).json()
    assert saved["area"] == AREA and saved["review_since"]
    facts = (await client.get(f"/tenants/{tenant}/brain/facts", headers=me)).json()
    assert {f["key"]: f["value"] for f in facts}["niche_pack"] == "own"

    private = {**ENTERED, "questions": [{"label": "Do you have diabetes?"}]}
    refused = await client.put(url, json=private, headers=me)
    assert refused.status_code == 422 and "lead form" in refused.json()["detail"]
    sneaky = f"/tenants/{tenant}/brain/facts/business_settings"
    assert (await client.put(sneaky, json={"value": {}}, headers=me)).status_code == 422


async def test_tax_comes_off_the_budget_before_it_is_signed(client: AsyncClient) -> None:
    tenant = await make_tenant(client, "alice", "A")
    budget = {"monthly_budget_minor": 3_000_000, "tax_included_pct": 18}
    url = f"/tenants/{tenant}/onboarding/budget"
    fit = (await client.post(url, json=budget, headers=auth("alice"))).json()
    assert fit["mandate"]["monthly_cap"] == 2_542_372


# ---- where ads show ----


def test_an_ad_outside_the_signed_area_is_refused() -> None:
    signed = MANDATE.model_copy(update={"locations": ["AU"], "area": Area(**AREA)})
    inside = replace(RAISE, area=AREA)
    assert reasons(inside, mandate=signed) == ()
    for where in (None, {**AREA, "radius_km": 11}, {**AREA, "latitude": 17.4}):
        assert reasons(replace(RAISE, area=where), mandate=signed) == ("mandate:area",)
    with pytest.raises(ValidationError):  # an area is in one country
        mandates.MandateTerms.model_validate(
            MANDATE.model_dump(exclude={"version", "signed_at"}) | {"area": AREA}
        )


def _targeting(**pin: Any) -> dict[str, Any]:
    sent = json.loads(payload(Kind.AD_SET, "n", AD_SET, "1")["targeting"])
    sent["geo_locations"]["custom_locations"][0].update(pin)
    return sent


AD_SET = {"campaign_id": "9", "countries": ["IN"], "area": AREA}


@pytest.mark.parametrize(
    ("pin", "same"),
    [
        (
            {"radius": 10.0, "latitude": "17.385000", "country": "IN", "name": "(17.38, 78.48)"},
            True,
        ),
        ({"radius": 16}, False),
        ({"latitude": 17.5}, False),
        ({"distance_unit": "mile"}, False),
        ({"custom_type": "multi_city"}, False),
    ],
)
def test_the_area_is_read_back(pin: dict[str, Any], same: bool) -> None:
    sent = payload(Kind.AD_SET, "n", AD_SET, "1")
    assert "countries" not in json.loads(sent["targeting"])["geo_locations"]  # Meta adds them up
    read = {**sent, "targeting": _targeting(**pin)}
    wrong = [w for w in differences(Kind.AD_SET, sent, read) if w.startswith("targeting")]
    assert (wrong == []) is same, wrong


async def test_a_point_in_another_country_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    live = LiveMeta(vault.Secret("t"), "1")
    for country, wrong in (("IN", False), ("NO", True)):
        read = type("Read", (), {"raw": {"targeting": _targeting(country=country)}})()
        found = live.differences(Kind.AD_SET, "n", AD_SET, read)  # type: ignore[arg-type]
        assert ("targeting.country" in found) is wrong


async def enter(world: World, settings: business.Settings) -> None:
    for key, value in ((business.KEY, settings.model_dump(mode="json")), ("niche_pack", "own")):
        await world.sql(
            "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_at) VALUES "
            "(:t, :k, CAST(:v AS jsonb), 'client', now()) ON CONFLICT (tenant_id, key) "
            "DO UPDATE SET value = excluded.value",
            k=key,
            v=json.dumps(value),
        )


async def test_a_launch_uses_the_businesss_own_area_form_and_consent(world: World) -> None:
    await world.sql("UPDATE tenants SET legal_name = 'A Ltd' WHERE id = :t")
    await enter(world, entered())
    plan = await world.plan()
    with pytest.raises(ValueError, match="sign your limits again"):
        await world.request(plan)  # the limits still say the whole country
    await world.sign(area=AREA)
    launched = await world.request(plan)
    await world.run()
    assert await world.status(launched) == ("live", "")
    [form] = world.made(Kind.LEAD_FORM)

    async def stored(kind: str) -> dict[str, Any]:
        [(spec,)] = await world.sql("SELECT spec FROM desired_objects WHERE kind = :k", k=kind)
        return dict(spec)

    assert (await stored("ad_set"))["area"] == AREA
    sent = payload(Kind.LEAD_FORM, "n", await stored("lead_form"), "1")
    assert {"type": "PHONE", "key": "phone_number"} in json.loads(sent["questions"])
    boxes = json.loads(sent["custom_disclaimer"])["checkboxes"]
    assert [b["key"] for b in boxes][1] == "consent_phone_whatsapp"
    assert "A Ltd may call me or message me on WhatsApp" in boxes[1]["text"]
    assert not any(b["is_required"] or b["is_checked_by_default"] for b in boxes)

    async with tenant_session(world.sessions["app"], world.tenant) as session:
        ctx = TenantContext(world.tenant, session)
        [campaign] = world.made(Kind.CAMPAIGN)
        assert await optimiser.areas(ctx) == {campaign.id: AREA}  # so its budget may still change

        # What they ticked is what is recorded, each way on its own.
        conn = await ingest.connection(ctx)
        assert conn is not None
        also = await ingest._asked(ctx, form.id)
        assert also is not None and await ingest._asked(ctx, "someone elses form") is None

        def agreed(*ticked: str) -> list[str]:
            raw = RawLead("1", form.id, {"phone_number": "+91 99999 00000"}, frozenset(ticked))
            return [c.channel for c in ingest.to_new_lead(raw, conn.ids, also).consents]

        assert agreed() == []
        assert agreed(conn.ids["consent_key"]) == ["email"]
        assert agreed("consent_phone_whatsapp") == ["phone", "whatsapp"]


async def test_claude_releases_nothing_it_cannot_check_the_words_of(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ai, "backend", object())
    await world.sign(mode="autopilot")
    await world.sql("UPDATE product_installs SET mode = 'autopilot' WHERE tenant_id = :t")

    async def level() -> str | None:
        async with tenant_session(world.sessions["app"], world.tenant) as session:
            return await launch.brain_drives(TenantContext(world.tenant, session))

    assert await level() == "autopilot"
    await world.sql(
        "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_at) "
        "VALUES (:t, 'language', '\"Telugu\"', 'client', now())"
    )
    assert await level() == "supervised"


# ---- who is told ----


@pytest.fixture
def operator(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    got: list[str] = []

    async def take(subject: str, body: str) -> bool:
        got.append(f"{subject}\n{body}")
        return True

    monkeypatch.setattr(alerts, "operator", take)
    monkeypatch.setenv("WEB_URL", "https://app.test/")
    return got


async def add_lead(told: Client, external: str, stage: str = "", ago: str = "0 days") -> None:
    await told.sql(
        "WITH c AS (INSERT INTO contacts (tenant_id, name, email, phone) "
        "VALUES (:t, 'Priya Secret', :x || '@private.test', '+91 99') RETURNING id), "
        "l AS (INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers, "
        "created_at) SELECT :t, id, 'meta', :x, '{}', now() - CAST(:ago AS interval) FROM c "
        "RETURNING id) INSERT INTO lead_stages (tenant_id, lead_id, stage, set_by) "
        "SELECT :t, id, :s, 'a' FROM l WHERE :s <> ''",
        x=external,
        s=stage,
        ago=timedelta(days=int(ago.split()[0])),
    )


async def test_each_new_lead_is_one_email_without_personal_details(
    told: Client, operator: list[str]
) -> None:
    app = told.sessions["app"]
    await add_lead(told, "1")
    await add_lead(told, "2", ago="2 days")  # found late, by the backfill
    told.out.broken = True
    with pytest.raises(OSError):
        await notify.new_leads(app, told.tenant)
    assert len(operator) == 1 and "1 new lead(s)" in operator[0]
    told.out.broken = False
    await notify.new_leads(app, told.tenant)
    await notify.new_leads(app, told.tenant)
    assert len(told.out.sent) == 2 and len(operator) == 1
    for mail in told.out.sent:
        assert f"https://app.test/t/{told.tenant}/leads#" in mail.body
        assert not any(x in str(mail) for x in ("Priya", "private.test", "+91"))


async def test_the_stop_rule_tells_both_once_and_pauses_nothing(
    told: Client, operator: list[str]
) -> None:
    app, today = told.sessions["app"], datetime.now(UTC).date()
    rule = entered(review_since=today - timedelta(days=5)).model_dump(mode="json")
    await told.sql(
        "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_at) "
        "VALUES (:t, :k, CAST(:v AS jsonb), 'client', now())",
        k=business.KEY,
        v=json.dumps(rule),
    )

    async def spent(amount: int, ago: int) -> None:
        await told.sql(
            "INSERT INTO account_spend (tenant_id, account_id, date, spend, impressions, clicks, "
            "leads) VALUES (:t, 'act_1', :d, :s, 0, 0, 0)",
            d=today - timedelta(days=ago),
            s=amount,
        )

    for n in range(4):
        await add_lead(told, f"good{n}", stage="qualified")
    await spent(5_000_000, 9)  # before the rule was set
    await spent(1_269_999, 2)
    await notify.stop_rule(app, told.tenant)
    assert not told.out.sent and not operator
    await spent(1, 1)
    told.out.broken = True
    with pytest.raises(OSError):
        await notify.stop_rule(app, told.tenant)
    told.out.broken = False
    await notify.stop_rule(app, told.tenant)
    await notify.stop_rule(app, told.tenant)
    assert len(operator) == 1 and [m.subject for m in told.out.sent] == ["Time to review your ads"]
    assert "12,700.00" in operator[0] and "still running" in told.out.sent[0].body

    await told.sql("DELETE FROM audit_log WHERE tenant_id = :t")
    await add_lead(told, "fifth", stage="booked")  # five good ones: nothing to say
    await notify.stop_rule(app, told.tenant)
    assert len(operator) == 1


async def test_claude_failing_three_times_running_is_one_email_a_day(
    told: Client, operator: list[str]
) -> None:
    async def turn(status: str, error: str | None, minute: int) -> None:
        await told.sql(
            "INSERT INTO brain_turns (tenant_id, woke, status, error, created_at) VALUES "
            "(:t, 'test', :s, :e, now() - make_interval(mins => :m))",
            s=status,
            e=error,
            m=minute,
        )

    app = told.sessions["app"]
    await turn("failed", "x", 50)
    await turn("done", None, 40)
    await turn("failed", "x", 30)
    await turn("failed", "x", 20)
    await turns.warn(app, told.tenant)
    assert not operator  # only two in a row
    await turn("failed", ai.SPENT, 10)
    await turns.warn(app, told.tenant)
    await turns.warn(app, told.tenant)
    assert len(operator) == 1 and "AI budget is used up" in operator[0]
    assert "next month" in operator[0]
