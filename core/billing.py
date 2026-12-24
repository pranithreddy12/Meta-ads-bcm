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
    later = today.day < min(start.day, 28)
    whole = (today.year - start.year) * 12 + today.month - start.month - later
    return max(whole, 0) + 1


def month_day(start: date, n: int) -> date:
    """The day month n falls due: the 28th at latest, so every month has the day."""
    month = start.month - 1 + n - 1
    return date(start.year + month // 12, month % 12 + 1, min(start.day, 28))


async def _bill(
    session: Any, tenant_id: UUID, plan: str, start: date, before: int, today: date
) -> None:
    """Months `before` + 1 onwards; the first of them falls due on `start`."""
    price = pricing().plans[plan]
    last = before + months_started(start, today)
    for n in range(before + 1, min(last, price.months or last) + 1):
        await session.execute(
            ADD,
            {"t": tenant_id, "i": f"month {n}", "a": price.monthly,
             "c": pricing().currency, "d": month_day(start, n - before)},
        )


async def _anchor(session: Any, tenant_id: UUID, plan: str, today: date) -> tuple[date, int]:
    """Where billing counts from. A client who comes back after the months they paid for is
    counted afresh from today, so the months in between are never billed."""
    held = (
        await session.execute(
            text(
                "SELECT started_on, months_before, status FROM subscriptions "
                "WHERE tenant_id = :t"
            ),
            {"t": tenant_id},
        )
    ).first()
    if held is None:
        start, before = today, 0
    else:
        start, before = held.started_on, held.months_before
        billed = await session.scalar(
            text("SELECT count(*) FROM invoices WHERE tenant_id = :t AND item LIKE 'month %'"),
            {"t": tenant_id},
        )
        if held.status == "cancelled" and today >= month_day(start, billed - before + 1):
            start, before = today, billed
    await session.execute(
        text(
            "INSERT INTO subscriptions (tenant_id, plan, started_on, months_before) "
            "VALUES (:t, :p, :d, :b) ON CONFLICT (tenant_id) DO UPDATE "
            "SET plan = :p, status = 'active', started_on = :d, months_before = :b"
        ),
        {"t": tenant_id, "p": plan, "d": start, "b": before},
    )
    return start, before


async def set_plan(
    console: Sessions, tenant_id: UUID, plan: str | None, actor: str, today: date | None = None
) -> None:
    """None cancels. The setup fee is only ever billed once."""
    today = today or date.today()
    async with tenant_session(console, tenant_id) as session:
        if plan is None:
            await session.execute(
                text("UPDATE subscriptions SET status = 'cancelled' WHERE tenant_id = :t"),
                {"t": tenant_id},
            )
        else:
            start, before = await _anchor(session, tenant_id, plan, today)
            await session.execute(
                ADD,
                {"t": tenant_id, "i": "setup", "a": pricing().plans[plan].setup,
                 "c": pricing().currency, "d": today},
            )
            await _bill(session, tenant_id, plan, start, before, today)
        await audit.record(session, tenant_id, actor, "billing.plan", plan or "cancelled")


async def invoice_due(console: Sessions, today: date | None = None) -> None:
    """Daily. Safe to run any number of times."""
    today = today or date.today()
    async with console() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT tenant_id, plan, started_on, months_before FROM subscriptions "
                    "WHERE status = 'active'"
                )
            )
        ).all()
    for row in rows:
        async with tenant_session(console, row.tenant_id) as session:
            await _bill(
                session, row.tenant_id, row.plan, row.started_on, row.months_before, today
            )
