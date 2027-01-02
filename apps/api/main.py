import hashlib
import hmac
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
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from apps.api import onboarding, operator, team
from apps.api.auth import current_user
from apps.api.deps import MEMBER, OWNER, Deletion, Member, erase, get_console, get_sessions, rows
from apps.watchdog import pause
from core import (
    ai,
    alerts,
    audit,
    brain,
    business,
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
from products.meta_ads import (
    act,
    advise,
    changes,
    dashboard,
    launch,
    learn,
    posts,
    reels,
    research,
    strategy,
    sync,
    turns,
    webhook,
)
from products.meta_ads.settings import Settings as AdsSettings
from simulator.account import SimulatedAccount
from simulator.login import SimulatedLogin
from simulator.meta import SimulatedMeta
from simulator.page import SimulatedPage

redact.install()
email.require_real_mail()
if os.environ.get("META_SIMULATOR") == "1":  # local runs: the button pauses the fake account
    pause.simulated = SimulatedAccount()
    onboarding.simulated_login = SimulatedLogin()
    sync.simulated_account = SimulatedAccount()
    launch.simulated_writer = SimulatedMeta(sync.simulated_account)
    posts.publisher = SimulatedPage()
if os.environ.get("AI_MODE") == "live":
    ai.backend = ai.claude
app = FastAPI(title="Automation Platform")
app.include_router(onboarding.router)
app.include_router(operator.router)
app.include_router(team.router)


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
        "id": await tenancy.create_tenant(sessions, user, body.name, body.timezone, body.currency)
    }


@app.get("/tenants/{tenant_id}")
async def get_tenant(m: Member = MEMBER) -> dict[str, Any]:
    [row] = await rows(m, "SELECT id, name, timezone, currency, status FROM tenants")
    return {**row, "role": m.role}


@app.delete("/tenants/{tenant_id}", status_code=204)
async def delete_tenant(
    body: Deletion, m: Member = OWNER, sessions: Sessions = Depends(get_sessions)
) -> None:
    await erase(sessions, m.ctx.tenant_id, body, m.user)


class Fact(BaseModel):
    value: Any


