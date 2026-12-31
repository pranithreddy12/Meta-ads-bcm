"""Phase 5: launcher and reconciler under forced failures, against the simulator."""

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text

from apps.connect_meta import connect
from apps.set_mode import set_mode
from core import killswitch, mandates, policy, vault
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.niche import load_packs
from core.registry import discover, install
from products.meta_ads import ingest, launch, reconcile, sync
from products.meta_ads.meta.client import (
    AccountRestricted,
    Kind,
    MetaError,
    MetaTimeout,
    RateLimited,
    Status,
)
from products.meta_ads.meta.write import LiveMeta
from simulator.account import SimulatedAccount
from simulator.meta import Fault, SimulatedMeta

PNG = b"\x89PNG\r\n\x1a\nimage"
# 1 lead form, campaign, ad set, 2 x (image, creative, ad), then 2 ads + ad set + campaign on
WRITES = 13


class World:
    def __init__(self, sessions: dict[str, Sessions], tenant: UUID, files: Any) -> None:
        self.sessions, self.tenant, self.files = sessions, tenant, files
        self.account = SimulatedAccount()
        self.meta = SimulatedMeta(self.account)

    async def sql(self, statement: str, **params: Any) -> list[tuple[Any, ...]]:
        async with self.sessions["admin"]() as session, session.begin():
            result = await session.execute(text(statement), {"t": self.tenant, **params})
            return [tuple(r) for r in result] if result.returns_rows else []

    async def sign(self, **changes: Any) -> None:
        now = datetime.now(UTC)
        terms = {
            "daily_cap": 20_000,
            "weekly_cap": 160_000,
            "monthly_cap": 700_000,
            "max_step_pct": 20,
            "cooldown_hours": 72,
            "offers": ["demo"],
            "locations": ["AU"],
            "mode": "supervised",
            "watchdog_may_pause": True,
            "starts_at": now - timedelta(days=1),
            "ends_at": now + timedelta(days=300),
            **changes,
        }
        async with tenant_session(self.sessions["app"], self.tenant) as session:
            ctx = TenantContext(self.tenant, session)
            await mandates.sign(ctx, mandates.MandateTerms(**terms), "alice", "Alice")

    async def plan(self, ads: int = 2) -> UUID:
        content = {"offer": "demo", "special_ad_category": "NONE", "form_questions": ["Staff?"]}
        [(plan_id,)] = await self.sql(
            "INSERT INTO ad_plans (tenant_id, ads, status, content) "
            "VALUES (:t, :n, 'ready', CAST(:c AS jsonb)) RETURNING id",
            n=ads,
            c=json.dumps(content),
        )
        for n in range(ads):
            key = f"{self.tenant}/creatives/{plan_id}-{n}.png"
            self.files.files[key] = PNG + bytes([n])
            ad = {
                "angle": "pain",
                "primary_text": f"Rosters in one place {'abcde'[n]}",
                "headline": "Book a demo",
                "description": "See it",
                "image_headline": "Rosters",
                "image_subline": "Book a demo",
                "claim_ids": [],
            }
            await self.sql(
                "INSERT INTO creatives (tenant_id, plan_id, content, verdict, reasons, image_key)"
                " VALUES (:t, :p, CAST(:c AS jsonb), 'pass', '[]', :k)",
                p=plan_id,
                c=json.dumps(ad),
                k=key,
            )
        return UUID(str(plan_id))

    async def request(self, plan_id: UUID, budget: int = 5000) -> UUID:
        async with tenant_session(self.sessions["app"], self.tenant) as session:
            ctx = TenantContext(self.tenant, session)
            return await launch.request(ctx, plan_id, budget, "alice")

    async def launched(self, budget: int = 5000) -> UUID:
        return await self.request(await self.plan(), budget)

    async def run(self, times: int = 1) -> None:
        for _ in range(times):
            await self.sql("UPDATE launches SET not_before = now()")
            await launch.run(self.sessions["app"], self.tenant)

    async def status(self, launch_id: UUID) -> tuple[str, str]:
        [(status, error)] = await self.sql(
            "SELECT status, error FROM launches WHERE id = :id", id=launch_id
        )
        return status, error or ""

    def made(self, kind: Kind) -> list[Any]:
        return [o for o in self.meta.objects.values() if o.kind is kind]

    def delivering(self) -> bool:
        return any(o.status is Status.ACTIVE for o in self.made(Kind.CAMPAIGN))

    def complete(self) -> None:
        """Exactly one of everything, all on."""
        counts = {k: len(self.made(k)) for k in Kind}
        assert counts == {
            Kind.LEAD_FORM: 1,
            Kind.CAMPAIGN: 1,
            Kind.AD_SET: 1,
            Kind.CREATIVE: 2,
            Kind.AD: 2,
        }
        for kind in (Kind.CAMPAIGN, Kind.AD_SET, Kind.AD):
            assert all(o.status is Status.ACTIVE for o in self.made(kind)), kind


