import json
import re
from datetime import date
from typing import Any
from uuid import UUID

import pytest
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from apps.api.main import app
from apps.connect_meta import connect
from apps.set_mode import set_mode
from apps.watchdog import main as watchdog
from core import email, vault
from core.db import Sessions, tenant_session
from products.meta_ads import preflight
from tests.seeding import MARK, Catalogue, seed, snapshot
from tests.test_api import auth, client, make_tenant  # noqa: F401 - fixture

# tenants is isolated on id; the rest are global by design.
GLOBAL_TABLES = {"alembic_version", "tenants", "deletion_log", "niche_pack_versions",
                 "webhook_events", "webhook_routes", "deletion_requests"}


async def test_every_table_forces_row_level_security(sessions: dict[str, Sessions]) -> None:
    async with sessions["admin"]() as session:
        tables = (
            await session.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity, "
                    "EXISTS (SELECT FROM pg_policy p WHERE p.polrelid = c.oid), "
                    "EXISTS (SELECT FROM pg_attribute a WHERE a.attrelid = c.oid "
                    "AND a.attname = 'tenant_id') "
                    "FROM pg_class c WHERE c.relkind IN ('r', 'p') "
                    "AND c.relnamespace = 'public'::regnamespace"
                )
            )
        ).all()
    for name, forced, has_policy, has_tenant in tables:
        if name not in GLOBAL_TABLES - {"tenants"}:
            assert forced and has_policy, name
        assert has_tenant or name in GLOBAL_TABLES, name


async def test_app_and_relay_roles_cannot_bypass_rls(sessions: dict[str, Sessions]) -> None:
    async with sessions["admin"]() as session:
        unsafe = await session.scalar(
            text(
                "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'platform_%' "
                "AND (rolsuper OR rolbypassrls)"
            )
        )
    assert unsafe == 0


async def test_tenants_see_and_write_only_their_own_rows(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    insert = text(
        "INSERT INTO product_installs (tenant_id, product_key, version) VALUES (:t, 'x', 1)"
    )
    async with tenant_session(sessions["app"], a) as session:
        await session.execute(insert, {"t": a})
    async with tenant_session(sessions["app"], b) as session:
        assert (await session.scalar(text("SELECT count(*) FROM product_installs"))) == 0
        assert (await session.execute(text("SELECT id FROM tenants"))).scalars().all() == [b]
    async with sessions["app"]() as session:  # no tenant set: nothing is visible
        assert (await session.scalar(text("SELECT count(*) FROM product_installs"))) == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(sessions["app"], b) as session:
            await session.execute(insert, {"t": a})


async def test_relay_reads_only_what_dispatch_and_scheduling_need(
    sessions: dict[str, Sessions],
) -> None:
    async with sessions["admin"]() as session:
        columns = await session.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.column_privileges "
                "WHERE grantee = 'platform_relay' AND privilege_type = 'SELECT'"
            )
        )
        readable: dict[str, set[str]] = {}
        for table, column in columns:
            readable.setdefault(table, set()).add(column)
    assert set(readable) == {"outbox", "product_installs"}
    assert readable["product_installs"] == {"tenant_id", "product_key", "status"}
    with pytest.raises(DBAPIError, match="permission denied"):
        async with sessions["relay"]() as session:
            await session.execute(text("SELECT settings FROM product_installs"))


