"""Carry out optimiser decisions: pause, or change a budget. Nothing else, and never an unpause.

A change waits for the owner's click (supervised) or is queued at once (autopilot). Either way the
policy engine is asked again just before the write. A budget that no longer is what the decision
saw was changed by hand, and is left alone. Both writes set a final value, so trying again after a
timeout cannot apply one twice.

A pause or a budget cut is urgent. It goes before anything else, no raise runs while one waits to
be retried, an approved one never expires, and whatever stops one, the operator is told.

A change that comes from a recommendation (act.py) is written only where launch.may_act says. One
that `needs` another, the raise in a budget move, waits until that one is applied.
"""

import asyncio
import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text

from core import alerts, audit, policy
from core.contract import ActionKind, ProposedAction, TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import ingest, launch, optimiser, sync
from products.meta_ads.meta.client import (
    AccountRestricted,
    Kind,
    MetaClient,
    MetaError,
    RateLimited,
    Status,
)

log = logging.getLogger(__name__)


# The same rule as urgent(), for queries.
URGENT = (
    "(action->>'name' = 'pause' "
    "OR coalesce((action->>'daily_budget_minor')::bigint < before, false))"
)


def urgent(name: str, budget: int | None, before: int | None) -> bool:
    return name == "pause" or (budget is not None and before is not None and budget < before)


def action_from(data: Mapping[str, Any]) -> ProposedAction:
    return ProposedAction(
        **{**data, "kind": ActionKind(data["kind"]), "locations": tuple(data["locations"])}
    )


async def queue(
    ctx: TenantContext,
    decision_id: UUID,
    action: ProposedAction,
    before: int | None,
    summary: str,
    mode: str,
    expires: datetime,
    recommendation_id: UUID | None = None,
    needs: UUID | None = None,
) -> UUID | None:
    """One open change per target: a newer decision replaces an older one, on the record. A
    raise never replaces an open pause or cut: None then."""
    open_now = (
        await ctx.session.execute(
            text(
                f"SELECT id, summary, {URGENT} AS urgent FROM changes "
                "WHERE status IN ('pending', 'approved') AND action->>'target' = :target"
            ),
            {"target": action.target},
        )
    ).all()
    if not urgent(action.name, action.daily_budget_minor, before):
        if any(c.urgent for c in open_now):
            return None
    for old in open_now:
        await ctx.session.execute(
            text(
                "UPDATE changes SET status = 'expired', error = 'replaced by a newer decision' "
                "WHERE id = :id"
            ),
            {"id": old.id},
        )
        await audit.record(
            ctx.session,
            ctx.tenant_id,
            "optimiser",
            "optimiser.replaced",
            action.target,
            after={"reasons": f"Replaced by a newer decision: {old.summary}"},
        )
    auto = mode == "autopilot"
    made: UUID | None = await ctx.session.scalar(
        text(
            "INSERT INTO changes (tenant_id, decision_id, account_id, action, before, summary, "
            "status, approved_by, expires_at, recommendation_id, needs) VALUES (:t, :d, :a, "
            "CAST(:action AS jsonb), :before, :summary, :status, :by, :expires, :r, :needs) "
            "RETURNING id"
        ),
        {
            "t": ctx.tenant_id,
            "d": decision_id,
            "a": action.account_id,
            "action": json.dumps(asdict(action)),
            "before": before,
            "summary": summary,
            "status": "approved" if auto else "pending",
            "by": "autopilot" if auto else None,
            "expires": expires,
            "r": recommendation_id,
            "needs": needs,
        },
    )
    return made


async def answer(ctx: TenantContext, change_id: UUID, approve: bool, user: str) -> bool:
    """The click covers exactly the stored action."""
    action: Any = await ctx.session.scalar(
        text(
            "SELECT action FROM changes WHERE id = :id AND status = 'pending' "
            "AND expires_at > now() FOR UPDATE"
        ),
        {"id": change_id},
    )
    if action is None:
        return False
    await ctx.session.execute(
        text("UPDATE changes SET status = :s, approved_hash = :h, approved_by = :u WHERE id = :id"),
        {
            "s": "approved" if approve else "rejected",
            "h": policy.action_hash(action_from(action)) if approve else None,
            "u": user,
            "id": change_id,
        },
    )
    step = "approved" if approve else "rejected"
    await audit.record(ctx.session, ctx.tenant_id, user, f"change.{step}", str(change_id))
    return True


class Stale(Exception): ...


class Stopped(Exception): ...


