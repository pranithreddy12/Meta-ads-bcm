"""Self-serve onboarding and the client's billing page (DESIGN section 4). Which step is done is
worked out from what is stored, so it resumes wherever the client stopped."""

import hashlib
import hmac
import json
import math
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import yaml
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from apps.api.deps import MEMBER, OWNER, Member, get_console, get_sessions, rows
from apps.connect_meta import release_others, route, save
from apps.set_mode import set_mode
from core import billing, brain, business, niche, policy, vault
from core.db import Sessions
from products.meta_ads import compliance, ingest, preflight, sync
from products.meta_ads.meta.account import LiveAccount
from products.meta_ads.meta.leads import may_read_live, may_write_live
from products.meta_ads.meta.login import LiveLogin, Login

router = APIRouter()
PENDING = "meta_pending"  # a token from the login, before the client has picked what to use
STATE_SECONDS = 900
# What ads, the lead form and follow-up cannot be made without.
FACTS = (
    "offer",
    "audience",
    "locations",
    "booking_link",
    "contact_email",
    "privacy_url",
    "niche_pack",
    "brand_kit",
)

# Set by the entry point for local runs and by tests. Live never comes from here.
simulated_login: Login | None = None


def _login() -> Login:
    if simulated_login is not None:
        return simulated_login
    if os.environ.get("META_LIVE_READ") != "1" or not os.environ.get("META_APP_ID"):
        raise HTTPException(409, "connecting Facebook is not switched on yet")
    return LiveLogin(
        os.environ["META_APP_ID"],
        os.environ["META_APP_SECRET"],
        os.environ["META_LOGIN_CONFIG_ID"],
    )


def _signature(tenant_id: UUID, user: str, until: int, key: str) -> str:
    message = f"oauth|{tenant_id}|{user}|{until}".encode()
    return hmac.new(key.encode(), message, hashlib.sha256).hexdigest()


def sign_state(tenant_id: UUID, user: str, key: str) -> str:
    """Ties Facebook's reply to the person and business that asked. Starts with the tenant id
    so the web app knows where to send it."""
    until = int(time.time()) + STATE_SECONDS
    return f"{tenant_id}.{until}.{_signature(tenant_id, user, until, key)}"


def read_state(state: str, tenant_id: UUID, user: str, key: str) -> bool:
    try:
        named, until, signature = state.split(".")
        return (
            named == str(tenant_id)
            and int(until) > time.time()
            and hmac.compare_digest(signature, _signature(tenant_id, user, int(until), key))
        )
    except ValueError:
        return False


def _redirect() -> str:
    return f"{os.environ['WEB_URL'].rstrip('/')}/connected"


@router.get("/tenants/{tenant_id}/connect/meta")
async def connect_url(m: Member = OWNER) -> dict[str, str]:
    state = sign_state(m.ctx.tenant_id, m.user, os.environ["UNSUBSCRIBE_SECRET"])
    return {"url": _login().url(_redirect(), state)}


class Code(BaseModel):
    code: str = Field(max_length=2000)
    state: str = Field(max_length=200)


@router.post("/tenants/{tenant_id}/connect/meta")
async def connected(body: Code, m: Member = OWNER) -> dict[str, Any]:
    key = os.environ["UNSUBSCRIBE_SECRET"]
    if not read_state(body.state, m.ctx.tenant_id, m.user, key):
        raise HTTPException(409, "that login is not for this business, or it expired")
    try:
        token = await _login().exchange(body.code, _redirect())
        pages = await _login().pages(token)
    except (httpx.HTTPError, KeyError) as error:
        raise HTTPException(409, "Facebook did not complete the login; try again") from error
    # A fresh row, so its age is this login's.
    await m.ctx.session.execute(text("DELETE FROM connections WHERE provider = :p"), {"p": PENDING})
    await vault.store(m.ctx, vault.LocalKeys.from_env(), PENDING, token)
    return {"pages": pages}


class Choice(BaseModel):
    page_id: str = Field(pattern=r"^[0-9]{1,30}$")
    ad_account_id: str = Field(pattern=r"^act_[0-9]{1,30}$")
    dataset_id: str | None = Field(default=None, pattern=r"^[0-9]{1,30}$")
    consent_text: str | None = Field(default=None, min_length=10, max_length=300)


