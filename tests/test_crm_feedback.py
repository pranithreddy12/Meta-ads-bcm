"""Phase 7: every CRM stage of a Meta lead goes back to Meta, against the simulator."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

import json
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs
from uuid import UUID

import httpx
import pytest

from core import crm, killswitch
from core.contract import TenantContext
from core.db import tenant_session
from core.events import dispatch_pending
from core.registry import discover
from core.vault import Secret
from products.meta_ads import crm_feedback, sync
from products.meta_ads.meta.write import LiveMeta
from tests.test_audit import alerts  # noqa: F401 - fixture
from tests.test_launch import World, world  # noqa: F401 - fixture

LEAD = "1234567890123456"


@pytest.fixture
async def crm_world(world: World) -> World:
    await world.sql(
        "UPDATE connections SET external_ids = external_ids || '{\"dataset_id\": \"555\"}'"
    )
    await world.sql("UPDATE product_installs SET mode = 'supervised' WHERE tenant_id = :t")
    await sync.sync(world.sessions["app"], world.tenant)  # as the 3 hourly job would have
    return world


async def add(world: World, external_id: str = LEAD, source: str = "meta") -> UUID:
    lead = crm.NewLead(source, external_id, "Sam", "sam@example.test", "0400", {}, None)
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        added = await crm.add_lead(TenantContext(world.tenant, session), lead)
    assert added
    return added


async def stage(world: World, lead: UUID, name: str) -> None:
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        await crm.set_stage(TenantContext(world.tenant, session), lead, name, "alice")


async def work(world: World) -> None:
    relay, app = world.sessions["relay"], world.sessions["app"]
    await dispatch_pending(relay, app, {"meta_ads": discover()["meta_ads"]})
    await crm_feedback.run(app, world.tenant)


async def queued(world: World) -> list[tuple[Any, ...]]:
    return await world.sql(
        "SELECT stage, status FROM crm_events WHERE tenant_id = :t ORDER BY event_time"
    )


async def test_every_stage_is_sent_once_with_the_lead_id_only(crm_world: World) -> None:
    lead = await add(crm_world)
    await work(crm_world)
    for name in ("contacted", "qualified", "contacted"):  # going back is not a new event
        await stage(crm_world, lead, name)
    await work(crm_world)
    await work(crm_world)
    sent = crm_world.meta.events
    assert [(d, e["event_name"]) for d, e in sent] == [
        ("555", "new"), ("555", "contacted"), ("555", "qualified"),
    ]
    first = sent[0][1]
    assert first["user_data"] == {"lead_id": int(LEAD)}  # no email, name or phone
    assert first["action_source"] == "system_generated"
    assert first["custom_data"] == {"event_source": "crm", "lead_event_source": "Autopilot CRM"}
    assert first["event_time"] > 1_700_000_000 and first["event_id"]
    assert [s for _, s in await queued(crm_world)] == ["sent"] * 3


async def test_only_meta_leads_go_to_meta(crm_world: World) -> None:
    await add(crm_world, "abc", source="website")
    await work(crm_world)
    assert await queued(crm_world) == [] and crm_world.meta.events == []


async def test_nothing_is_sent_without_a_dataset(world: World, alerts: list[Any]) -> None:
    await add(world)
    await world.sql("UPDATE crm_events SET event_time = now() - interval '9 days'")
    await work(world)
    assert await queued(world) == [("new", "pending")] and not alerts


@pytest.mark.parametrize("why", ["writes_off", "kill_switch", "warm_up", "restricted", "shadow"])
async def test_events_wait_while_we_may_not_write(
    crm_world: World, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "writes_off":
        monkeypatch.setenv("META_LIVE_READ", "1")
        monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    elif why == "kill_switch":
        async with tenant_session(crm_world.sessions["app"], crm_world.tenant) as session:
            await killswitch.engage(TenantContext(crm_world.tenant, session), "alice", "stop")
    elif why == "shadow":
        await crm_world.sql("UPDATE product_installs SET mode = 'shadow' WHERE tenant_id = :t")
    elif why == "warm_up":
        await crm_world.sql("UPDATE connections SET created_at = now()")
    else:
        await crm_world.sql("UPDATE ad_accounts SET status = 2 WHERE tenant_id = :t")
    await add(crm_world)
    await work(crm_world)
    assert crm_world.meta.events == [] and await queued(crm_world) == [("new", "pending")]


async def test_an_event_older_than_seven_days_is_dropped_and_said(
    crm_world: World, alerts: list[Any]
) -> None:
    await add(crm_world)
    await work(crm_world)
    lead = await add(crm_world, "2234567890123456")
    await stage(crm_world, lead, "qualified")
    await dispatch_pending(
        crm_world.sessions["relay"], crm_world.sessions["app"], {"meta_ads": discover()["meta_ads"]}
    )
    await crm_world.sql(
        "UPDATE crm_events SET event_time = now() - interval '8 days' "
        "WHERE stage = 'new' AND status = 'pending'"
    )
    await work(crm_world)
    assert [e["event_name"] for _, e in crm_world.meta.events] == ["new", "qualified"]
    assert ("new", "expired") in await queued(crm_world)
    assert len(alerts) == 1


async def test_one_refused_event_does_not_block_the_rest(
    crm_world: World, alerts: list[Any]
) -> None:
    await add(crm_world, "1111111111111111")  # Meta does not know this lead
    await add(crm_world)
    crm_world.meta.unknown_leads = {1111111111111111}
    await work(crm_world)
    await work(crm_world)
    assert [e["user_data"]["lead_id"] for _, e in crm_world.meta.events] == [int(LEAD)]
    assert sorted(s for _, s in await queued(crm_world)) == ["pending", "sent"]
    assert len(alerts) == 1  # once a day, not once a run


@pytest.mark.parametrize("unknown", [1, 60])
async def test_finding_refused_events_takes_few_calls(
    crm_world: World, monkeypatch: pytest.MonkeyPatch, alerts: list[Any], unknown: int
) -> None:
    ids = [3_000_000_000_000_000 + n for n in range(60)]
    for lead_id in ids:
        await add(crm_world, str(lead_id))
    crm_world.meta.unknown_leads = set(ids[:unknown])
    calls: list[int] = []
    send = crm_world.meta.send_events

    async def counted(*args: Any) -> None:
        calls.append(len(args[1]))
        await send(*args)

    monkeypatch.setattr(crm_world.meta, "send_events", counted)
    await work(crm_world)
    assert len(calls) <= crm_feedback.MAX_CALLS
    assert len(crm_world.meta.events) == 60 - unknown


async def test_the_live_call_posts_to_the_dataset(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"events_received": 1})

    client = LiveMeta(Secret("t"), "77", httpx.MockTransport(answer))
    await client.send_events("555", [{"event_name": "new"}], "TEST123")
    assert seen[0].url.path.endswith("/555/events") and "t" not in seen[0].url.query.decode()
    body = parse_qs(seen[0].content.decode())
    assert json.loads(body["data"][0]) == [{"event_name": "new"}]
    assert body["test_event_code"] == ["TEST123"]


async def test_you_are_told_once_when_an_account_qualifies(
    crm_world: World, alerts: list[Any]
) -> None:
    async def leads(prefix: str, count: int, age: int) -> None:
        await crm_world.sql(
            "WITH c AS (INSERT INTO contacts (tenant_id, name) VALUES (:t, 'x') RETURNING id) "
            "INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers, "
            "created_at) SELECT :t, c.id, 'meta', CAST(:p AS text) || n, CAST('{}' AS jsonb), "
            "now() - make_interval(days => :age) FROM c, generate_series(1, :n) n",
            p=prefix, n=count, age=age,
        )

    await leads("new", 248, 5)
    await leads("old", 100, 40)
    await crm_world.sql(
        "INSERT INTO lead_stages (tenant_id, lead_id, stage, set_by, created_at) "
        "SELECT tenant_id, id, 'qualified', 'a', created_at + interval '2 days' FROM leads "
        "WHERE external_lead_id IN ('old1', 'old2')"
    )
    await work(crm_world)
    assert not alerts  # 249 leads in 30 days, plus the fixture's one, is not yet 250...
    await leads("more", 1, 1)
    await work(crm_world)
    await work(crm_world)
    assert len(alerts) == 1 and "Conversion Leads" in str(alerts[0])


async def test_many_refused_events_do_not_hold_back_the_good_ones(
    crm_world: World, monkeypatch: pytest.MonkeyPatch, alerts: list[Any]
) -> None:
    ids = [3_000_000_000_000_000 + n for n in range(200)]
    for lead_id in ids:
        await add(crm_world, str(lead_id))
    crm_world.meta.unknown_leads = set(ids[::5])
    monkeypatch.setattr(crm_feedback.asyncio, "sleep", AsyncMock())
    for _ in range(3):  # the relay hands over 100 at a time
        await work(crm_world)
    assert len(crm_world.meta.events) == 160


async def test_events_refused_before_do_not_delay_new_ones(
    crm_world: World, monkeypatch: pytest.MonkeyPatch, alerts: list[Any]
) -> None:
    old = [4_000_000_000_000_000 + n for n in range(60)]
    for lead_id in old:
        await add(crm_world, str(lead_id))
    crm_world.meta.unknown_leads = set(old)
    monkeypatch.setattr(crm_feedback.asyncio, "sleep", AsyncMock())
    await work(crm_world)  # all refused: gives up after MAX_CALLS
    await work(crm_world)
    for n in range(3):
        await add(crm_world, str(5_000_000_000_000_000 + n))
    await work(crm_world)
    assert len(crm_world.meta.events) == 3


async def test_events_that_age_out_in_shadow_mode_raise_no_alarm(
    crm_world: World, alerts: list[Any]
) -> None:
    await add(crm_world)
    await crm_world.sql("UPDATE product_installs SET mode = 'shadow' WHERE tenant_id = :t")
    await work(crm_world)
    await crm_world.sql("UPDATE crm_events SET event_time = now() - interval '8 days'")
    await work(crm_world)
    assert await queued(crm_world) == [("new", "expired")]
    assert alerts == []