async def test_global_tables_are_not_writable_or_readable_by_the_app(
    sessions: dict[str, Sessions],
) -> None:
    for sql in (
        "SELECT * FROM deletion_log",
        "INSERT INTO niche_pack_versions (key, version, data) VALUES ('x', 1, '{}')",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with sessions["app"]() as session:
                await session.execute(text(sql))


# ---- every tenant table, every endpoint ----

# Cross-tenant reads that are meant to happen. The watchdog must find every connected tenant
# with nothing else running; the token in that table is encrypted.
MEANT_TO_SEE = {("watchdog", "connections")}


async def refused(sessions: Sessions, tenant: UUID, statement: Any, values: Any) -> int:
    """Rows touched; 0 when the database says no."""
    try:
        async with tenant_session(sessions, tenant) as session:
            result = await session.execute(statement, values)
            return len(result.all()) if result.returns_rows else result.rowcount
    except DBAPIError as error:
        assert re.search("permission denied|row-level security|foreign key", str(error)), error
        return 0


@pytest.mark.parametrize("role", ["app", "watchdog"])
async def test_no_tenant_table_can_be_read_or_changed_across_tenants(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID], role: str
) -> None:
    a, b = tenants
    catalogue = await Catalogue.read(sessions["admin"])
    await seed(sessions["admin"], catalogue, b)
    before = await snapshot(sessions["admin"], catalogue, b)
    assert len(catalogue.tables) > 20 and all(before.values()), "every table needs a row"
    async with sessions["admin"]() as session:
        updatable = dict(
            list(
                await session.execute(
                    text(
                        "SELECT table_name, min(column_name) FROM information_schema."
                        "column_privileges WHERE grantee = :r AND privilege_type = 'UPDATE' "
                        "GROUP BY table_name"
                    ),
                    {"r": f"platform_{role}"},
                )
            )
        )
    theirs = {"b": b}
    for table in catalogue.tables:
        if (role, table) not in MEANT_TO_SEE:
            read = text(f"SELECT 1 FROM {table} WHERE tenant_id <> :a")
            assert await refused(sessions[role], a, read, {"a": a}) == 0, f"read {table}"
        if column := updatable.get(table):
            change = text(f"UPDATE {table} SET {column} = {column} WHERE tenant_id = :b")
            assert await refused(sessions[role], a, change, theirs) == 0, f"update {table}"
        delete = text(f"DELETE FROM {table} WHERE tenant_id = :b")
        assert await refused(sessions[role], a, delete, theirs) == 0, f"delete {table}"
        forged = catalogue.insert(table, catalogue.row(table, b, {}))
        assert await refused(sessions[role], a, *forged) == 0, f"insert into {table} as them"
    assert await snapshot(sessions["admin"], catalogue, b) == before


async def test_a_row_cannot_hang_from_another_tenants_row(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    """Foreign key checks ignore row security, so the key itself has to include the tenant."""
    a, _ = tenants
    catalogue = await Catalogue.read(sessions["admin"])
    mine = await seed(sessions["admin"], catalogue, a)
    holes = []
    for child, column, parent in catalogue.links:
        async with sessions["admin"]() as session:
            if not await session.scalar(
                text("SELECT has_table_privilege('platform_app', :t, 'INSERT')"), {"t": child}
            ):
                continue
        async with sessions["admin"]() as session, session.begin():
            victim = await session.scalar(
                text(
                    "INSERT INTO tenants (name, timezone, currency) "
                    "VALUES ('v', 'Australia/Sydney', 'AUD') RETURNING id"
                )
            )
        theirs = await seed(sessions["admin"], catalogue, victim)
        async with sessions["admin"]() as session, session.begin():
            # Room for one more on both sides, so no unique index answers for the foreign key.
            for tenant in (a, victim):
                await session.execute(
                    text(f"DELETE FROM {child} WHERE tenant_id = :t"), {"t": tenant}
                )
        ids = await seed_without(sessions, catalogue, a, mine, child)
        row = catalogue.row(child, a, {**ids, parent: theirs[parent]})
        row = {k: f"{v}-2" if v == MARK else v for k, v in row.items()}
        if await refused(sessions["app"], a, *catalogue.insert(child, row)):
            holes.append(f"{child}.{column} -> {parent}")
    assert holes == []


async def seed_without(
    sessions: dict[str, Sessions],
    catalogue: Catalogue,
    tenant: UUID,
    ids: dict[str, Any],
    emptied: str,
) -> dict[str, Any]:
    """Puts back what a delete cascaded away, then empties `emptied` again."""
    ids.update(await seed(sessions["admin"], catalogue, tenant))
    async with sessions["admin"]() as session, session.begin():
        await session.execute(text(f"DELETE FROM {emptied} WHERE tenant_id = :t"), {"t": tenant})
    return ids


async def test_the_app_can_look_up_a_page_route_but_never_change_one(
    sessions: dict[str, Sessions],
) -> None:
    async with sessions["admin"]() as session:
        held = await session.execute(
            text(
                "SELECT grantee, privilege_type FROM information_schema.table_privileges "
                "WHERE table_name = 'webhook_routes' AND grantee LIKE 'platform_%'"
            )
        )
        # The console adds a route for a client, after their login listed the Page.
        assert sorted(tuple(r) for r in held) == [
            ("platform_app", "SELECT"),
            ("platform_console", "DELETE"),
            ("platform_console", "INSERT"),
            ("platform_console", "SELECT"),
        ]


def tenant_routes() -> list[tuple[str, str]]:
    """Every endpoint that names a tenant, read from the app so a new one is tested too."""
    return sorted(
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute) and "{tenant_id}" in route.path
        for method in route.methods
    )