@app.get("/tenants/{tenant_id}/brain/facts")
async def facts(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(m, "SELECT key, value, source, confirmed_at FROM brain_facts ORDER BY key")


@app.put("/tenants/{tenant_id}/brain/facts/{key}", status_code=204)
async def put_fact(key: str, body: Fact, m: Member = OWNER) -> None:
    """A fact typed by the owner is confirmed, and ads are written from it.
    AI drafts (phase 4) arrive unconfirmed."""
    if key == brain.ECONOMICS:
        try:
            body = Fact(value=brain.Economics.model_validate(body.value).model_dump())
        except ValidationError as error:
            raise HTTPException(422, "check those business numbers") from error
    if key == brain.NOTES and not (
        isinstance(body.value, str) and len(body.value) <= brain.LONGEST_NOTES
    ):
        raise HTTPException(422, f"notes are text of at most {brain.LONGEST_NOTES} characters")
    if key == business.KEY:
        raise HTTPException(422, "change these on the Business settings page")
    await brain.set_fact(m.ctx, key, body.value, m.user)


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
    settings = await business.load(m.ctx)
    if settings and settings.area != body.terms.area:
        raise HTTPException(409, "the limits must name the area in your business settings")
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
        "SELECT a.created_at, a.actor, m.name, a.action, a.target, a.mandate_version "
        "FROM audit_log a LEFT JOIN memberships m ON m.clerk_user_id = a.actor "
        "ORDER BY a.created_at DESC LIMIT 200",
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
        "c.name, c.email, c.phone, ARRAY(SELECT DISTINCT channel FROM consents s "
        "WHERE s.contact_id = c.id ORDER BY 1) AS agreed_to FROM leads l "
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
    reason: str | None = Field(default=None, max_length=20)
    value_minor: int | None = Field(default=None, gt=0, le=100_000_000_000)


@app.post("/tenants/{tenant_id}/leads/{lead_id}/stage", status_code=204)
async def set_stage(lead_id: UUID, body: Stage, m: Member = MEMBER) -> None:
    if await crm.get_lead(m.ctx, lead_id) is None:
        raise HTTPException(404, "not found")
    try:
        await crm.set_stage(
            m.ctx, lead_id, body.stage, m.user, reason=body.reason, value_minor=body.value_minor
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.get("/tenants/{tenant_id}/dashboard")
async def get_dashboard(days: int = Query(7, ge=1, le=28), m: Member = MEMBER) -> dict[str, Any]:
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


@app.get("/tenants/{tenant_id}/research")
async def get_research(m: Member = MEMBER) -> dict[str, Any]:
    runs = await rows(
        m,
        "SELECT status, kept, dropped, error, created_at FROM research_runs "
        "ORDER BY created_at DESC LIMIT 1",
    )
    findings = await rows(
        m,
        "SELECT id, topic, competitor, statement, kind, source, source_dated, quote, seen_on, "
        "expires_on, entered_by = 'ai' AS by_ai FROM findings WHERE expires_on > current_date "
        "ORDER BY topic, competitor NULLS LAST, kind, created_at",
    )
    return {"last_run": runs[0] if runs else None, "findings": findings}


@app.post("/tenants/{tenant_id}/research", status_code=202)
async def request_research(m: Member = OWNER) -> dict[str, UUID]:
    installed = await m.ctx.session.scalar(
        text("SELECT 1 FROM product_installs WHERE product_key = 'meta_ads'")
    )
    if not installed:
        raise HTTPException(409, "meta_ads is not installed")
    made = await research.request(m.ctx, m.user)
    if made is None:
        raise HTTPException(409, "already looking: try again when it has finished")
    return {"id": made}


@app.post("/tenants/{tenant_id}/research/findings", status_code=201)
async def add_finding(body: research.Seen, m: Member = MEMBER) -> dict[str, UUID]:
    return {"id": await research.add(m.ctx, body, m.user)}


@app.delete("/tenants/{tenant_id}/research/findings/{finding_id}", status_code=204)
async def remove_finding(finding_id: UUID, m: Member = MEMBER) -> None:
    """No longer used or shown. It stays on record for anything already based on it."""
    found = await m.ctx.session.scalar(
        text(
            "UPDATE findings SET expires_on = current_date WHERE id = :id "
            "AND expires_on > current_date RETURNING id"
        ),
        {"id": finding_id},
    )
    if not found:
        raise HTTPException(404, "not found")
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "finding.removed", str(found))


@app.get("/tenants/{tenant_id}/strategy")
async def get_strategy(m: Member = MEMBER) -> dict[str, Any]:
    return await strategy.shown(m.ctx)


@app.post("/tenants/{tenant_id}/strategy", status_code=202)
async def request_strategy(m: Member = OWNER) -> dict[str, UUID]:
    installed = await m.ctx.session.scalar(
        text("SELECT 1 FROM product_installs WHERE product_key = 'meta_ads'")
    )
    if not installed:
        raise HTTPException(409, "meta_ads is not installed")
    if missing := (await strategy.known(m.ctx)).missing:
        raise HTTPException(409, f"we need these first: {'; '.join(missing)}")
    made = await strategy.request(m.ctx, m.user)
    if made is None:
        raise HTTPException(409, "already working on a plan")
    return {"id": made}


@app.get("/tenants/{tenant_id}/turns")
async def get_turns(m: Member = MEMBER) -> dict[str, Any]:
    return await turns.shown(m.ctx)


@app.post("/tenants/{tenant_id}/turns", status_code=202)
async def think_now(m: Member = OWNER) -> None:
    """One turn of the brain. It picks a step and carries out what the mode allows, which on
    autopilot includes launching and publishing."""
    if ai.backend is None:
        raise HTTPException(409, "AI is off")
    installed = await m.ctx.session.scalar(
        text("SELECT 1 FROM product_installs WHERE product_key = 'meta_ads'")
    )
    if not installed:
        raise HTTPException(409, "meta_ads is not installed")
    if await turns.ask_to_think(m.ctx, m.user) is None:
        raise HTTPException(409, "already thinking, or it has looked often enough today")


class Choice(BaseModel):
    option: int = Field(ge=0, le=2)


@app.post("/tenants/{tenant_id}/strategy/{strategy_id}/choose", status_code=204)
async def choose_strategy(strategy_id: UUID, body: Choice, m: Member = OWNER) -> None:
    """Sets the target cost per lead the rules use. It starts, stops and spends nothing."""
    try:
        await strategy.choose(m.ctx, strategy_id, body.option, m.user)
    except LookupError as error:
        raise HTTPException(404, "not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


class NewPost(BaseModel):
    body: str = Field(min_length=1, max_length=posts.LONGEST)
    publish_at: AwareDatetime
    reel_id: UUID | None = None


class PostApproval(BaseModel):
    body: str | None = Field(default=None, min_length=1, max_length=posts.LONGEST)
    publish_at: AwareDatetime | None = None


@app.get("/tenants/{tenant_id}/posts")
async def get_posts(m: Member = MEMBER) -> dict[str, object]:
    return await posts.shown(m.ctx)


@app.get("/tenants/{tenant_id}/messages")
async def get_messages(m: Member = OWNER) -> dict[str, Any]:
    try:
        return await posts.messages(m.ctx)
    except posts.Unreadable as error:
        raise HTTPException(409, str(error)) from error


@app.post("/tenants/{tenant_id}/posts", status_code=201)
async def add_post(body: NewPost, m: Member = OWNER) -> dict[str, UUID]:
    try:
        made = await posts.add(m.ctx, body.body, body.publish_at, m.user, body.reel_id)
    except LookupError as error:
        raise HTTPException(404, "not found") from error
    return {"id": made}


@app.post("/tenants/{tenant_id}/posts/write", status_code=202)
async def write_posts(m: Member = OWNER) -> None:
    if not await posts.want(m.ctx):
        raise HTTPException(409, "choose a plan first, or wait for the posts being written")


@app.post("/tenants/{tenant_id}/posts/{post_id}/approve", status_code=204)
async def approve_post(post_id: UUID, body: PostApproval, m: Member = OWNER) -> None:
    if not await posts.approve(m.ctx, post_id, body.body, body.publish_at, m.user):
        raise HTTPException(404, "not found")


@app.post("/tenants/{tenant_id}/posts/{post_id}/cancel", status_code=204)
async def cancel_post(post_id: UUID, m: Member = OWNER) -> None:
    if not await posts.cancel(m.ctx, post_id, m.user):
        raise HTTPException(404, "not found")


@app.get("/tenants/{tenant_id}/recommendations")
async def get_recommendations(m: Member = MEMBER) -> dict[str, Any]:
    return {**await advise.shown(m.ctx), **await act.shown(m.ctx)}


@app.post("/tenants/{tenant_id}/recommendations", status_code=202)
async def request_recommendations(m: Member = OWNER) -> dict[str, UUID]:
    if not await m.ctx.session.scalar(text("SELECT 1 FROM ad_accounts LIMIT 1")):
        raise HTTPException(409, "connect your ad account first")
    made = await advise.request(m.ctx, m.user)
    if made is None:
        raise HTTPException(409, "already looking at your account")
    return {"id": made}


class Opinion(BaseModel):
    agree: bool


@app.post("/tenants/{tenant_id}/recommendations/{recommendation_id}/answer", status_code=204)
async def answer_recommendation(recommendation_id: UUID, body: Opinion, m: Member = OWNER) -> None:
    """Writes down what the client thinks. It changes no ad, budget or setting. "Not for us"
    also drops new ads that do not run yet."""
    if not await advise.answer(m.ctx, recommendation_id, body.agree, m.user):
        raise HTTPException(404, "not found")
    if not body.agree:
        await act.decline(m.ctx, recommendation_id)


@app.get("/tenants/{tenant_id}/review")
async def get_review(m: Member = MEMBER) -> dict[str, Any]:
    """The weekly review: what happened, why, and what happens next."""
    return await learn.review(m.ctx)


class Approval(BaseModel):
    offer: str | None = None  # change_offer: one the client has signed for
    questions: list[str] | None = Field(None, min_length=1, max_length=3)  # change_form
    test: bool = False  # keep the old ads on beside the new ones until one side clearly wins


@app.post("/tenants/{tenant_id}/recommendations/{recommendation_id}/approve", status_code=204)
async def approve_recommendation(
    recommendation_id: UUID, body: Approval, m: Member = OWNER
) -> None:
    """Carries it out, on the simulated account only. Anywhere else it is refused."""
    try:
        if body.questions:
            await choose_questions(Questions(keys=body.questions), m)
        await act.start(m.ctx, recommendation_id, m.user, body.offer, test=body.test)
    except LookupError as error:
        raise HTTPException(404, "not found") from error
    except act.Refused as error:
        raise HTTPException(409, str(error)) from error


@app.post("/tenants/{tenant_id}/recommendations/{recommendation_id}/publish", status_code=204)
async def publish_new_ads(recommendation_id: UUID, m: Member = OWNER) -> None:
    """The owner has seen the new ads. The click covers exactly those."""
    try:
        await act.publish(m.ctx, recommendation_id, m.user)
    except LookupError as error:
        raise HTTPException(404, "not found") from error
    except act.Refused as error:
        raise HTTPException(409, str(error)) from error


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


# ponytail: a file is held in memory while it is checked and stored. Stream to storage if several
# clients upload large clips at once.
MEDIA_LIMITS = {"photo": 25 * 2**20, "clip": 200 * 2**20}
MEDIA_MOST = 100  # [A] files per client, so one account cannot fill the disk


@app.put("/tenants/{tenant_id}/media", status_code=201)
async def add_media(
    request: Request,
    name: str = "",
    rights: bool = False,
    m: Member = OWNER,
) -> dict[str, UUID]:
    if not rights:
        raise HTTPException(422, "confirm that you may use this file and everyone in it")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > max(MEDIA_LIMITS.values()):
            raise HTTPException(413, "that file is too large")
    content_type = storage.media_type(bytes(data[:16]))
    if not content_type:
        raise HTTPException(415, "photos: PNG, JPEG or WebP. Clips: MP4, MOV or WebM")
    kind = "photo" if content_type.startswith("image/") else "clip"
    if len(data) > MEDIA_LIMITS[kind]:
        raise HTTPException(413, f"a {kind} is at most {MEDIA_LIMITS[kind] // 2**20} MB")
    sha = hashlib.sha256(data).hexdigest()
    key = storage.tenant_key(m.ctx.tenant_id, "media", sha)
    same = text("SELECT id FROM brand_assets WHERE storage_key = :k")
    if existing := await m.ctx.session.scalar(same, {"k": key}):
        return {"id": existing}
    held = await m.ctx.session.scalar(
        text("SELECT count(*) FROM brand_assets WHERE kind IN ('photo', 'clip')")
    )
    if held >= MEDIA_MOST:
        raise HTTPException(409, f"the library holds {MEDIA_MOST} files: remove some first")
    await storage.store().put(key, bytes(data), content_type)
    media_id = await m.ctx.session.scalar(
        text(
            "INSERT INTO brand_assets (tenant_id, kind, storage_key, sha256, name, content_type, "
            "bytes, uploaded_by) VALUES (:t, :kind, :k, :s, :name, :type, :size, :u) RETURNING id"
        ),
        {
            "t": m.ctx.tenant_id,
            "kind": kind,
            "k": key,
            "s": sha,
            "name": name[:200] or kind,
            "type": content_type,
            "size": len(data),
            "u": m.user,
        },
    )
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "media.added", str(media_id))
    return {"id": media_id}


@app.get("/tenants/{tenant_id}/media")
async def list_media(m: Member = MEMBER) -> list[dict[str, Any]]:
    return await rows(
        m,
        "SELECT id, kind, name, bytes, created_at FROM brand_assets "
        "WHERE kind IN ('photo', 'clip') ORDER BY created_at DESC",
    )


@app.get("/tenants/{tenant_id}/media/{media_id}")
async def media_file(media_id: UUID, m: Member = MEMBER) -> Response:
    found = (
        await m.ctx.session.execute(
            text(
                "SELECT storage_key, content_type FROM brand_assets "
                "WHERE id = :id AND kind IN ('photo', 'clip')"
            ),
            {"id": media_id},
        )
    ).first()
    if not found:
        raise HTTPException(404, "not found")
    return Response(
        await storage.store().get(found.storage_key),
        media_type=found.content_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.delete("/tenants/{tenant_id}/media/{media_id}", status_code=204)
async def remove_media(media_id: UUID, m: Member = OWNER) -> None:
    key = await m.ctx.session.scalar(
        text(
            "DELETE FROM brand_assets WHERE id = :id AND kind IN ('photo', 'clip') "
            "RETURNING storage_key"
        ),
        {"id": media_id},
    )
    if not key:
        raise HTTPException(404, "not found")
    await storage.store().delete_prefix(key)  # a failure here rolls the row back
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "media.removed", str(media_id))


class ReelPhoto(BaseModel):
    id: UUID
    label: str = Field(min_length=1, max_length=30)


class NewReel(BaseModel):
    clip_id: UUID
    offering: str = Field(min_length=1, max_length=60)
    price: str = Field("", max_length=40)
    location: str = Field("", max_length=60)
    offer: str = Field("", max_length=80)
    timing: str = Field("", max_length=60)
    cta_word: str = Field("", max_length=12)
    style: Literal["chat", "kinetic"] = "chat"
    photos: list[ReelPhoto] = Field(default_factory=list, max_length=10)
    facts_are_correct: Literal[True]


@app.get("/tenants/{tenant_id}/reels")
async def list_reels(m: Member = MEMBER) -> dict[str, Any]:
    return await reels.shown(m.ctx)


@app.post("/tenants/{tenant_id}/reels", status_code=202)
async def request_reel(body: NewReel, m: Member = OWNER) -> dict[str, UUID]:
    facts = body.model_dump(include={"offering", "price", "location", "offer", "timing"})
    photos = [(p.id, p.label) for p in body.photos]
    try:
        reel_id = await reels.want(m.ctx, body.clip_id, facts, photos, body.style, body.cta_word)
    except LookupError as error:
        raise HTTPException(404, "not found") from error
    except reels.Refused as error:
        raise HTTPException(409, str(error)) from error
    await audit.record(m.ctx.session, m.ctx.tenant_id, m.user, "reel.requested", str(reel_id))
    return {"id": reel_id}


@app.post("/tenants/{tenant_id}/reels/{reel_id}/approve", status_code=204)
async def approve_reel(reel_id: UUID, m: Member = OWNER) -> None:
    try:
        await reels.approve(m.ctx, reel_id, m.user)
    except LookupError as error:
        raise HTTPException(404, "not found") from error
    except reels.Refused as error:
        raise HTTPException(409, str(error)) from error


class ReelAd(BaseModel):
    plan_id: UUID
    primary_text: str = Field(min_length=1, max_length=500)
    headline: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=30)