async def test_lead_followed_up(sql: Any) -> None:
    """Preflight wants one Meta lead that reached the CRM and was answered."""
    await sql(
        "WITH c AS (INSERT INTO contacts (tenant_id, name) VALUES (:t, 'Test lead') RETURNING id),"
        " l AS (INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers)"
        " SELECT :t, id, 'meta', 'test-lead', CAST('{}' AS jsonb) FROM c RETURNING id),"
        " v AS (INSERT INTO conversations (tenant_id, lead_id, channel)"
        " SELECT :t, id, 'email' FROM l RETURNING id)"
        " INSERT INTO messages (tenant_id, conversation_id, direction, subject, body,"
        " idempotency_key, status) SELECT :t, id, 'out', 's', 'b', 'test', 'sent' FROM v"
    )
    # Autopilot wants ten. Older than any window a test reports on.
    await sql(
        "WITH c AS (INSERT INTO contacts (tenant_id, name) SELECT :t, 'Old lead ' || n "
        " FROM generate_series(1, 10) n RETURNING id),"
        " l AS (INSERT INTO leads (tenant_id, contact_id, source, external_lead_id, answers,"
        " created_at) SELECT :t, id, 'meta', 'old-' || id, CAST('{}' AS jsonb),"
        " now() - interval '90 days' FROM c RETURNING id),"
        " v AS (INSERT INTO conversations (tenant_id, lead_id, channel)"
        " SELECT :t, id, 'email' FROM l RETURNING id)"
        " INSERT INTO messages (tenant_id, conversation_id, direction, subject, body,"
        " idempotency_key, status) SELECT :t, id, 'out', 's', 'b', 'old-' || id, 'sent' FROM v"
    )


test_lead_followed_up.__test__ = False  # type: ignore[attr-defined]