# What each other id in a path points at, and a value for each word in one.
IDS = {"claim_id": "claims", "lead_id": "leads", "switch_id": "kill_switches",
       "creative_id": "creatives", "launch_id": "launches", "change_id": "changes",
       "finding_id": "findings", "strategy_id": "strategies",
       "recommendation_id": "recommendations", "post_id": "posts",
       "media_id": "brand_assets", "reel_id": "reels"}
WORDS = {"step": "approve", "key": "offer", "product_key": "meta_ads"}
BODIES: dict[str, Any] = {
    "/tenants/{tenant_id}/leads/{lead_id}/stage": {"stage": "won"},
    "/tenants/{tenant_id}/strategy/{strategy_id}/choose": {"option": 0},
    "/tenants/{tenant_id}/recommendations/{recommendation_id}/answer": {"agree": True},
    "/tenants/{tenant_id}/recommendations/{recommendation_id}/approve": {},
    "/tenants/{tenant_id}/posts": {"body": "x", "publish_at": "2100-01-01T00:00:00Z"},
    "/tenants/{tenant_id}/posts/{post_id}/approve": {},
    "/tenants/{tenant_id}/reels/{reel_id}/ad": {
        "plan_id": "00000000-0000-0000-0000-000000000000", "primary_text": "x",
        "headline": "x", "description": "x",
    },
    "/tenants/{tenant_id}/reels": {
        "clip_id": "00000000-0000-0000-0000-000000000000", "offering": "x",
        "facts_are_correct": True,
    },
    "/tenants/{tenant_id}/research/findings": {
        "topic": "demand", "statement": "x", "kind": "fact", "source": "x",
        "seen_on": date.today().isoformat(),
    },
}


def filled(path: str, tenant: str, ids: dict[str, Any]) -> str:
    for name in re.findall(r"\{(\w+)\}", path):
        if name == "tenant_id":
            part = tenant
        else:
            part = str(ids[IDS[name]]) if name in IDS else WORDS[name]
        path = path.replace("{" + name + "}", part)
    return path


async def two_owners(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions]
) -> tuple[str, str, Catalogue, dict[str, Any]]:
    a = await make_tenant(client, "user_a", "Ours")
    b = await make_tenant(client, "user_b", "Theirs")
    catalogue = await Catalogue.read(sessions["admin"])
    ids = await seed(sessions["admin"], catalogue, UUID(b))
    return a, b, catalogue, ids


async def test_no_endpoint_opens_another_tenants_door(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions]
) -> None:
    _, b, catalogue, ids = await two_owners(client, sessions)
    before = await snapshot(sessions["admin"], catalogue, UUID(b))
    routes = tenant_routes()
    assert len(routes) >= 30
    for method, path in routes:
        response = await client.request(
            method, filled(path, b, ids), json=BODIES.get(path), headers=auth("user_a")
        )
        assert response.status_code == 404, f"{method} {path}: {response.status_code}"
    assert await snapshot(sessions["admin"], catalogue, UUID(b)) == before


async def test_no_endpoint_reaches_another_tenants_objects_through_our_own(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions]
) -> None:
    a, b, catalogue, ids = await two_owners(client, sessions)
    before = await snapshot(sessions["admin"], catalogue, UUID(b))
    theirs = [MARK, b, *(str(v) for v in ids.values() if isinstance(v, UUID))]
    for method, path in tenant_routes():
        named = [n for n in re.findall(r"\{(\w+)\}", path) if n in IDS]
        # Writes are only tried where they name their object: the rest would act on our own.
        if method != "GET" and not named:
            continue
        response = await client.request(
            method, filled(path, a, ids), json=BODIES.get(path), headers=auth("user_a")
        )
        if named:
            assert response.status_code in (404, 409), f"{method} {path}: {response.text}"
        leaked = [word for word in theirs if word in response.text]
        assert not leaked, f"{method} {path} showed {leaked}"
    assert await snapshot(sessions["admin"], catalogue, UUID(b)) == before


