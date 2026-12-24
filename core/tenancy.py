"""Tenants and who belongs to them."""

from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core import audit
from core.db import Sessions, tenant_session


async def create_tenant(
    sessions: Sessions, user_id: str, name: str, timezone: str, currency: str
) -> UUID:
    tenant_id = uuid4()
    async with tenant_session(sessions, tenant_id) as session:
        await session.execute(
            text(
                "INSERT INTO tenants (id, name, timezone, currency) VALUES (:id, :n, :tz, :c)"
            ),
            {"id": tenant_id, "n": name, "tz": timezone, "c": currency},
        )
        await session.execute(
            text(
                "INSERT INTO memberships (tenant_id, clerk_user_id, role) "
                "VALUES (:t, :u, 'owner')"
            ),
            {"t": tenant_id, "u": user_id},
        )
        await audit.record(session, tenant_id, user_id, "tenant.created", str(tenant_id))
    return tenant_id


async def role_of(session: AsyncSession, tenant_id: UUID, user_id: str) -> str | None:
    role: str | None = await session.scalar(
        text("SELECT role FROM memberships WHERE tenant_id = :t AND clerk_user_id = :u"),
        {"t": tenant_id, "u": user_id},
    )
    return role


async def delete_tenant(session: AsyncSession, tenant_id: UUID) -> None:
    """Every tenant table cascades from tenants. Only the fact of deletion is kept."""
    # ponytail: brand asset files are not removed because nothing uploads them yet.
    # Delete them here when the storage adapter arrives.
    await session.execute(
        text("INSERT INTO deletion_log (deleted_tenant) VALUES (:t)"), {"t": tenant_id}
    )
    await session.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tenant_id})
