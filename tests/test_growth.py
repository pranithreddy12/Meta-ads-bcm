"""Growth Brain, steps 1 and 2: the data the diagnosis needs, and how often it is right."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from core import brain
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.vault import Secret
from products.meta_ads import funnel
from products.meta_ads.meta.account import FORM_LEADS, Insight, LiveAccount, Totals, counted
from products.meta_ads.sync import HISTORY_DAYS
from simulator import score
from simulator.funnel import CASES, Account, account
from tests.test_ads import SYDNEY, World, today, world  # noqa: F401 - fixture
from tests.test_api import auth, client, make_tenant  # noqa: F401 - fixture

LIMITS = funnel.load_limits()


# ---- the diagnosis ----


def test_known_faults_are_found() -> None:
    """Floors a little under what `python -m simulator.score` measures, so a change that makes
    the diagnosis worse is noticed. The measured numbers are in docs/DECISIONS.md."""
    found, _, _ = score.score(range(25))
    floors = {"tired_creative": 0.8, "broken_tracking": 0.8, "too_little_data": 0.9,
              "wrong_audience": 0.7, "weak_offer": 0.5, "bad_form": 0.45,
              "slow_follow_up": 0.45, "seasonal_dip": 0.4}
    assert {c: score.right(found, c) for c, least in floors.items()
            if score.right(found, c) < least} == {}
    alarms = 25 - found["healthy"]["none"] - found["healthy"]["not_enough_data"]
    assert alarms <= 3


def test_nobody_out_of_twelve_is_not_proof() -> None:
    assert funnel._errors((0, 12), 0.17) < 2  # it happens one time in ten by luck
    assert funnel._errors((0, 60), 0.17) > LIMITS.certainty


def test_an_empty_account_has_not_enough_data() -> None:
    got = funnel.diagnose(date(2027, 1, 1), [], [], date(2026, 12, 31), LIMITS)
    assert got.cause == "not_enough_data" and set(got.not_judged) == set(LIMITS.steps)


def test_leads_from_before_we_were_connected_are_not_missing() -> None:
    now = date(2027, 1, 30)
    days = [funnel.Day(now - timedelta(days=i), 9000, 4000, 40, 4) for i in range(60)]
    assert funnel.diagnose(now, days, [], now, LIMITS).cause != "tracking"
    assert funnel.diagnose(now, days, [], now - timedelta(days=50), LIMITS).cause == "tracking"


# ---- from Meta and the CRM to the diagnosis ----


async def load(world: World) -> tuple[list[funnel.Day], list[funnel.Lead], date]:
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        return await funnel.load(
            TenantContext(world.tenant, session), today(), "Australia/Sydney"
        )


async def pour(world: World, a: Account) -> timedelta:
    """Put a simulated account in as Meta and the client would write it."""
    shift = today() - a.today
    # In UTC, so that adding hours is right across a change of clocks.
    noon = {
        x: datetime.combine(x + shift, time(12), SYDNEY).astimezone(UTC)
        for x in {y.date for y in a.leads}
    }
    for d in a.days:
        actions = [
            {"action_type": "link_click", "value": str(d.clicks)},
            {"action_type": "lead", "value": str(d.leads)},
            {"action_type": "onsite_conversion.lead_grouped", "value": str(d.leads)},
        ]
        world.meta.rows.append(
            Insight("202", "100", d.date + shift, d.spend, d.impressions, actions=actions)
        )
    async with world.sessions["admin"]() as session, session.begin():
        await session.execute(
            text("UPDATE connections SET created_at = now() - interval '149 days'")
        )
        who = await session.scalar(
            text("INSERT INTO contacts (tenant_id, email) VALUES (:t, 'x@x.test') RETURNING id"),
            {"t": world.tenant},
        )
        made_leads, made_stages = [], []
        for i, x in enumerate(a.leads):
            made, lead = noon[x.date], uuid4()
            made_leads.append(
                {"id": lead, "t": world.tenant, "c": who, "e": str(i), "at": made}
            )
            steps: list[tuple[str, str, float, str | None]] = [
                ("new", "system", 0, None),
                ("contacted", "followup", 0.01, None),  # the automatic email is not a person
            ]
            if x.hours_to_person is not None:
                h = x.hours_to_person
                steps += [("contacted", "alice", h, None)]
                steps += [(s, "alice", h + 1, None) for s in ("qualified", "booked", "won")
                          if getattr(x, s)]
                steps += [("lost", "alice", h + 2, x.lost_reason)] if x.lost_reason else []
            made_stages += [
                {"t": world.tenant, "l": lead, "s": stage, "by": by,
                 "at": made + timedelta(hours=hours), "r": reason}
                for stage, by, hours, reason in steps
            ]  # fmt: skip
        if made_leads:
            await session.execute(
                text(
                    "INSERT INTO leads (id, tenant_id, contact_id, source, external_lead_id, "
                    "answers, created_at) VALUES (:id, :t, :c, 'meta', :e, '{}', :at)"
                ),
                made_leads,
            )
            await session.execute(
                text(
                    "INSERT INTO lead_stages (tenant_id, lead_id, stage, set_by, created_at, "
                    "reason) VALUES (:t, :l, :s, :by, :at, :r)"
                ),
                made_stages,
            )
    await world.sync()
    return shift


async def test_the_database_gives_back_the_same_account(world: World) -> None:
    a = account("slow_follow_up", 54)  # a small one
    shift = await pour(world, a)
    days, leads, connected = await load(world)

    def day_key(d: funnel.Day, moved: timedelta) -> tuple[Any, ...]:
        return d.date + moved, d.spend, d.impressions, d.clicks, d.leads

    kept = [d for d in a.days if (a.today - d.date).days <= HISTORY_DAYS]
    assert [day_key(d, timedelta(0)) for d in days] == [day_key(d, shift) for d in kept]

    def lead_key(x: funnel.Lead, moved: timedelta) -> tuple[Any, ...]:
        hours = None if x.hours_to_person is None else round(x.hours_to_person, 2)
        return (str(x.date + moved), hours or 0, x.qualified, x.booked, x.won, x.lost_reason or "")

    assert sorted(lead_key(x, timedelta(0)) for x in leads) == sorted(
        lead_key(x, shift) for x in a.leads
    )
    assert funnel.diagnose(today(), days, leads, connected, LIMITS).cause == CASES[a.case]


async def test_how_often_people_see_an_ad_is_kept_by_day(world: World) -> None:
    for ago in range(7):
        world.spend("202", 100, days_ago=ago)  # 1,000 views a day
    world.spend("201", 100, days_ago=3)  # no reach today, so left out of the figure
    world.meta.reached = {"202": (2000, 5)}
    await world.sync()
    days, _, _ = await load(world)
    assert days[-1].frequency == 3.5 and days[-2].frequency is None


async def test_the_year_before_is_read_once_and_never_blocks_the_daily_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, asked = world.meta.account_spend, []
    fail = True

    async def spy(token: Any, account_id: str, since: date, until: date, currency: str) -> Any:
        asked.append((until - since).days)
        if fail and asked[-1] > 100:
            raise httpx.HTTPError("too much data")
        return await real(token, account_id, since, until, currency)

    monkeypatch.setattr(world.meta, "account_spend", spy)
    world.spend("202", 500, days_ago=300)
    world.spend("202", 700)
    await world.sync()
    assert await world.rows("SELECT read_failed, history_read FROM ad_accounts") == [
        (False, False)
    ]
    fail = False
    await world.sync()
    await world.sync()
    assert len([d for d in asked if d > 100]) == 2  # refused, read, and not asked for again
    assert await world.rows("SELECT spend FROM account_spend ORDER BY date") == [(500,), (700,)]


def test_overlapping_lead_counts_are_not_added_up() -> None:
    both = [
        {"action_type": "lead", "value": "9"},
        {"action_type": "onsite_conversion.lead_grouped", "value": "7"},
    ]
    assert counted(both, FORM_LEADS) == 7
    assert counted([], FORM_LEADS) == 0


async def test_live_account_totals() -> None:
    row = {
        "date_start": "2026-01-02", "spend": "12.34", "impressions": "900",
        "actions": [{"action_type": "link_click", "value": "8"}],
    }
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [row]})

    day = date(2026, 1, 2)
    got = await LiveAccount(httpx.MockTransport(respond)).account_spend(
        Secret("t"), "act_1", day, day, "AUD"
    )
    assert got == {day: Totals(1234, 900, 8, 0)} and seen[0].method == "GET"


# ---- what only the client knows ----


async def test_lost_reasons_and_sale_values(
    client: AsyncClient, sessions: dict[str, Sessions]
) -> None:
    tenant = await make_tenant(client, "alice", "A")
    async with sessions["admin"]() as session, session.begin():
        lead = await session.scalar(
            text(
                "WITH c AS (INSERT INTO contacts (tenant_id) VALUES (:t) RETURNING id) "
                "INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers) "
                "SELECT :t, id, 'meta', '1', '{}' FROM c RETURNING id"
            ),
            {"t": UUID(tenant)},
        )
    url = f"/tenants/{tenant}/leads/{lead}/stage"
    for body, code in (
        ({"stage": "lost", "reason": "price"}, 204),
        ({"stage": "won", "value_minor": 120_000}, 204),
        ({"stage": "won"}, 204),  # neither is ever required
        ({"stage": "lost", "reason": "made up"}, 422),
        ({"stage": "booked", "reason": "price"}, 422),
        ({"stage": "lost", "value_minor": 5}, 422),
    ):
        assert (await client.post(url, json=body, headers=auth("alice"))).status_code == code
    async with sessions["admin"]() as session:
        rows = await session.execute(
            text("SELECT stage, reason, value_minor FROM lead_stages ORDER BY created_at")
        )
        assert [tuple(r) for r in rows] == [
            ("lost", "price", None), ("won", None, 120_000), ("won", None, None)
        ]


async def test_business_numbers_are_checked_and_never_reach_the_ad_writer(
    client: AsyncClient, sessions: dict[str, Sessions]
) -> None:
    tenant = await make_tenant(client, "alice", "A")
    url = f"/tenants/{tenant}/brain/facts"
    good = {"price_minor": 50_000, "margin_pct": 40}
    for value, code in ((good, 204), ({"margin_pct": 140}, 422), ({"made_up": 1}, 422), ("x", 422)):
        reply = await client.put(f"{url}/economics", json={"value": value}, headers=auth("alice"))
        assert reply.status_code == code, reply.text
    await client.put(f"{url}/offer", json={"value": "demo"}, headers=auth("alice"))
    async with tenant_session(sessions["app"], UUID(tenant)) as session:
        ctx = TenantContext(UUID(tenant), session)
        assert await brain.confirmed_facts(ctx) == {"offer": "demo"}
        known = await brain.economics(ctx)
    assert (known.price_minor, known.margin_pct, known.close_rate_pct) == (50_000, 40, None)

