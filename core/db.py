"""Sessions and tenant context."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.redact import redact

Sessions = async_sessionmaker[AsyncSession]


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, (tuple, list)):
        return type(value)(_clean(v) for v in value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def _scrub_parameters(
    conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
) -> tuple[str, Any]:
    return statement, _clean(parameters)


def make_sessions(url: str) -> Sessions:
    """Every session the application uses: no secret-shaped string can be written through it."""
    engine = create_async_engine(url)
    event.listen(engine.sync_engine, "before_cursor_execute", _scrub_parameters, retval=True)
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def tenant_session(sessions: Sessions, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to one tenant. The setting dies with the transaction."""
    async with sessions() as session, session.begin():
        await session.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)}
        )
        yield session