@pytest.fixture
async def world(
    sessions: dict[str, Sessions],
    tenants: tuple[UUID, UUID],
    files: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    a = tenants[0]
    made = World(sessions, a, files)
    monkeypatch.setenv("VAULT_KEYS", json.dumps({"v1": "A" * 43 + "="}))
    monkeypatch.setenv("VAULT_KEY_ID", "v1")
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    monkeypatch.setattr(sync, "simulated_account", made.account)
    monkeypatch.setattr(launch, "simulated_writer", made.meta)
    config = policy.load_config().model_copy(update={"write_pace_seconds": 0})
    monkeypatch.setattr(policy, "load_config", lambda: config)
    await install(sessions["app"], a, discover()["meta_ads"])
    ids = {
        "page_id": "77",
        "ad_account_id": "act_1",
        "consent_key": "ok",
        "consent_text": "You may email me.",
    }
    await connect(sessions["admin"], a, ids, vault.Secret("sim"))
    await made.sql("UPDATE connections SET created_at = now() - interval '4 days'")
    await load_packs(sessions["admin"])
    for key, value in (
        ("privacy_url", "https://x.example/p"),
        ("booking_link", "https://x.example/b"),
        ("niche_pack", "care_software_au"),
    ):
        await made.sql(
            "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, confirmed_at)"
            " VALUES (:t, :k, CAST(:v AS jsonb), 'client', 'a', now())",
            k=key,
            v=json.dumps(value),
        )
    await made.sign()
    await test_lead_followed_up(made.sql)
    # The mandate is stricter than autopilot.
    await set_mode(sessions["admin"], sessions["app"], a, "autopilot", reviewed=True)
    yield made


async def test_launch_creates_paused_and_switches_the_campaign_on_last(world: World) -> None:
    order: list[tuple[str, Kind]] = []
    create, switch = world.meta.create, world.meta.set_status

    async def creating(account: str, kind: Kind, name: str, spec: Any) -> str:
        order.append(("create", kind))
        made = await create(account, kind, name, spec)
        assert world.meta.objects[made].status is Status.PAUSED
        return made

    async def switching(object_id: str, status: Status) -> None:
        order.append(("on", world.meta.objects[object_id].kind))
        await switch(object_id, status)

    world.meta.create, world.meta.set_status = creating, switching  # type: ignore[method-assign]
    launch_id = await world.launched()
    await world.run(2)  # a second run finds nothing to do
    assert await world.status(launch_id) == ("live", "")
    world.complete()
    assert world.meta.writes == WRITES
    assert [k for step, k in order if step == "on"] == [
        Kind.AD,
        Kind.AD,
        Kind.AD_SET,
        Kind.CAMPAIGN,
    ]
    assert [step for step, _ in order] == ["create"] * 7 + ["on"] * 4


@pytest.mark.parametrize("at", range(WRITES))
async def test_a_timeout_after_any_write_makes_no_duplicate(world: World, at: int) -> None:
    world.meta.faults = [None] * at + [Fault.TIMEOUT_AFTER_SUCCESS]  # type: ignore[list-item]
    launch_id = await world.launched()
    await world.run()
    await world.run()
    assert await world.status(launch_id) == ("live", "")
    world.complete()


@pytest.mark.parametrize("at", range(0, WRITES, 2))
async def test_a_crash_that_forgets_the_id_makes_no_duplicate(world: World, at: int) -> None:
    world.meta.faults = [None] * at + [Fault.TIMEOUT_AFTER_SUCCESS]  # type: ignore[list-item]
    launch_id = await world.launched()
    await world.run()
    await world.sql("UPDATE desired_objects SET meta_id = NULL")
    await world.run(2)
    assert await world.status(launch_id) == ("live", "")
    world.complete()


async def test_three_errors_stop_the_queue_until_the_owner_retries(world: World) -> None:
    world.meta.faults = [Fault.RATE_LIMIT] * 3
    launch_id = await world.launched()
    await world.run(3)
    assert (await world.status(launch_id))[0] == "failed"
    assert world.meta.writes == 0

    other = await world.launched()  # nothing else gets through a stopped queue
    await world.run()
    assert "queue_stopped" in (await world.status(other))[1]

    async with tenant_session(world.sessions["app"], world.tenant) as session:
        assert await launch.retry(TenantContext(world.tenant, session), launch_id, "alice")
    await world.run()
    assert await world.status(launch_id) == ("live", "")


async def test_errors_apart_from_each_other_do_not_stop_the_queue(world: World) -> None:
    t = Fault.TIMEOUT_AFTER_SUCCESS
    world.meta.faults = [None, t, None, t, None, t]  # type: ignore[list-item]
    launch_id = await world.launched()
    await world.run(4)
    assert await world.status(launch_id) == ("live", "")
    world.complete()
    assert await world.sql("SELECT 1 FROM audit_log WHERE action = 'meta.changed'") == []


async def test_a_rate_limit_waits_before_trying_again(world: World) -> None:
    world.meta.faults = [Fault.RATE_LIMIT]
    await world.launched()
    await world.run()
    await launch.run(world.sessions["app"], world.tenant)  # too soon
    assert world.meta.writes == 0


async def test_a_restricted_account_freezes_writes(world: World) -> None:
    world.meta.restricted.add("act_1")
    launch_id = await world.launched()
    await world.run()
    assert await world.status(launch_id) == ("blocked", "the ad account is restricted")
    assert await world.sql("SELECT consecutive_errors FROM ad_accounts") == [(3,)]


async def test_a_difference_from_the_plan_stops_before_anything_is_on(world: World) -> None:
    create = world.meta.create

    async def tampering(account: str, kind: Kind, name: str, spec: Any) -> str:
        made = await create(account, kind, name, spec)
        if kind is Kind.CAMPAIGN:
            obj = world.meta.objects[made]
            world.account.put(replace(world.account.things[obj.id], daily_budget=999_999))
        return made

    world.meta.create = tampering  # type: ignore[method-assign]
    launch_id = await world.launched()
    await world.run()
    status, error = await world.status(launch_id)
    assert status == "mismatch" and "daily_budget" in error
    assert not world.delivering()


async def test_two_objects_with_our_name_stop_the_launch(world: World) -> None:
    launch_id = await world.launched()
    [(name,)] = await world.sql("SELECT name FROM desired_objects WHERE seq = 1")
    spec = {
        "objective": "leads",
        "daily_budget_minor": 5000,
        "special_ad_category": "NONE",
        "spend_cap_minor": 700_000,
    }
    for _ in range(2):
        await world.meta.create("act_1", Kind.CAMPAIGN, name, spec)
    await world.run()
    assert (await world.status(launch_id))[0] == "mismatch"
    assert not world.delivering()


@pytest.mark.parametrize("after", [0, 1, 6, 9, 11])  # 0 is queued, not yet started
async def test_pause_everything_stops_a_running_launch(world: World, after: int) -> None:
    gate, calls = launch.Run.gate, 0

    async def gated(self: launch.Run) -> None:
        nonlocal calls
        if calls == after:
            async with tenant_session(world.sessions["app"], world.tenant) as session:
                await killswitch.engage(TenantContext(world.tenant, session), "alice", "stop")
        calls += 1
        await gate(self)

    launch_id = await world.launched()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(launch.Run, "gate", gated)
        await world.run()
    status, error = await world.status(launch_id)
    assert status == "blocked" and "kill_switch" in error
    assert world.meta.writes == after and not world.delivering()


@pytest.mark.parametrize(
    ("changes", "budget", "reason"),
    [
        ({"mode": "shadow"}, 5000, "mode:shadow"),
        ({}, 15_000, "cap:daily"),
        ({"ends_at": datetime.now(UTC) - timedelta(hours=1)}, 5000, "mandate:out_of_date"),
    ],
)
async def test_policy_denial_writes_nothing(
    world: World, changes: dict[str, Any], budget: int, reason: str
) -> None:
    if changes:
        await world.sign(**changes)
    launch_id = await world.launched(budget)
    await world.run()
    status, error = await world.status(launch_id)
    assert status == "blocked" and reason in error
    assert world.meta.writes == 0


async def test_autopilot_mandate_launches_too(world: World) -> None:
    await world.sign(mode="autopilot")
    launch_id = await world.launched()
    await world.run()
    assert await world.status(launch_id) == ("live", "")


async def test_a_new_install_is_in_shadow_and_writes_nothing(world: World) -> None:
    await set_mode(world.sessions["admin"], world.sessions["app"], world.tenant, "shadow")
    launch_id = await world.launched()
    await world.run()
    assert "mode:shadow" in (await world.status(launch_id))[1]
    assert world.meta.writes == 0


async def test_a_new_mandate_voids_an_earlier_click(world: World) -> None:
    launch_id = await world.launched()
    await world.sign()
    await world.run()
    assert "mandate:version" in (await world.status(launch_id))[1]
    assert world.meta.writes == 0


async def test_a_second_launch_counts_the_first_against_the_cap(world: World) -> None:
    first = await world.launched(7000)
    await world.run()
    second = await world.launched(7000)
    await world.run()
    assert await world.status(first) == ("live", "")
    assert "cap:daily" in (await world.status(second))[1]


async def test_an_ad_that_stops_passing_is_not_launched(world: World) -> None:
    launch_id = await world.launched()
    await world.sql(
        "UPDATE creatives SET content = jsonb_set(content, '{primary_text}', "
        "'\"Guaranteed results\"')"
    )
    await world.run()
    assert "no longer passes" in (await world.status(launch_id))[1]
    assert world.meta.writes == 0


async def test_one_writer_per_ad_account(world: World) -> None:
    await world.launched()
    async with world.sessions["app"]() as other, other.begin():
        await other.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('act_1', 2))"))
        await world.run()
    assert world.meta.writes == 0


