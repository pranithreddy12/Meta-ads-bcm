import re
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from core.db import Sessions, tenant_session
from tests.seeding import MARK, Catalogue, seed, snapshot

# tenants is isolated on id; the rest are global by design.
GLOBAL_TABLES = {"alembic_version", "tenants", "deletion_log", "niche_pack_versions",
                 "webhook_events", "webhook_routes"}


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
        assert sorted(tuple(r) for r in held) == [("platform_app", "SELECT")]
