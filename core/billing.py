"""Plans and invoices. No money moves here: there is no payment provider yet, so the operator
marks an invoice paid. All writes use the console role; clients can only read their own."""

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from pydantic import BaseModel
from sqlalchemy import text

from core import audit
from core.db import Sessions, tenant_session

CONFIG = Path(__file__).parent.parent / "config" / "pricing.yaml"


class Plan(BaseModel):
    setup: int
    monthly: int
    months: int | None = None  # stops after this many; None runs until cancelled


@dataclass(frozen=True)
class Pricing:
    currency: str
    plans: dict[str, Plan]


@lru_cache
def pricing() -> Pricing:
    data = yaml.safe_load(CONFIG.read_text("utf-8"))
    return Pricing(data["currency"], {k: Plan(**v) for k, v in data["plans"].items()})


ADD = text(
    "INSERT INTO invoices (tenant_id, item, amount_minor, currency, due) "
    "VALUES (:t, :i, :a, :c, :d) ON CONFLICT (tenant_id, item) DO NOTHING"
)


def months_started(start: date, today: date) -> int:
    """1 on the day it starts, 2 from a month later."""
    whole = (today.year - start.year) * 12 + today.month - start.month - (today.day < start.day)
    return max(whole, 0) + 1


async def _bill(session: Any, tenant_id: UUID, plan: str, start: date, today: date) -> None:
    price = pricing().plans[plan]
    due = months_started(start, today)
    for n in range(1, min(due, price.months or due) + 1):
        month = start.month - 1 + n - 1
        # The 28th at latest, so every month has the day.
        day = date(start.year + month // 12, month % 12 + 1, min(start.day, 28))
        await session.execute(
            ADD,
            {"t": tenant_id, "i": f"month {n}", "a": price.monthly,
             "c": pricing().currency, "d": day},
        )


async def set_plan(
    console: Sessions, tenant_id: UUID, plan: str | None, actor: str, today: date | None = None
) -> None:
    """None cancels. A change keeps the start date; the setup fee is only ever billed once."""
    today = today or date.today()
    async with tenant_session(console, tenant_id) as session:
        if plan is None:
            await session.execute(
                text("UPDATE subscriptions SET status = 'cancelled' WHERE tenant_id = :t"),
                {"t": tenant_id},
            )
        else:
            price = pricing().plans[plan]
            start = await session.scalar(
                text(
                    "INSERT INTO subscriptions (tenant_id, plan, started_on) "
                    "VALUES (:t, :p, :d) ON CONFLICT (tenant_id) DO UPDATE "
                    "SET plan = :p, status = 'active' RETURNING started_on"
                ),
                {"t": tenant_id, "p": plan, "d": today},
            )
            await session.execute(
                ADD,
                {"t": tenant_id, "i": "setup", "a": price.setup,
                 "c": pricing().currency, "d": today},
            )
            await _bill(session, tenant_id, plan, start, today)
        await audit.record(session, tenant_id, actor, "billing.plan", plan or "cancelled")


async def invoice_due(console: Sessions, today: date | None = None) -> None:
    """Daily. Safe to run any number of times."""
    today = today or date.today()
    async with console() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT tenant_id, plan, started_on FROM subscriptions "
                    "WHERE status = 'active'"
                )
            )
        ).all()
    for row in rows:
        async with tenant_session(console, row.tenant_id) as session:
            await _bill(session, row.tenant_id, row.plan, row.started_on, today)
