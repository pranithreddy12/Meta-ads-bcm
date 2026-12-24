"""Sessions and tenant context."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

Sessions = async_sessionmaker[AsyncSession]


def make_sessions(url: str) -> Sessions:
    return async_sessionmaker(create_async_engine(url), expire_on_commit=False)


@asynccontextmanager
async def tenant_session(sessions: Sessions, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to one tenant. The setting dies with the transaction."""
    async with sessions() as session, session.begin():
        await session.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)}
        )
        yield session