async def _apply(
    app: Sessions,
    tenant_id: UUID,
    client: MetaClient,
    change: Mapping[str, Any],
    now: datetime,
    config: policy.PolicyConfig,
) -> None:
    action = action_from(change["action"])
    pause = action.name == "pause"
    async with tenant_session(app, tenant_id) as session:
        kind = await session.scalar(
            text("SELECT kind FROM ad_objects WHERE meta_id = :id"), {"id": action.target}
        )
    if kind is None:
        raise Stale("it is no longer in the ad account")
    current = await client.get(Kind(kind), action.target)
    budget = current.details.get("daily_budget_minor")
    done = (
        current.status is Status.PAUSED if pause else budget == action.daily_budget_minor
    )  # an earlier try got through
    if not done:
        if not pause and budget != change["before"]:
            raise Stale("the budget was changed by hand, so we left it")
        async with tenant_session(app, tenant_id) as session:
            ctx = TenantContext(tenant_id, session)
            snapshot = await optimiser.snapshot(ctx, now)
            snapshot = replace(snapshot, approved_hash=change["approved_hash"])
            verdict = await policy.decide(ctx, action, snapshot, config)
        if isinstance(verdict, policy.Denied):
            raise Stopped(", ".join(verdict.reasons))
        await asyncio.sleep(config.write_pace_seconds)
        if pause:
            await client.set_status(action.target, Status.PAUSED)
        else:
            assert action.daily_budget_minor is not None
            await client.set_budget(action.target, action.daily_budget_minor)
        after = await client.get(Kind(kind), action.target)
        if pause and after.status is not Status.PAUSED:
            raise Stopped("Meta did not pause it")
        if not pause and after.details.get("daily_budget_minor") != action.daily_budget_minor:
            raise Stopped("Meta shows a different budget")
    expected: dict[str, Any]
    async with tenant_session(app, tenant_id) as session:
        # Our copy must show this now: the next change is judged against it.
        if pause:
            await session.execute(
                text(
                    "UPDATE ad_objects SET status = 'PAUSED', effective_status = 'PAUSED' "
                    "WHERE meta_id = :id"
                ),
                {"id": action.target},
            )
            expected = {"status": "PAUSED"}
        else:
            await session.execute(
                text(
                    "UPDATE ad_objects SET daily_budget = :b, budget_changed_at = :now "
                    "WHERE meta_id = :id"
                ),
                {"b": action.daily_budget_minor, "now": now, "id": action.target},
            )
            expected = {"daily_budget_minor": action.daily_budget_minor}
        # The reconciler compares with this, so our own change is not reported as a hand edit.
        await session.execute(
            text("UPDATE desired_objects SET spec = spec || CAST(:s AS jsonb) WHERE meta_id = :id"),
            {"s": json.dumps(expected), "id": action.target},
        )
        await session.execute(
            text("UPDATE ad_accounts SET consecutive_errors = 0 WHERE external_id = :a"),
            {"a": action.account_id},
        )
        await session.execute(
            text("UPDATE changes SET applied_at = :now WHERE id = :id"),
            {"now": now, "id": change["id"]},
        )
        if not done:
            await audit.record(
                session,
                tenant_id,
                "optimiser",
                "meta.write",
                action.target,
                after={"did": action.name},
            )


async def _finish(
    app: Sessions, tenant_id: UUID, change: Mapping[str, Any], status: str, why: str | None
) -> None:
    async with tenant_session(app, tenant_id) as session:
        await session.execute(
            text("UPDATE changes SET status = :s, error = :e WHERE id = :id"),
            {"s": status, "e": why, "id": change["id"]},
        )
        summary = change["summary"]
        reasons = summary if status == "applied" else f"Not done ({why}): {summary}"
        await audit.record(
            session,
            tenant_id,
            "optimiser",
            f"optimiser.{status}",
            change["action"]["target"],
            after={"reasons": reasons},
        )
    action = change["action"]
    if status in ("blocked", "failed") and urgent(
        action["name"], action["daily_budget_minor"], change["before"]
    ):
        await alerts.operator(
            "A pause or budget cut was not done",
            f"Tenant {tenant_id}, {action['target']}: {why}. {summary}",
        )


async def _overdue(app: Sessions, tenant_id: UUID, now: datetime) -> None:
    """Drop what waited too long, except approved pauses and cuts: those are still done. Nothing
    urgent passes its time without a word to the operator."""
    told: list[tuple[str, str]] = []  # subject, detail
    async with tenant_session(app, tenant_id) as session:
        late = await session.execute(
            text(
                f"SELECT id, status, summary, action->>'target' AS target, {URGENT} AS urgent "
                "FROM changes WHERE status IN ('pending', 'approved') AND expires_at <= :now"
            ),
            {"now": now},
        )
        for row in late.all():
            keep = row.urgent and row.status == "approved"
            step = "overdue" if keep else "expired"
            if keep and await session.scalar(
                text("SELECT 1 FROM audit_log WHERE action = 'optimiser.overdue' AND target = :i"),
                {"i": str(row.id)},
            ):
                continue
            if not keep:
                await session.execute(
                    text(
                        "UPDATE changes SET status = 'expired', error = 'nobody answered in time' "
                        "WHERE id = :id"
                    ),
                    {"id": row.id},
                )
            await audit.record(
                session,
                tenant_id,
                "optimiser",
                f"optimiser.{step}",
                str(row.id),
                after={"reasons": f"{step.title()}: {row.summary}"},
            )
            if row.urgent:
                subject = (
                    "A pause or budget cut is overdue"
                    if keep
                    else "A pause or budget cut expired unanswered"
                )
                told.append((subject, f"Tenant {tenant_id}, {row.target}: {row.summary}"))
    for subject, detail in told:
        await alerts.operator(subject, detail)