@app.post("/tenants/{tenant_id}/reels/{reel_id}/ad", status_code=201)
async def reel_as_ad(reel_id: UUID, body: ReelAd, m: Member = OWNER) -> dict[str, UUID]:
    words = body.model_dump(exclude={"plan_id"})
    try:
        made = await reels.as_ad(m.ctx, reel_id, body.plan_id, words, m.user)
    except LookupError as error:
        raise HTTPException(404, "not found") from error
    except reels.Refused as error:
        raise HTTPException(409, str(error)) from error
    return {"id": made}


@app.post("/tenants/{tenant_id}/reels/{reel_id}/discard", status_code=204)
async def discard_reel(reel_id: UUID, m: Member = OWNER) -> None:
    try:
        await reels.discard(m.ctx, reel_id, m.user)
    except LookupError as error:
        raise HTTPException(404, "not found") from error


@app.get("/tenants/{tenant_id}/reels/{reel_id}/video")
async def reel_video(reel_id: UUID, m: Member = MEMBER) -> Response:
    key = await m.ctx.session.scalar(
        text("SELECT video_key FROM reels WHERE id = :id"), {"id": reel_id}
    )
    if not key:
        raise HTTPException(404, "not found")
    return Response(await storage.store().get(key), media_type="video/mp4")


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
        "SELECT id, plan_id, content, verdict, reasons, image_key IS NOT NULL AS has_image, "
        "video_key IS NOT NULL AS has_video "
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