async def test_one_plan_cannot_be_launched_twice(world: World) -> None:
    from sqlalchemy.exc import IntegrityError

    plan_id = await world.plan()
    await world.request(plan_id)
    with pytest.raises(IntegrityError):
        await world.request(plan_id)


async def test_hand_changes_are_reported_once_and_never_undone(world: World) -> None:
    await world.launched()
    await world.run()
    [campaign] = [o for o in world.account.things.values() if o.kind == "campaign"]
    world.account.put(replace(campaign, status="PAUSED", daily_budget=9000))
    writes = world.meta.writes
    for _ in range(2):
        await reconcile.reconcile(world.sessions["app"], world.tenant)
    [(after,)] = await world.sql("SELECT after FROM audit_log WHERE action = 'reconcile.drift'")
    assert "paused, not active" in after["reasons"] and "9000" in after["reasons"]
    assert world.meta.writes == writes
    assert world.account.things[campaign.id].status == "PAUSED"

    world.account.put(campaign)
    await reconcile.reconcile(world.sessions["app"], world.tenant)
    assert len(await world.sql("SELECT 1 FROM audit_log WHERE action = 'reconcile.ok'")) == 1


async def test_a_real_account_we_may_only_read_is_not_simulated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("META_LIVE_READ", "1")
    monkeypatch.setenv("META_LIVE_ALLOWED_AD_ACCOUNTS", "act_1")
    conn = ingest.Connection(vault.Secret("t"), {"ad_account_id": "act_1", "page_id": "77"})
    with pytest.raises(ingest.NotAllowed):
        launch.client_for(conn)
    monkeypatch.setenv("META_LIVE_WRITE", "1")
    assert isinstance(launch.client_for(conn), LiveMeta)