async def test_a_plan_of_another_tenant_cannot_be_launched(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions]
) -> None:
    a, b, catalogue, ids = await two_owners(client, sessions)
    before = await snapshot(sessions["admin"], catalogue, UUID(b))
    response = await client.post(
        f"/tenants/{a}/meta-ads/launches",
        json={"plan_id": str(ids["ad_plans"]), "daily_budget": 5000},
        headers=auth("user_a"),
    )
    assert response.status_code in (404, 409, 422), response.text
    assert MARK not in response.text
    assert await snapshot(sessions["admin"], catalogue, UUID(b)) == before


async def test_an_unsubscribe_link_cannot_be_turned_on_another_tenants_contact(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNSUBSCRIBE_SECRET", "x" * 32)
    a, b, catalogue, ids = await two_owners(client, sessions)
    before = await snapshot(sessions["admin"], catalogue, UUID(b))
    contact = ids["contacts"]
    for tenant, signed_for in ((b, a), (a, a)):
        signature = email.unsubscribe_signature(UUID(signed_for), contact)
        await client.post(f"/u/{tenant}/{contact}/{signature}")
    assert await snapshot(sessions["admin"], catalogue, UUID(b)) == before
    async with sessions["admin"]() as session:
        assert not await session.scalar(
            text("SELECT count(*) FROM suppressions WHERE tenant_id = :t"), {"t": a}
        )


async def test_an_operator_step_for_one_tenant_leaves_the_others_alone(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """set_mode writes with the migrator's role, which row security may not hold back."""
    a, b = tenants
    catalogue = await Catalogue.read(sessions["admin"])
    await seed(sessions["admin"], catalogue, a)
    await seed(sessions["admin"], catalogue, b)
    async with sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE ad_accounts SET consecutive_errors = 3"))
    before = await snapshot(sessions["admin"], catalogue, b)

    async def passes(_ctx: Any) -> list[Any]:
        return []

    monkeypatch.setattr(preflight, "run", passes)
    await set_mode(sessions["admin"], sessions["app"], a, "shadow")
    assert await snapshot(sessions["admin"], catalogue, b) == before


class Asked:
    """Records which account and token the watchdog came with."""

    def __init__(self) -> None:
        self.seen: set[tuple[str, str]] = set()

    async def timezone(self, token: vault.Secret, account_id: str) -> str:
        self.seen.add((account_id, token.reveal()))
        return "Australia/Sydney"

    async def spend(self, *_: Any) -> int:
        return 0

    async def daily_budgets(self, *_: Any) -> int:
        return 0

    async def daily_spend(self, *_: Any) -> dict[str, Any]:
        return {}

    async def active_campaigns(self, token: vault.Secret, account_id: str) -> list[str]:
        self.seen.add((account_id, token.reveal()))
        return []

    async def pause(self, *_: Any) -> None: ...


@pytest.mark.parametrize("stopped", [False, True], ids=["caps", "pause-everything"])
async def test_the_watchdog_uses_each_tenants_own_account_and_token(
    sessions: dict[str, Sessions],
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    stopped: bool,
) -> None:
    """Its database role sees every connection, so it has to ask for the right one."""
    monkeypatch.setenv("VAULT_KEYS", json.dumps({"v1": "A" * 43 + "="}))
    monkeypatch.setenv("VAULT_KEY_ID", "v1")
    monkeypatch.delenv("META_LIVE_READ", raising=False)
    for n, tenant in enumerate(tenants, start=1):
        ids = {"page_id": str(n), "ad_account_id": f"act_{n}"}
        await connect(sessions["admin"], tenant, ids, vault.Secret(f"token-{n}"))
        async with sessions["admin"]() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO mandates (tenant_id, version, daily_cap, weekly_cap, "
                    "monthly_cap, max_step_pct, cooldown_hours, offers, locations, mode, "
                    "watchdog_may_pause, starts_at, ends_at, signer, signer_name, "
                    "content_hash) VALUES (:t, 1, 100, 100, 100, 20, 72, '[]', '[]', 'shadow', "
                    "true, now(), now() + interval '1 day', 'u', 'n', 't')"
                ),
                {"t": tenant},
            )
            if stopped:
                await session.execute(
                    text(
                        "INSERT INTO kill_switches (tenant_id, scope, reason, set_by) "
                        "VALUES (:t, 'tenant', 'r', 'u')"
                    ),
                    {"t": tenant},
                )
    guard = Asked()
    done = await watchdog.run_once(sessions["watchdog"], guard)
    assert set(done) == set(tenants), "a tenant was not checked"
    assert guard.seen == {("act_1", "token-1"), ("act_2", "token-2")}
