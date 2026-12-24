"""Append-only: the app role has no UPDATE or DELETE on audit_log."""

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def _json(value: Mapping[str, Any] | None) -> str | None:
    return None if value is None else json.dumps(value, default=str)


async def record(
    session: AsyncSession,
    tenant_id: UUID,
    actor: str,
    action: str,
    target: str,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    mandate_version: int | None = None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO audit_log (tenant_id, actor, action, target, before, after, "
            "mandate_version) VALUES (:t, :actor, :action, :target, CAST(:b AS jsonb), "
            "CAST(:a AS jsonb), :v)"
        ),
        {
            "t": tenant_id,
            "actor": actor,
            "action": action,
            "target": target,
            "b": _json(before),
            "a": _json(after),
            "v": mandate_version,
        },
    )