async def _left_over(app: Sessions, tenant_id: UUID) -> None:
    """The other half was not done: money that was not freed is not spent either."""
    async with tenant_session(app, tenant_id) as session:
        rows = await session.execute(
            text(
                "SELECT c.* FROM changes c JOIN changes n ON n.id = c.needs "
                "WHERE c.status IN ('pending', 'approved') "
                "AND n.status NOT IN ('pending', 'approved', 'applied')"
            )
        )
        found = [dict(r._mapping) for r in rows]
    for change in found:
        await _finish(app, tenant_id, change, "blocked", "the cut that pays for it was not done")


async def run(app: Sessions, tenant_id: UUID, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    # Stops and cuts first. While one waits to be retried, nothing else goes ahead of it.
    ready = text(
        "SELECT * FROM changes WHERE status = 'approved' AND not_before <= :now "
        "AND (needs IS NULL OR EXISTS (SELECT FROM changes n WHERE n.id = changes.needs "
        "AND n.status = 'applied')) "
        f"AND ({URGENT} OR NOT EXISTS (SELECT FROM changes w WHERE w.status = 'approved' "
        "AND w.not_before > :now AND (w.action->>'name' = 'pause' "
        "OR coalesce((w.action->>'daily_budget_minor')::bigint < w.before, false)))) "
        f"ORDER BY (action->>'name' <> 'pause'), NOT {URGENT}, created_at"
    )
    await _overdue(app, tenant_id, now)
    await _left_over(app, tenant_id)
    async with tenant_session(app, tenant_id) as session:
        first = (await session.execute(ready, {"now": now})).first()
    if first is None:
        return
    account = first.account_id
    config = policy.load_config()
    # The same one-writer-per-account lock as the launcher.
    async with app() as lock, lock.begin():
        if not await lock.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:a, 2))"), {"a": account}
        ):
            return
        async with tenant_session(app, tenant_id) as session:
            conn = await ingest.connection(TenantContext(tenant_id, session))
            found = [dict(r._mapping) for r in await session.execute(ready, {"now": now})]
        if conn is None or conn.ids.get("ad_account_id") != account:
            for change in found:
                await _finish(app, tenant_id, change, "blocked", "the ad account is disconnected")
            return
        try:
            client = launch.client_for(conn)
        except ingest.NotAllowed as why:
            for change in found:
                await _finish(app, tenant_id, change, "blocked", str(why))
            return
        await sync.sync(app, tenant_id, now)  # judge on fresh spend and budgets
        for change in found:
            try:
                if change["recommendation_id"] and not launch.may_act(conn):
                    raise Stopped("recommendations may not act on this ad account")
                await _apply(app, tenant_id, client, change, now, config)
            except Stale as why:
                await _finish(app, tenant_id, change, "stale", str(why))
            except Stopped as why:
                await _finish(app, tenant_id, change, "blocked", str(why))
            except AccountRestricted:
                log.error("ad account of tenant %s is restricted: writes frozen", tenant_id)
                await launch.freeze(app, tenant_id, account)
                await _finish(app, tenant_id, change, "blocked", "the ad account is restricted")
                return
            except (MetaError, httpx.HTTPError) as error:
                if await launch.failed_write(app, tenant_id, account):
                    log.error("write queue stopped for tenant %s: %s", tenant_id, error)
                    await _finish(app, tenant_id, change, "failed", str(error))
                else:
                    wait = timedelta(minutes=15 if isinstance(error, RateLimited) else 1)
                    log.warning("change will retry for tenant %s: %s", tenant_id, error)
                    async with tenant_session(app, tenant_id) as session:
                        await session.execute(
                            text("UPDATE changes SET not_before = :t, error = :e WHERE id = :id"),
                            {"t": now + wait, "e": str(error), "id": change["id"]},
                        )
                return  # the account's queue waits
            except Exception:
                log.exception("change failed for tenant %s", tenant_id)
                await _finish(app, tenant_id, change, "failed", "something went wrong on our side")
            else:
                await _finish(app, tenant_id, change, "applied", None)