@router.post("/tenants/{tenant_id}/connect/meta/finish")
async def finish(
    body: Choice,
    m: Member = OWNER,
    console: Sessions = Depends(get_console),
) -> dict[str, bool]:
    keys = vault.LocalKeys.from_env()
    token = await vault.load(m.ctx, keys, PENDING)
    if token is None:
        raise HTTPException(409, "log in with Facebook first")
    legal = await m.ctx.session.scalar(text("SELECT legal_name FROM tenants"))
    if not legal:
        raise HTTPException(409, "add your business's legal name first")
    login = _login()
    reader = LiveAccount() if may_read_live(body.ad_account_id) else sync.simulated_account
    if reader is None:
        raise HTTPException(409, "ask us to allow this ad account, then try again")
    try:
        # The Page must be one this login was given, so nobody can claim another's.
        if body.page_id not in [p["id"] for p in await login.pages(token)]:
            raise HTTPException(409, "your Facebook login does not include that Page")
        await reader.account(token, body.ad_account_id)
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise HTTPException(409, "your Facebook login cannot read that ad account") from error
    try:
        await route(console, m.ctx.tenant_id, body.page_id)
        await route(console, m.ctx.tenant_id, body.ad_account_id, "meta_ad_account", "ad account")
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    ids = {
        "page_id": body.page_id,
        "ad_account_id": body.ad_account_id,
        "consent_key": "email_consent",
        "consent_text": body.consent_text or f"{legal} may contact me by email about my enquiry.",
        **({"dataset_id": body.dataset_id} if body.dataset_id else {}),
    }
    await release_others(console, m.ctx.tenant_id, [body.page_id, body.ad_account_id])
    await save(m.ctx, ids, token, m.user)
    await m.ctx.session.execute(text("DELETE FROM connections WHERE provider = :p"), {"p": PENDING})
    subscribed = False
    if may_write_live(body.ad_account_id):
        try:
            await login.subscribe(token, body.page_id)
            subscribed = True
        except (httpx.HTTPError, KeyError, StopIteration):
            subscribed = False  # the 15 minute backfill still collects the leads
    return {"subscribed": subscribed}


@router.get("/tenants/{tenant_id}/business-settings")
async def business_settings(m: Member = MEMBER) -> business.Settings | None:
    return await business.load(m.ctx)


@router.put("/tenants/{tenant_id}/business-settings", status_code=204)
async def save_business_settings(body: business.Settings, m: Member = OWNER) -> None:
    """Checked as the lead form will be, so a question Meta or we would refuse is refused here."""
    facts = await brain.confirmed_facts(m.ctx)
    legal = await m.ctx.session.scalar(text("SELECT legal_name FROM tenants"))
    if body.also_by and not legal:
        raise HTTPException(409, "add your business's legal name first: the lead form shows it")
    also = body.also_consent(str(legal))
    wrong = compliance.check_form(
        [q.model_dump() for q in niche.from_settings(body).form_questions],
        also["text"] if also else "",
        body.banned_phrases,
        json.dumps({k: v for k, v in facts.items() if k != "brand_kit"}),
        compliance.load_rules(),
    )
    if wrong:
        raise HTTPException(422, f"the lead form cannot ask this: {'; '.join(wrong)}")
    # Money is counted from the day the stop rule was given, and again when it is changed.
    old = await business.load(m.ctx)
    rule = (body.review_at_minor, body.review_min_qualified)
    if rule[0] is None:
        since = None
    elif old and (old.review_at_minor, old.review_min_qualified) == rule:
        since = old.review_since
    else:
        zone = await m.ctx.session.scalar(text("SELECT timezone FROM tenants"))
        since = datetime.now(UTC).astimezone(ZoneInfo(str(zone))).date()
    saved = body.model_copy(update={"review_since": since})
    await brain.set_fact(m.ctx, business.KEY, saved.model_dump(mode="json"), m.user)
    await brain.set_fact(m.ctx, "niche_pack", business.PACK, m.user)
    await brain.set_fact(m.ctx, "language", body.language, m.user)


class Goal(BaseModel):
    monthly_budget_minor: int = Field(gt=0, le=1_000_000_000)
    # Tax Meta adds on top (GST in India), when the budget above has to cover it too.
    tax_included_pct: float = Field(default=0, ge=0, le=50)
    # Left out by a business that does not know yet: the first weeks measure it.
    target_cpl_minor: int | None = Field(default=None, gt=0, le=10_000_000)


