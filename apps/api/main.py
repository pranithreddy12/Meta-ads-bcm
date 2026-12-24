import hashlib
import hmac
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from urllib.parse import parse_qs
from uuid import UUID
from zoneinfo import available_timezones

import anthropic
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from apps.api import onboarding, operator
from apps.api.auth import current_user
from apps.api.deps import MEMBER, OWNER, Deletion, Member, erase, get_console, get_sessions, rows
from apps.watchdog import pause
from core import (
    ai,
    alerts,
    audit,
    brain,
    crm,
    email,
    killswitch,
    mandates,
    niche,
    redact,
    registry,
    storage,
    tenancy,
    website,
)
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.registry import discover
from products.meta_ads import changes, dashboard, launch, sync, webhook
from products.meta_ads.settings import Settings as AdsSettings
from simulator.account import SimulatedAccount
from simulator.login import SimulatedLogin
from simulator.meta import SimulatedMeta

redact.install()
if os.environ.get("META_SIMULATOR") == "1":  # local runs: the button pauses the fake account
    pause.simulated = SimulatedAccount()
    onboarding.simulated_login = SimulatedLogin()
    sync.simulated_account = SimulatedAccount()
    launch.simulated_writer = SimulatedMeta(sync.simulated_account)
if os.environ.get("AI_MODE") == "live":
    ai.backend = ai.claude
app = FastAPI(title="Automation Platform")
app.include_router(onboarding.router)
app.include_router(operator.router)