# ---- the live client, against canned replies ----


async def test_live_client_requests() -> None:
    seen: list[tuple[str, str, dict[str, str]]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        seen.append((request.method, request.url.path.removeprefix("/v27.0/"), sent))
        if request.method == "GET":
            rows = [{"id": "5", "name": "n"}, {"id": "6", "name": "other"}]
            return httpx.Response(200, json={"data": rows})
        if request.url.path.endswith("adimages"):
            return httpx.Response(200, json={"images": {"a.png": {"hash": "abc"}}})
        return httpx.Response(200, json={"id": "9"})

    live = LiveMeta(vault.Secret("t"), "77", httpx.MockTransport(respond))
    assert await live.upload_image("act_1", PNG) == "abc"
    campaign = {
        "objective": "leads",
        "daily_budget_minor": 5000,
        "special_ad_category": "NONE",
        "spend_cap_minor": 700_000,
    }
    await live.create("act_1", Kind.CAMPAIGN, "n", campaign)
    await live.create("act_1", Kind.AD_SET, "n", {"campaign_id": "9", "countries": ["AU"]})
    await live.create("act_1", Kind.AD, "n", {"ad_set_id": "9", "creative_id": "8"})
    assert await live.find("act_1", Kind.CAMPAIGN, "n") == ["5"]
    await live.set_status("9", Status.ACTIVE)

    by_path = {path: sent for method, path, sent in seen if method == "POST"}
    assert by_path["act_1/campaigns"]["status"] == "PAUSED"
    assert by_path["act_1/campaigns"]["objective"] == "OUTCOME_LEADS"
    assert json.loads(by_path["act_1/campaigns"]["special_ad_categories"]) == ["NONE"]
    assert by_path["act_1/adsets"]["status"] == "PAUSED"
    assert json.loads(by_path["act_1/adsets"]["targeting"])["geo_locations"] == {
        "countries": ["AU"]
    }
    assert by_path["act_1/ads"]["status"] == "PAUSED"
    assert by_path["9"]["status"] == "ACTIVE"
    with pytest.raises(ValueError):
        await live.set_status("../me", Status.ACTIVE)


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (500, {}, MetaTimeout),
        (429, {"error": {"message": "slow"}}, RateLimited),
        (400, {"error": {"message": "slow", "code": 613}}, RateLimited),
        (400, {"error": {"message": "no", "code": 368}}, AccountRestricted),
        (400, {"error": {"message": "bad field", "code": 100}}, MetaError),
    ],
)
async def test_live_client_errors(status: int, body: Any, expected: type[Exception]) -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(status, json=body))
    live = LiveMeta(vault.Secret("t"), "77", transport)
    with pytest.raises(expected) as caught:
        await live.set_status("9", Status.PAUSED)
    assert type(caught.value) is expected


async def test_live_lead_form_asks_for_consent_without_requiring_it() -> None:
    from products.meta_ads.meta.write import payload

    spec = {
        "questions": [{"key": "staff_count", "label": "Staff?"}],
        "privacy_url": "https://x/p",
        "follow_up_url": "https://x/b",
        "consent_key": "ok",
        "consent_text": "You may email me.",
    }
    [box] = json.loads(payload(Kind.LEAD_FORM, "n", spec, "77")["custom_disclaimer"])["checkboxes"]
    assert box["key"] == "ok" and not box["is_required"] and not box["is_checked_by_default"]