@router.post("/tenants/{tenant_id}/onboarding/budget")
async def budget_fit(body: Goal, m: Member = MEMBER) -> dict[str, Any]:
    """Fits, slow or refuse, and the smallest spending caps that go with the monthly budget.
    Without a target there is nothing to judge the budget by: measure."""
    path = Path(__file__).parents[2] / "config" / "onboarding.yaml"
    rules = yaml.safe_load(path.read_text("utf-8"))
    config = policy.load_config()
    monthly = int(body.monthly_budget_minor / (1 + body.tax_included_pct / 100))
    daily = int(monthly / policy.monthly_factor(config))
    target, needed = body.target_cpl_minor, None
    daily_cap, weekly_cap = policy.smallest_caps(daily, config)
    if target is None:
        result = "measure"
    else:
        needed = math.ceil(rules["learning_results_per_week"] * target / 7)
        if monthly / target < rules["refuse_below_leads_per_month"]:
            result = "refuse"
        else:
            result = "fits" if daily >= needed else "slow"
    return {
        "result": result,
        "daily_budget_minor": daily,
        "daily_budget_to_leave_learning_minor": needed,
        "mandate": {
            "daily_cap": daily_cap,
            "weekly_cap": weekly_cap,
            "monthly_cap": monthly,
        },
    }


@router.get("/tenants/{tenant_id}/onboarding")
async def onboarding(m: Member = MEMBER) -> dict[str, Any]:
    ctx = m.ctx
    facts = await brain.confirmed_facts(ctx)
    legal = await ctx.session.scalar(text("SELECT legal_name FROM tenants"))
    installs = {
        r["product_key"]: r
        for r in await rows(m, "SELECT product_key, mode, settings FROM product_installs")
    }
    ads = installs.get("meta_ads")
    connected = await ingest.connection(ctx) is not None
    signed = await ctx.session.scalar(text("SELECT 1 FROM mandates LIMIT 1"))
    missing = [k for k in FACTS if not facts.get(k)] + ([] if legal else ["legal_name"])
    done = {
        "business": not missing and len(installs) >= 2,
        "meta": connected,
        "goal": bool(ads and ads["settings"].get("offer")),
        "mandate": bool(signed),
        "start": bool(ads and ads["mode"] != "shadow"),
    }
    steps = [{"key": key, "done": value} for key, value in done.items()]
    checks = []
    if connected and signed and not done["start"]:
        checks = [vars(c) for c in await preflight.run(ctx)]
    return {
        "steps": steps,
        "next": next((s["key"] for s in steps if not s["done"]), None),
        "missing": missing,
        "checks": checks,
    }


@router.post("/tenants/{tenant_id}/onboarding/start")
async def start(
    tenant_id: UUID,
    m: Member = OWNER,
    sessions: Sessions = Depends(get_sessions),
    console: Sessions = Depends(get_console),
) -> dict[str, str]:
    """Preflight, then supervised: the client approves what runs. Only the first time, so an
    operator who moved them down cannot be overruled from here."""
    if await m.ctx.session.scalar(text("SELECT 1 FROM audit_log WHERE action = 'meta.mode'")):
        raise HTTPException(409, "already started; ask us to change the mode")
    try:
        await sync.sync(sessions, tenant_id)
        await set_mode(console, sessions, tenant_id, "supervised", m.user)
    except (ValueError, ingest.NotAllowed, httpx.HTTPError) as error:
        raise HTTPException(409, str(error)) from error
    return {"mode": "supervised"}


@router.get("/tenants/{tenant_id}/billing")
async def bill(m: Member = MEMBER) -> dict[str, Any]:
    plan = await m.ctx.session.scalar(
        text("SELECT plan FROM subscriptions WHERE status = 'active'")
    )
    invoices = await rows(
        m, "SELECT item, amount_minor, currency, due, status FROM invoices ORDER BY due, item"
    )
    prices = {k: v.model_dump() for k, v in billing.pricing().plans.items()}
    return {
        "plan": plan,
        "invoices": invoices,
        "plans": prices,
        "currency": billing.pricing().currency,
    }


class Subscribe(BaseModel):
    plan: Literal["growth", "scale"]  # a pilot is the operator's to give


@router.post("/tenants/{tenant_id}/billing/subscribe", status_code=204)
async def subscribe(
    body: Subscribe,
    m: Member = OWNER,
    console: Sessions = Depends(get_console),
) -> None:
    if await m.ctx.session.scalar(text("SELECT 1 FROM subscriptions WHERE status = 'active'")):
        raise HTTPException(409, "you already have a plan; ask us to change it")
    await billing.set_plan(console, m.ctx.tenant_id, body.plan, m.user)