@app.middleware("http")
async def scrub_replies(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    reply = await call_next(request)
    if not reply.headers.get("content-type", "").startswith("application/json"):
        return reply
    body = b"".join([part async for part in reply.body_iterator])  # type: ignore[attr-defined]
    headers = {k: v for k, v in reply.headers.items() if k != "content-length"}
    return Response(redact.redact(body.decode()), reply.status_code, headers)


@app.get("/healthz")
def healthz() -> dict[str, object]:
    return {"ok": True, "products": sorted(discover())}


class NewTenant(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    timezone: str
    currency: str = Field(pattern=r"^[A-Z]{3}$")

    @field_validator("timezone")
    @classmethod
    def known(cls, value: str) -> str:
        if value not in available_timezones():
            raise ValueError("unknown timezone")
        return value


@app.get("/tenants")
async def my_tenants(
    user: str = Depends(current_user), console: Sessions = Depends(get_console)
) -> list[dict[str, Any]]:
    """The signed-in person's businesses, and nothing about anyone else's."""
    query = text(
        "SELECT t.id, t.name FROM tenants t JOIN memberships m ON m.tenant_id = t.id "
        "WHERE m.clerk_user_id = :u ORDER BY t.name"
    )
    async with console() as session:
        return [dict(r._mapping) for r in await session.execute(query, {"u": user})]


@app.post("/tenants", status_code=201)
async def create_tenant(
    body: NewTenant,
    user: str = Depends(current_user),
    sessions: Sessions = Depends(get_sessions),
) -> dict[str, UUID]:
    return {
        "id": await tenancy.create_tenant(
            sessions, user, body.name, body.timezone, body.currency
        )
    }


@app.get("/tenants/{tenant_id}")
async def get_tenant(m: Member = MEMBER) -> dict[str, Any]:
    [row] = await rows(m, "SELECT id, name, timezone, currency, status FROM tenants")
    return row


@app.delete("/tenants/{tenant_id}", status_code=204)
async def delete_tenant(
    body: Deletion, m: Member = OWNER, sessions: Sessions = Depends(get_sessions)
) -> None:
    await erase(sessions, m.ctx.tenant_id, body, m.user)


class Fact(BaseModel):
    value: Any


@app.get("/tenants/{tenant_id}/brain/facts")
async def facts(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(
        m, "SELECT key, value, source, confirmed_at FROM brain_facts ORDER BY key"
    )


@app.put("/tenants/{tenant_id}/brain/facts/{key}", status_code=204)
async def put_fact(key: str, body: Fact, m: Member = MEMBER) -> None:
    """A fact typed by the client is confirmed. AI drafts (phase 4) arrive unconfirmed."""
    await m.ctx.session.execute(
        text(
            "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, "
            "confirmed_at) VALUES (:t, :k, CAST(:v AS jsonb), 'client', :u, now()) "
            "ON CONFLICT (tenant_id, key) DO UPDATE SET value = CAST(:v AS jsonb), "
            "source = 'client', confirmed_by = :u, confirmed_at = now()"
        ),
        {"t": m.ctx.tenant_id, "k": key, "v": json.dumps(body.value), "u": m.user},
    )
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "brain.fact_set", key)


class NewClaim(BaseModel):
    text: str = Field(min_length=1)
    proof: str = Field(min_length=1)


@app.get("/tenants/{tenant_id}/claims")
async def claims(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(
        m, "SELECT id, text, proof, approved_at, revoked_at FROM claims ORDER BY created_at"
    )


@app.post("/tenants/{tenant_id}/claims", status_code=201)
async def add_claim(body: NewClaim, m: Member = MEMBER) -> dict[str, UUID]:
    claim_id = await m.ctx.session.scalar(
        text("INSERT INTO claims (tenant_id, text, proof) VALUES (:t, :x, :p) RETURNING id"),
        {"t": m.ctx.tenant_id, "x": body.text, "p": body.proof},
    )
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "claim.added", str(claim_id))
    return {"id": claim_id}


@app.post("/tenants/{tenant_id}/claims/{claim_id}/{step}", status_code=204)
async def change_claim(
    claim_id: UUID, step: Literal["approve", "revoke"], m: Member = OWNER
) -> None:
    change = (
        "approved_by = :u, approved_at = now() WHERE approved_at IS NULL AND revoked_at IS NULL"
        if step == "approve"
        else "revoked_at = now() WHERE revoked_at IS NULL"
    )
    found = await m.ctx.session.scalar(
        text(f"UPDATE claims SET {change} AND id = :id RETURNING id"),
        {"id": claim_id, "u": m.user},
    )
    if not found:
        raise HTTPException(404, "not found")
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, f"claim.{step}", str(claim_id))


class Signature(BaseModel):
    terms: mandates.MandateTerms
    signer_name: str = Field(min_length=2)
    accept: Literal[True]


@app.get("/tenants/{tenant_id}/mandates/latest")
async def latest_mandate(m: Member = MEMBER) -> mandates.Mandate:
    mandate = await mandates.latest(m.ctx)
    if mandate is None:
        raise HTTPException(404, "not found")
    return mandate


@app.post("/tenants/{tenant_id}/mandates", status_code=201)
async def sign_mandate(body: Signature, m: Member = OWNER) -> dict[str, int]:
    return {"version": await mandates.sign(m.ctx, body.terms, m.user, body.signer_name)}


class Stop(BaseModel):
    reason: str = "Pause everything"


@app.get("/tenants/{tenant_id}/kill-switches")
async def switches(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(
        m, "SELECT id, scope, target, reason, by_operator FROM kill_switches WHERE active"
    )


@app.post("/tenants/{tenant_id}/kill-switches", status_code=201)
async def pause_everything(
    tenant_id: UUID,
    body: Stop | None = None,
    user: str = Depends(current_user),
    sessions: Sessions = Depends(get_sessions),
) -> dict[str, Any]:
    """Any member may stop; only an owner may start again. The stop is saved first, then the
    ads are paused now. "paused" means Meta said so when read back."""
    async with tenant_session(sessions, tenant_id) as session:
        if await tenancy.role_of(session, tenant_id, user) is None:
            raise HTTPException(404, "not found")
        reason = (body or Stop()).reason
        switch = await killswitch.engage(TenantContext(tenant_id, session), user, reason)
    return {"id": switch, "ads": await pause.pause_ads(sessions, tenant_id)}


@app.post("/tenants/{tenant_id}/kill-switches/{switch_id}/release", status_code=204)
async def release(switch_id: UUID, m: Member = OWNER) -> None:
    if not await killswitch.release(m.ctx, m.user, switch_id):
        raise HTTPException(404, "not found")


@app.get("/tenants/{tenant_id}/audit")
async def audit_log(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(
        m,
        "SELECT created_at, actor, action, target, mandate_version FROM audit_log "
        "ORDER BY created_at DESC LIMIT 200",
    )


class LegalName(BaseModel):
    legal_name: str = Field(min_length=2, max_length=200, pattern=r"^[^\r\n]+$")


@app.put("/tenants/{tenant_id}/legal-name", status_code=204)
async def set_legal_name(body: LegalName, m: Member = OWNER) -> None:
    await m.ctx.session.execute(
        text("UPDATE tenants SET legal_name = :n WHERE id = :id"),
        {"n": body.legal_name, "id": m.ctx.tenant_id},
    )
    await audit.record(
        m.ctx.session, m.ctx.tenant_id, m.user, "tenant.legal_name", str(m.ctx.tenant_id)
    )


@app.post("/tenants/{tenant_id}/products/{product_key}", status_code=204)
async def install_product(
    product_key: str,
    m: Member = OWNER,
    sessions: Sessions = Depends(get_sessions),
) -> None:
    product = discover().get(product_key)
    if product is None:
        raise HTTPException(404, "not found")
    await registry.install(sessions, m.ctx.tenant_id, product)
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "product.installed", product_key)


@app.get("/tenants/{tenant_id}/leads")
async def leads(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(
        m,
        "SELECT l.id, l.created_at, l.score, l.score IS NULL AS needs_review, "
        "c.name, c.email, c.phone FROM leads l "
        "JOIN contacts c ON c.id = l.contact_id ORDER BY l.created_at DESC LIMIT 200",
    )


@app.get("/tenants/{tenant_id}/leads/{lead_id}")
async def lead(lead_id: UUID, m: Member = MEMBER) -> dict[str, Any]:
    found = await crm.get_lead(m.ctx, lead_id)
    if found is None:
        raise HTTPException(404, "not found")
    return found


class Stage(BaseModel):
    stage: Literal["new", "contacted", "qualified", "booked", "won", "lost"]


@app.post("/tenants/{tenant_id}/leads/{lead_id}/stage", status_code=204)
async def set_stage(lead_id: UUID, body: Stage, m: Member = MEMBER) -> None:
    if await crm.get_lead(m.ctx, lead_id) is None:
        raise HTTPException(404, "not found")
    await crm.set_stage(m.ctx, lead_id, body.stage, m.user)


@app.get("/tenants/{tenant_id}/dashboard")
async def get_dashboard(
    days: int = Query(7, ge=1, le=28), m: Member = MEMBER
) -> dict[str, Any]:
    summary = await dashboard.summary(m.ctx, days)
    return {**summary, "ads_paused": await pause.state(m.ctx.session)}


@app.put("/tenants/{tenant_id}/meta-ads/settings", status_code=204)
async def ads_settings(body: AdsSettings, m: Member = OWNER) -> None:
    updated = await m.ctx.session.scalar(
        text(
            "UPDATE product_installs SET settings = CAST(:s AS jsonb) "
            "WHERE product_key = 'meta_ads' RETURNING id"
        ),
        {"s": body.model_dump_json()},
    )
    if not updated:
        raise HTTPException(409, "meta_ads is not installed")
    await audit.record(
        m.ctx.session,
        m.ctx.tenant_id,
        m.user,
        "meta_ads.settings",
        "meta_ads",
        after=body.model_dump(),
    )


class Website(BaseModel):
    url: str = Field(max_length=500)


@app.post("/tenants/{tenant_id}/brain/read-website")
async def read_website(
    body: Website, m: Member = OWNER, sessions: Sessions = Depends(get_sessions)
) -> dict[str, int]:
    """Drafts only: the client confirms facts and approves claims before anything uses them."""
    try:
        return await brain.draft_from_website(sessions, m.ctx.tenant_id, body.url, m.user)
    except website.Blocked as error:
        raise HTTPException(422, str(error)) from error
    except ai.OverBudget as error:
        raise HTTPException(429, str(error)) from error
    except (ai.AIError, httpx.HTTPError, anthropic.AnthropicError) as error:
        raise HTTPException(502, "could not read that website") from error


@app.put("/tenants/{tenant_id}/brand-assets/logo", status_code=204)
async def put_logo(request: Request, m: Member = OWNER) -> None:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > 1_000_000:
            raise HTTPException(413, "a logo is at most 1 MB")
    kind = storage.image_type(bytes(data))
    if not kind:
        raise HTTPException(415, "PNG or JPEG only")
    sha = hashlib.sha256(data).hexdigest()
    key = storage.tenant_key(m.ctx.tenant_id, "logo", sha)
    await storage.store().put(key, bytes(data), kind)
    await m.ctx.session.execute(
        text(
            "INSERT INTO brand_assets (tenant_id, kind, storage_key, sha256) "
            "VALUES (:t, 'logo', :k, :s)"
        ),
        {"t": m.ctx.tenant_id, "k": key, "s": sha},
    )
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "brand.logo_set", sha)


class NewPlan(BaseModel):
    ads: int = Field(5, ge=1, le=10)


@app.post("/tenants/{tenant_id}/meta-ads/plans", status_code=202)
async def request_ads(body: NewPlan, m: Member = OWNER) -> dict[str, UUID]:
    installed = await m.ctx.session.scalar(
        text("SELECT 1 FROM product_installs WHERE product_key = 'meta_ads'")
    )
    if not installed:
        raise HTTPException(409, "meta_ads is not installed")
    plan_id = await m.ctx.session.scalar(
        text("INSERT INTO ad_plans (tenant_id, ads) VALUES (:t, :n) RETURNING id"),
        {"t": m.ctx.tenant_id, "n": body.ads},
    )
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "ads.requested", str(plan_id))
    return {"id": plan_id}


@app.get("/tenants/{tenant_id}/meta-ads/plans")
async def ad_plans(m: Member = MEMBER) -> list[dict[str, Any]]:
    plans = await rows(
        m,
        "SELECT id, status, error, content, created_at FROM ad_plans "
        "ORDER BY created_at DESC LIMIT 20",
    )
    ads = await rows(
        m,
        "SELECT id, plan_id, content, verdict, reasons, image_key IS NOT NULL AS has_image "
        "FROM creatives ORDER BY created_at",
    )
    return [{**p, "creatives": [a for a in ads if a["plan_id"] == p["id"]]} for p in plans]


@app.get("/tenants/{tenant_id}/meta-ads/creatives/{creative_id}/image")
async def creative_image(creative_id: UUID, m: Member = MEMBER) -> Response:
    key = await m.ctx.session.scalar(
        text("SELECT image_key FROM creatives WHERE id = :id"), {"id": creative_id}
    )
    if not key:
        raise HTTPException(404, "not found")
    return Response(await storage.store().get(key), media_type="image/png")


async def _question_pack(m: Member) -> tuple[niche.NichePack, dict[str, Any]]:
    facts = await brain.confirmed_facts(m.ctx)
    pack = await niche.latest(m.ctx, str(facts.get("niche_pack", "")))
    if pack is None:
        raise HTTPException(409, "choose an industry pack first")
    return pack, facts


@app.get("/tenants/{tenant_id}/meta-ads/lead-questions")
async def lead_questions(m: Member = MEMBER) -> dict[str, Any]:
    pack, facts = await _question_pack(m)
    return {
        "available": [
            {"key": q.key, "label": q.label, "required": q.key in launch.scored(pack)}
            for q in pack.form_questions
        ],
        "chosen": [q.key for q in launch.asked(pack, facts)],
    }


class Questions(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=3)


@app.put("/tenants/{tenant_id}/meta-ads/lead-questions", status_code=204)
async def choose_questions(body: Questions, m: Member = OWNER) -> None:
    pack, _ = await _question_pack(m)
    offered = {q.key for q in pack.form_questions}
    if len(set(body.keys)) != len(body.keys) or not offered.issuperset(body.keys):
        raise HTTPException(422, "pick up to three different questions from the list")
    if not launch.scored(pack) <= set(body.keys):
        raise HTTPException(422, "lead scoring needs the questions marked as required")
    await put_fact("lead_questions", Fact(value=body.keys), m)


class NewLaunch(BaseModel):
    plan_id: UUID
    daily_budget_minor: int = Field(gt=0, le=100_000_000)
    # Only used when the rules cannot tell; the refusal says so.
    special_ad_category: Literal["NONE", "EMPLOYMENT"] | None = None


@app.post("/tenants/{tenant_id}/meta-ads/launches", status_code=202)
async def request_launch(body: NewLaunch, m: Member = OWNER) -> dict[str, UUID]:
    """The owner's click is the approval. The amount is theirs; no model chooses it."""
    try:
        return {
            "id": await launch.request(
                m.ctx, body.plan_id, body.daily_budget_minor, m.user, body.special_ad_category
            )
        }
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except IntegrityError as error:
        raise HTTPException(409, "that plan is already launching or live") from error


@app.get("/tenants/{tenant_id}/meta-ads/launches")
async def launches(m: Member = MEMBER) -> list[dict[str, Any]]:
    found = await rows(
        m,
        "SELECT id, plan_id, status, error, daily_budget, created_at FROM launches "
        "ORDER BY created_at DESC LIMIT 20",
    )
    objects = await rows(
        m, "SELECT launch_id, kind, meta_id, drift FROM desired_objects ORDER BY seq"
    )
    return [{**x, "objects": [o for o in objects if o["launch_id"] == x["id"]]} for x in found]


@app.post("/tenants/{tenant_id}/meta-ads/launches/{launch_id}/retry", status_code=204)
async def retry_launch(launch_id: UUID, m: Member = OWNER) -> None:
    if not await launch.retry(m.ctx, launch_id, m.user):
        raise HTTPException(404, "not found")


@app.get("/tenants/{tenant_id}/meta-ads/changes")
async def pending_changes(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(
        m,
        "SELECT id, summary, before, action->>'daily_budget_minor' AS after, "
        "action->>'name' AS name, expires_at FROM changes "
        "WHERE status = 'pending' AND expires_at > now() ORDER BY created_at",
    )


@app.post("/tenants/{tenant_id}/meta-ads/changes/{change_id}/{step}", status_code=204)
async def answer_change(
    change_id: UUID, step: Literal["approve", "reject"], m: Member = OWNER
) -> None:
    if not await changes.answer(m.ctx, change_id, step == "approve", m.user):
        raise HTTPException(404, "not found")


# ---- public: Meta webhook and unsubscribe ----


@app.get("/webhooks/meta", response_class=PlainTextResponse)
async def verify_webhook(request: Request) -> str:
    query = request.query_params
    expected = os.environ.get("META_VERIFY_TOKEN")
    if (
        not expected
        or query.get("hub.mode") != "subscribe"
        or query.get("hub.verify_token") != expected
    ):
        raise HTTPException(403, "forbidden")
    return query.get("hub.challenge", "")


@app.post("/webhooks/meta")
async def meta_webhook(
    request: Request,
    x_hub_signature_256: str = Header(""),
    sessions: Sessions = Depends(get_sessions),
) -> dict[str, bool]:
    secret = os.environ.get("META_APP_SECRET")
    if not secret:
        raise HTTPException(503, "webhook not configured")
    body = await request.body()
    if not webhook.valid_signature(secret, body, x_hub_signature_256):
        raise HTTPException(401, "bad signature")
    await webhook.accept(sessions, body)
    return {"ok": True}


@app.post("/meta/data-deletion")
async def data_deletion(
    request: Request, sessions: Sessions = Depends(get_sessions)
) -> dict[str, str]:
    """Meta calls this when a person who logged in with Facebook asks for their data to be
    deleted. It is written down for the operator, who completes it."""
    secret, base = os.environ.get("META_APP_SECRET"), os.environ.get("PUBLIC_URL")
    if not secret or not base:
        raise HTTPException(503, "not configured")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > 10_000:
            raise HTTPException(413, "too large")
    form = parse_qs(body.decode("ascii", "replace"))
    signed_request = form.get("signed_request", [""])[0]
    user_id = webhook.deletion_user(secret, signed_request)
    if user_id is None:
        raise HTTPException(401, "bad signature")
    # The same request always gets the same code, so a replay changes nothing.
    code = hmac.new(secret.encode(), signed_request.encode(), hashlib.sha256).hexdigest()[:32]
    async with sessions() as session, session.begin():
        new = await session.scalar(
            text(
                "INSERT INTO deletion_requests (code, meta_user_id) VALUES (:c, :u) "
                "ON CONFLICT (code) DO NOTHING RETURNING code"
            ),
            {"c": code, "u": user_id},
        )
    if new:
        await alerts.operator("Meta data deletion request", f"Complete it in the console: {code}")
    return {"url": f"{base.rstrip('/')}/meta/data-deletion/{code}", "confirmation_code": code}


@app.get("/meta/data-deletion/{code}", response_class=PlainTextResponse)
async def deletion_status(code: str, sessions: Sessions = Depends(get_sessions)) -> str:
    async with sessions() as session:
        found = (
            await session.execute(
                text("SELECT completed_at FROM deletion_requests WHERE code = :c"), {"c": code}
            )
        ).first()
    if found is None:
        raise HTTPException(404, "not found")
    if found.completed_at:
        return f"Your data deletion request was completed on {found.completed_at:%Y-%m-%d}."
    return "Your data deletion request was received. We complete it within 30 days."


def signed(tenant_id: UUID, contact_id: UUID, signature: str) -> None:
    expected = email.unsubscribe_signature(tenant_id, contact_id)
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise HTTPException(404, "not found")


@app.get("/u/{tenant}/{contact}/{signature}", response_class=HTMLResponse)
async def unsubscribe_page(tenant: UUID, contact: UUID, signature: str) -> str:
    """A click only shows the button: mail scanners follow links."""
    signed(tenant, contact, signature)
    return '<form method="post"><button>Unsubscribe me</button></form>'


@app.post("/u/{tenant}/{contact}/{signature}", response_class=HTMLResponse)
async def unsubscribe(
    tenant: UUID,
    contact: UUID,
    signature: str,
    sessions: Sessions = Depends(get_sessions),
) -> str:
    signed(tenant, contact, signature)
    async with tenant_session(sessions, tenant) as session:
        address = await session.scalar(
            text("SELECT email FROM contacts WHERE id = :id"), {"id": contact}
        )
        if address:
            await crm.suppress(TenantContext(tenant, session), "email", address, "unsubscribed")
    return "<p>You are unsubscribed.</p>"
