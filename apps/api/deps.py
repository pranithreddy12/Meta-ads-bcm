"""What every route needs: the database, and proof of who is asking."""

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy import text

from apps.api.auth import current_user
from core import tenancy
from core.contract import TenantContext
from core.db import Sessions, make_sessions, tenant_session


@lru_cache
def get_sessions() -> Sessions:
    return make_sessions(os.environ["DATABASE_URL"])


@dataclass(frozen=True)
class Member:
    ctx: TenantContext
    user: str
    role: str


async def member(
    tenant_id: UUID,
    user: str = Depends(current_user),
    sessions: Sessions = Depends(get_sessions),
) -> AsyncIterator[Member]:
    """One transaction per request. A tenant you do not belong to does not exist."""
    async with tenant_session(sessions, tenant_id) as session:
        role = await tenancy.role_of(session, tenant_id, user)
        if role is None:
            raise HTTPException(404, "not found")
        yield Member(TenantContext(tenant_id, session), user, role)


def owner(m: Member = Depends(member, scope="function")) -> Member:
    if m.role != "owner":
        raise HTTPException(403, "owner only")
    return m


# scope="function" commits before the response is sent, so a 200 means it is saved.
MEMBER = Depends(member, scope="function")
OWNER = Depends(owner, scope="function")


async def rows(m: Member, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in await m.ctx.session.execute(text(sql), params)]


@lru_cache
def get_console() -> Sessions:
    """Cross-tenant, with few rights. Only operator routes and billing writes use it."""
    return make_sessions(os.environ["DATABASE_URL_CONSOLE"])


def operator_user(user: str = Depends(current_user)) -> str:
    """To anyone else the console does not exist."""
    if user not in os.environ.get("OPERATOR_USER_IDS", "").split(","):
        raise HTTPException(404, "not found")
    return user
