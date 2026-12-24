"""Stop switches. Clients set and release their own; only the operator touches the others.

Operator (migrator URL): python -m core.killswitch on|off "<reason>" [product KEY|account act_ID]
With no scope it is the whole platform."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import text

from core import audit
from core.contract import TenantContext
from core.db import Sessions

Scope = Literal["tenant", "product", "account"]


@dataclass(frozen=True)
class KillSwitch:
    scope: str
    target: str = ""

    def matches(self, product_key: str, account_id: str) -> bool:
        if self.scope == "product":
            return self.target == product_key
        if self.scope == "account":
            return self.target == account_id
        return True  # global, tenant, and anything unknown


async def active(ctx: TenantContext) -> list[KillSwitch]:
    rows = await ctx.session.execute(
        text("SELECT scope, target FROM kill_switches WHERE active")
    )
    return [KillSwitch(*row) for row in rows]


async def engage(
    ctx: TenantContext, actor: str, reason: str, scope: Scope = "tenant", target: str = ""
) -> UUID:
    switch_id: UUID = (
        await ctx.session.scalar(
            text(
                "INSERT INTO kill_switches (tenant_id, scope, target, reason, set_by) "
                "VALUES (:t, :s, :target, :r, :by) RETURNING id"
            ),
            {"t": ctx.tenant_id, "s": scope, "target": target, "r": reason, "by": actor},
        )
    )
    await audit.record(ctx.session, ctx.tenant_id, actor, "killswitch.on", str(switch_id))
    return switch_id


async def release(ctx: TenantContext, actor: str, switch_id: UUID) -> bool:
    """False if it is not this tenant's, was set by the operator, or does not exist."""
    released = await ctx.session.scalar(
        text("UPDATE kill_switches SET active = false WHERE id = :id AND active RETURNING id"),
        {"id": switch_id},
    )
    if released:
        await audit.record(ctx.session, ctx.tenant_id, actor, "killswitch.off", str(switch_id))
    return released is not None


async def operator(
    admin: Sessions, state: str, reason: str, scope: str = "global", target: str = ""
) -> None:
    """A switch clients can neither see as theirs nor release."""
    if state == "on":
        sql = (
            "INSERT INTO kill_switches (scope, target, reason, set_by, by_operator) "
            "VALUES (:s, :target, :r, 'operator', true)"
        )
    else:
        sql = (
            "UPDATE kill_switches SET active = false WHERE by_operator AND scope = :s "
            "AND target = :target AND :r <> ''"
        )
    async with admin() as session, session.begin():
        await session.execute(text(sql), {"s": scope, "target": target, "r": reason})


if __name__ == "__main__":
    import asyncio
    import os
    import sys

    from core.db import make_sessions

    args = sys.argv[1:]
    scope, target = (args[2], args[3]) if len(args) == 4 else ("global", "")
    if len(args) not in (2, 4) or args[0] not in ("on", "off") or (
        len(args) == 4 and scope not in ("product", "account")
    ):
        raise SystemExit('usage: python -m core.killswitch on|off "<reason>" [product|account X]')
    admin = make_sessions(os.environ["DATABASE_URL_MIGRATOR"])
    asyncio.run(operator(admin, args[0], args[1], scope, target))
