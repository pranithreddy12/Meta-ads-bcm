"""The operator console (DESIGN section 12). It runs as a database role that can see how every
client is doing but not their leads, contacts, messages or tokens."""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from apps.api.deps import Deletion, erase, get_console, get_sessions, operator_user
from apps.set_mode import set_mode
from core import ai, billing, killswitch
from core.db import Sessions, tenant_session
from products.meta_ads import ingest

router = APIRouter(prefix="/operator", dependencies=[Depends(operator_user)])

# Only columns the console role is granted. AI cost is in millionths of a US dollar.
CLIENTS = text(
    "SELECT t.id, t.name, t.currency, "
    "(SELECT mode FROM product_installs p WHERE p.tenant_id = t.id "
    "AND p.product_key = 'meta_ads') AS mode, "
    "(SELECT status FROM ad_accounts a WHERE a.tenant_id = t.id LIMIT 1) AS account_status, "
    "(SELECT max(consecutive_errors) FROM ad_accounts a WHERE a.tenant_id = t.id) AS errors, "
    "(SELECT max(last_synced_at) FROM ad_accounts a WHERE a.tenant_id = t.id) AS synced_at, "
    "(SELECT count(*) FROM launches l WHERE l.tenant_id = t.id "
    "AND l.status IN ('blocked', 'mismatch', 'failed')) AS stuck_launches, "
    "(SELECT count(*) FROM changes c WHERE c.tenant_id = t.id "
    "AND c.status = 'pending') AS waiting_changes, "
    "(SELECT count(*) FROM dead_letters d WHERE d.tenant_id = t.id "
    "AND d.created_at > now() - interval '7 days') AS dead_letters, "
    "(SELECT count(*) FROM kill_switches k WHERE k.tenant_id = t.id AND k.active) AS stopped, "
    "(SELECT coalesce(sum(coalesce(actual, reserved)), 0) FROM llm_usage u "
    "WHERE u.tenant_id = t.id AND u.created_at >= date_trunc('month', now(), 'UTC'))::bigint "
    "AS ai_micro_usd, "
    "(SELECT coalesce(sum(searches), 0) FROM llm_usage u "
    "WHERE u.tenant_id = t.id AND u.created_at >= date_trunc('month', now(), 'UTC'))::bigint "
    "AS searches, "
    "(SELECT plan FROM subscriptions s WHERE s.tenant_id = t.id AND s.status = 'active') AS plan,"
    " (SELECT coalesce(sum(amount_minor), 0) FROM invoices i WHERE i.tenant_id = t.id "
    "AND i.status = 'paid')::bigint AS paid_minor, "
    "(SELECT coalesce(sum(amount_minor), 0) FROM invoices i WHERE i.tenant_id = t.id "
    "AND i.status = 'due')::bigint AS due_minor, "
    "(SELECT coalesce(json_agg(json_build_object('id', i.id, 'item', i.item, "
    "'amount_minor', i.amount_minor, 'due', i.due) ORDER BY i.due), '[]') "
    "FROM invoices i WHERE i.tenant_id = t.id AND i.status = 'due') AS unpaid, "
    # Billing is in US dollars. Only AI cost is taken off: message cost and support hours
    # are not tracked.
    "((SELECT coalesce(sum(amount_minor), 0) FROM invoices i WHERE i.tenant_id = t.id "
    "AND i.status = 'paid') - (SELECT coalesce(sum(coalesce(actual, reserved)), 0) / 10000 "
    "FROM llm_usage u WHERE u.tenant_id = t.id))::bigint AS margin_usd_minor, "
    "(SELECT coalesce(json_object_agg(p.product_key, p.status), '{}') FROM product_installs p "
    "WHERE p.tenant_id = t.id) AS products "
    "FROM tenants t ORDER BY t.name"
)


@router.get("/clients")
async def clients(console: Sessions = Depends(get_console)) -> list[dict[str, Any]]:
    # ponytail: one query over every client, no paging; page it past a few hundred.
    config = ai.load_config()
    caps = {
        "ai_cap_micro_usd": round(config.monthly_budget_usd * 1_000_000),
        "search_micro_usd": round(config.search_usd * 1_000_000),  # each, included in AI cost
        "search_cap": config.monthly_searches,
    }
    async with console() as session:
        return [{**r._mapping, **caps} for r in await session.execute(CLIENTS)]


class Switch(BaseModel):
    on: bool
    reason: str = Field(min_length=1, max_length=500)
    scope: Literal["global", "product", "account"] = "global"
    target: str = Field("", max_length=100)