async def test_a_reel_launches_as_a_video_ad_once_meta_has_processed_it(world: World) -> None:
    plan_id = await world.plan(1)
    world.files.files["reel.mp4"] = b"video"
    ad = {
        "angle": "reel",
        "primary_text": "Rosters in one place",
        "headline": "Book a demo",
        "description": "See it",
        "claim_ids": [],
    }
    await world.sql(
        "INSERT INTO reels (tenant_id, clip_id, form, photo_ids, status, video_key) "
        "VALUES (:t, gen_random_uuid(), '{}', '[]', 'approved', 'reel.mp4')"
    )
    await world.sql(
        "INSERT INTO creatives (tenant_id, plan_id, content, verdict, reasons, video_key) "
        "VALUES (:t, :p, CAST(:c AS jsonb), 'pass', '[]', 'reel.mp4')",
        p=plan_id,
        c=json.dumps(ad),
    )
    uploads, picture = [], world.meta.video_picture
    upload = world.meta.upload_video

    async def uploading(account: str, data: bytes) -> str:
        uploads.append(data)
        return await upload(account, data)

    async def not_yet(video_id: str) -> bytes | None:
        return None

    world.meta.upload_video, world.meta.video_picture = uploading, not_yet  # type: ignore[method-assign]
    launch_id = await world.request(plan_id)
    await world.run()
    assert await world.status(launch_id) == ("requested", "waiting for Meta to process the video")
    assert not world.delivering()
    # A day without it gives up. A retry gets a day of its own.
    await world.sql(
        "UPDATE desired_objects SET spec = spec || "
        "jsonb_build_object('waiting_since', (now() - interval '2 days')::text) "
        "WHERE spec ? 'waiting_since'"
    )
    await world.run()
    assert await world.status(launch_id) == ("failed", "Meta never got the video ready")
    async with tenant_session(world.sessions["app"], world.tenant) as session:
        assert await launch.retry(TenantContext(world.tenant, session), launch_id, "alice")
    await world.run()
    assert await world.status(launch_id) == ("requested", "waiting for Meta to process the video")
    world.meta.video_picture = picture  # type: ignore[method-assign]
    await world.run()
    assert (await world.status(launch_id))[0] == "live"
    assert uploads == [b"video"]
    stories = [o.raw["object_story_spec"] for o in world.made(Kind.CREATIVE)]
    [video] = [s["video_data"] for s in stories if "video_data" in s]
    assert video["video_id"] and video["image_hash"] and video["message"] == ad["primary_text"]


async def test_a_reel_discarded_after_the_request_is_not_uploaded(world: World) -> None:
    plan_id = await world.plan(1)
    world.files.files["reel.mp4"] = b"video"
    ad = {"angle": "reel", "primary_text": "Rosters in one place", "headline": "Book a demo",
          "description": "See it", "claim_ids": []}  # fmt: skip
    await world.sql(
        "INSERT INTO reels (tenant_id, clip_id, form, photo_ids, status, video_key) "
        "VALUES (:t, gen_random_uuid(), '{}', '[]', 'approved', 'reel.mp4')"
    )
    await world.sql(
        "INSERT INTO creatives (tenant_id, plan_id, content, verdict, reasons, video_key) "
        "VALUES (:t, :p, CAST(:c AS jsonb), 'pass', '[]', 'reel.mp4')",
        p=plan_id,
        c=json.dumps(ad),
    )
    launch_id = await world.request(plan_id)
    await world.sql("UPDATE reels SET status = 'discarded'")
    await world.run()
    status, why = await world.status(launch_id)
    assert status == "blocked" and "no longer approved" in why
    assert not world.made(Kind.CREATIVE)


async def test_live_video_requests() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "cdn.test":
            return httpx.Response(200, content=PNG)
        if request.method == "POST":
            return httpx.Response(200, json={"id": "55"})
        state = {"video_status": "ready" if len(seen) > 2 else "processing"}
        return httpx.Response(200, json={"status": state, "picture": "https://cdn.test/p.jpg"})

    live = LiveMeta(vault.Secret("t"), "77", httpx.MockTransport(respond))
    assert await live.upload_video("act_1", b"video") == "55"
    assert seen[0].url.path.endswith("/act_1/advideos") and b'name="source"' in seen[0].content
    assert await live.video_picture("55") is None
    assert await live.video_picture("55") == PNG
    assert "authorization" not in seen[-1].headers
