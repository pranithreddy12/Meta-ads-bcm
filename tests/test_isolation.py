from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from core.db import Sessions, tenant_session

# tenants is isolated on id; the other two hold no tenant data.
GLOBAL_TABLES = {"alembic_version", "tenants", "deletion_log", "niche_pack_versions"}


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


async def test_relay_can_read_only_the_outbox(sessions: dict[str, Sessions]) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with sessions["relay"]() as session:
            await session.execute(text("SELECT * FROM product_installs"))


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