@router.post("/kill-switch", status_code=204)
async def kill_switch(body: Switch, console: Sessions = Depends(get_console)) -> None:
    if (body.scope == "global") == bool(body.target):
        raise HTTPException(422, "a product or account switch needs a target; global has none")
    state = "on" if body.on else "off"
    await killswitch.operator(console, state, body.reason, body.scope, body.target)


class Mode(BaseModel):
    mode: Literal["shadow", "supervised", "autopilot"]
    reviewed: bool = False  # the operator has read the decision log; autopilot needs it


@router.post("/tenants/{tenant_id}/mode", status_code=204)
async def mode(
    tenant_id: UUID,
    body: Mode,
    user: str = Depends(operator_user),
    sessions: Sessions = Depends(get_sessions),
    console: Sessions = Depends(get_console),
) -> None:
    try:
        await set_mode(console, sessions, tenant_id, body.mode, user, body.reviewed)
    except (ValueError, ingest.NotAllowed) as error:
        raise HTTPException(409, str(error)) from error


class NewPlan(BaseModel):
    plan: Literal["pilot", "growth", "scale"] | None


@router.put("/tenants/{tenant_id}/plan", status_code=204)
async def plan(
    tenant_id: UUID,
    body: NewPlan,
    user: str = Depends(operator_user),
    console: Sessions = Depends(get_console),
) -> None:
    await billing.set_plan(console, tenant_id, body.plan, user)


@router.post("/invoices/{invoice_id}/paid", status_code=204)
async def paid(invoice_id: UUID, console: Sessions = Depends(get_console)) -> None:
    async with console() as session, session.begin():
        found = await session.scalar(
            text(
                "UPDATE invoices SET status = 'paid', paid_at = now() "
                "WHERE id = :id AND status = 'due' RETURNING id"
            ),
            {"id": invoice_id},
        )
    if not found:
        raise HTTPException(404, "not found")


@router.get("/data-deletions")
async def data_deletions(console: Sessions = Depends(get_console)) -> list[dict[str, Any]]:
    """Meta's deletion requests still to do."""
    query = text(
        "SELECT code, meta_user_id, created_at FROM deletion_requests "
        "WHERE completed_at IS NULL ORDER BY created_at"
    )
    async with console() as session:
        return [dict(r._mapping) for r in await session.execute(query)]


@router.post("/data-deletions/{code}/done", status_code=204)
async def data_deleted(code: str, console: Sessions = Depends(get_console)) -> None:
    async with console() as session, session.begin():
        found = await session.scalar(
            text(
                "UPDATE deletion_requests SET completed_at = now() "
                "WHERE code = :c AND completed_at IS NULL RETURNING code"
            ),
            {"c": code},
        )
    if not found:
        raise HTTPException(404, "not found")


@router.delete("/tenants/{tenant_id}", status_code=204)
async def delete_business(
    tenant_id: UUID,
    body: Deletion,
    user: str = Depends(operator_user),
    sessions: Sessions = Depends(get_sessions),
) -> None:
    """For a deletion request. The same steps as the owner's own delete."""
    await erase(sessions, tenant_id, body, user)


@router.get("/tenants/{tenant_id}/decisions")
async def decisions(
    tenant_id: UUID, console: Sessions = Depends(get_console)
) -> list[dict[str, Any]]:
    """What the optimiser decided for a client in the last two weeks, newest first."""
    query = text(
        "SELECT created_at, rule, target, reason, mode FROM decisions WHERE tenant_id = :t "
        "AND created_at > now() - interval '14 days' ORDER BY created_at DESC LIMIT 100"
    )
    async with console() as session:
        return [dict(r._mapping) for r in await session.execute(query, {"t": tenant_id})]


class ProductSwitch(BaseModel):
    on: bool


@router.put("/tenants/{tenant_id}/products/{product_key}", status_code=204)
async def product_switch(
    tenant_id: UUID,
    product_key: str,
    body: ProductSwitch,
    console: Sessions = Depends(get_console),
) -> None:
    """Off stops the product's jobs for that client, and they cannot turn it back on. Leads and
    events are still recorded. Ads already running keep running: use the stop switch."""
    async with tenant_session(console, tenant_id) as session:
        found = await session.scalar(
            text(
                "UPDATE product_installs SET status = :s "
                "WHERE tenant_id = :t AND product_key = :k RETURNING 1"
            ),
            {"s": "installed" if body.on else "off", "t": tenant_id, "k": product_key},
        )
    if not found:
        raise HTTPException(404, "not found")
