"""Staff logins. The owner sends a link; whoever opens it and signs in becomes a member, who can
work the leads but not spend, publish, sign or change settings (those routes are owner only)."""

import hashlib
import secrets
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from apps.api.auth import current_user
from apps.api.deps import OWNER, Member, get_sessions, rows
from core import audit
from core.db import Sessions, tenant_session

router = APIRouter()
DAYS = 7  # how long a link works


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@router.get("/tenants/{tenant_id}/team")
async def team(m: Member = OWNER) -> dict[str, list[dict[str, Any]]]:
    return {
        "members": await rows(
            m,
            "SELECT clerk_user_id AS id, name, role, created_at FROM memberships "
            "ORDER BY created_at",
        ),
        "invites": await rows(
            m,
            "SELECT id, name, expires_at FROM invites WHERE expires_at > now() "
            "ORDER BY created_at",
        ),
    }


class Invite(BaseModel):
    name: str = Field(min_length=1, max_length=80)


@router.post("/tenants/{tenant_id}/team/invites", status_code=201)
async def invite(body: Invite, m: Member = OWNER) -> dict[str, str]:
    """The token is shown once. It starts with the business's id, as the database must be told
    which business before it can look the link up."""
    secret = secrets.token_urlsafe(32)
    await m.ctx.session.execute(
        text(
            "INSERT INTO invites (tenant_id, name, token_hash, expires_at) "
            "VALUES (:t, :n, :h, now() + make_interval(days => :d))"
        ),
        {"t": m.ctx.tenant_id, "n": body.name, "h": _hash(secret), "d": DAYS},
    )
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "team.invited", body.name)
    return {"token": f"{m.ctx.tenant_id}.{secret}"}


@router.delete("/tenants/{tenant_id}/team/{key}", status_code=204)
async def remove(key: str, m: Member = OWNER) -> None:
    """A staff member, by their login id, or a link not yet used, by its id. Never the owner."""
    name = await m.ctx.session.scalar(
        text(
            "DELETE FROM memberships WHERE clerk_user_id = :k AND role = 'member' "
            "RETURNING coalesce(name, clerk_user_id)"
        ),
        {"k": key},
    ) or await m.ctx.session.scalar(
        text("DELETE FROM invites WHERE id::text = :k RETURNING name"), {"k": key}
    )
    if not name:
        raise HTTPException(404, "not found")
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "team.removed", name)


class Accept(BaseModel):
    token: str = Field(max_length=200)


@router.post("/invites/accept")
async def accept(
    body: Accept,
    user: str = Depends(current_user),
    sessions: Sessions = Depends(get_sessions),
) -> dict[str, UUID]:
    dead = HTTPException(404, "that link has been used or has expired; ask for a new one")
    named, _, secret = body.token.partition(".")
    try:
        tenant_id = UUID(named)
    except ValueError:
        raise dead from None
    async with tenant_session(sessions, tenant_id) as session:
        name = await session.scalar(
            text("DELETE FROM invites WHERE token_hash = :h AND expires_at > now() RETURNING name"),
            {"h": _hash(secret)},
        )
        if name is None:
            raise dead
        joined = await session.scalar(
            text(
                "INSERT INTO memberships (tenant_id, clerk_user_id, role, name) "
                "VALUES (:t, :u, 'member', :n) ON CONFLICT DO NOTHING RETURNING 1"
            ),
            {"t": tenant_id, "u": user, "n": name},
        )
        if not joined:  # raising undoes the delete, so the link still works for someone else
            raise HTTPException(409, "you already have access to this business")
        await audit.record(session, tenant_id, user, "team.joined", name)
    return {"id": tenant_id}
