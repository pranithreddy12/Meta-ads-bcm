"""The checks before a launch and before a mode change (DESIGN.md, onboarding).

A check passes only on a positive answer. No answer, or an answer we cannot read, fails it.
The special ad category is decided by launch.py before there is anything to launch; here
it is re-read from the latest launch, or decided from the niche pack's questions."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy import text

from core import alerts, audit, brain, niche
from core.contract import CheckResult, TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import compliance, ingest, launch
from products.meta_ads.meta.client import Kind, MetaClient

log = logging.getLogger(__name__)

PERMISSIONS = {
    "ads_management", "leads_retrieval", "pages_manage_ads", "pages_manage_metadata",
    "pages_read_engagement", "pages_show_list",
}
FIX = {
    "token_and_permissions": "Reconnect Meta and grant every permission in META_SETUP.md",
    "asset_roles": "Give the token's user the advertise role on the ad account and the Page",
    "account_active": "The ad account must be active",
    "payment_method": "Add a payment method to the ad account",
    "restriction": "Resolve the restriction on the ad account",
    "currency_timezone": "The ad account needs a timezone and your account's currency",
    "page_published": "Publish the Facebook Page",
    "lead_terms": "Accept the lead ad terms for the Page",
    "privacy_url": "The privacy policy link must open",
    "test_lead": "Send a test lead and check that it gets a follow-up",
    "special_category": "A person needs to decide the special ad category",
    "budget_cap": "Sign a mandate with spending caps",
    "spend_limit": "Every campaign we created needs a spend limit at Meta",
}

CATEGORY = text(
    "SELECT d.spec FROM desired_objects d JOIN launches l ON l.id = d.launch_id "
    "WHERE d.kind = 'campaign' ORDER BY l.created_at DESC LIMIT 1"
)
ANSWERED = text(
    "SELECT 1 FROM leads l "
    "JOIN conversations v ON v.lead_id = l.id JOIN messages m ON m.conversation_id = v.id "
    "WHERE l.source = 'meta' AND m.direction = 'out' "
    "AND m.status = 'sent' LIMIT 1"
)
CAMPAIGNS = text("SELECT spec, meta_id FROM desired_objects WHERE kind = 'campaign'")


PROMOTION_LEADS = 10  # [A]


async def run(ctx: TenantContext) -> list[CheckResult]:
    """`ctx` must be a tenant session of the app role: row security is the tenant filter."""
    session, tenant_id = ctx.session, ctx.tenant_id
    conn = await ingest.connection(ctx)
    currency = await session.scalar(text("SELECT currency FROM tenants"))
    campaign: Any = await session.scalar(CATEGORY)
    answered = await session.scalar(ANSWERED)
    campaigns = list(await session.execute(CAMPAIGNS))
    cap = await session.scalar(
        text("SELECT monthly_cap FROM mandates ORDER BY version DESC LIMIT 1")
    )
    facts = await brain.confirmed_facts(ctx)
    pack = await niche.latest(ctx, str(facts.get("niche_pack", "")))

    results: list[CheckResult] = []

    async def check(name: str, ask: Callable[[], Awaitable[Any]]) -> None:
        try:
            ok = bool(await ask())
        except Exception:
            log.warning("preflight %s for tenant %s has no answer", name, tenant_id, exc_info=True)
            ok = False
        results.append(CheckResult(name, ok, "" if ok else FIX[name]))

    client: MetaClient | None = None
    if conn is not None:
        try:
            client = launch.reader_for(conn)
        except ingest.NotAllowed:
            log.warning("preflight for tenant %s cannot read Meta", tenant_id)
    account = conn.ids.get("ad_account_id", "") if conn else ""
    page = conn.ids.get("page_id", "") if conn else ""
    seen: dict[str, Any] = {}

    async def meta() -> MetaClient:
        if client is None:
            raise ingest.NotAllowed("no way to ask Meta")
        return client

    async def ad_account() -> Any:
        if "account" not in seen:
            seen["account"] = await (await meta()).account_facts(account)
        return seen["account"]

    async def facebook_page() -> Any:
        if "page" not in seen:
            seen["page"] = await (await meta()).page_facts(page)
        return seen["page"]

    async def permissions() -> bool:
        return PERMISSIONS <= await (await meta()).permissions()

    async def roles() -> bool:
        may = {"ADVERTISE", "MANAGE"}
        on_account = set((await ad_account())["user_tasks"])
        return bool(may & on_account) and bool(may & set((await facebook_page())["tasks"]))

    async def active() -> bool:
        return bool((await ad_account())["account_status"] == 1)

    async def paid() -> object:
        return (await ad_account())["funding_source"]

    async def unrestricted() -> bool:
        return bool((await ad_account())["disable_reason"] == 0)

    async def money_and_time() -> bool:
        found = await ad_account()
        return bool(found["timezone_name"]) and found["currency"] == currency

    async def published() -> bool:
        return (await facebook_page())["is_published"] is True

    async def terms() -> bool:
        return (await facebook_page())["leadgen_tos_accepted"] is True

    async def privacy() -> bool:
        return await (await meta()).url_works(str(facts["privacy_url"]))

    async def test_lead() -> object:
        return answered

    async def category() -> bool:
        if campaign is not None:
            return bool(campaign["special_ad_category"])
        assert pack is not None  # no pack, no decision
        questions = [q.model_dump() for q in pack.form_questions]
        found, _ = compliance.category(
            launch.wording([], questions), "NONE", compliance.load_rules()
        )
        return found is not None

    async def capped() -> object:
        return cap

    async def limited() -> bool:
        for spec, meta_id in campaigns:
            if not spec.get("spend_cap_minor"):
                return False
            if meta_id:
                made = await (await meta()).get(Kind.CAMPAIGN, meta_id)
                if made is None or not made.details.get("spend_cap_minor"):
                    return False
        return True

    for name, ask in (
        ("token_and_permissions", permissions),
        ("asset_roles", roles),
        ("account_active", active),
        ("payment_method", paid),
        ("restriction", unrestricted),
        ("currency_timezone", money_and_time),
        ("page_published", published),
        ("lead_terms", terms),
        ("privacy_url", privacy),
        ("test_lead", test_lead),
        ("special_category", category),
        ("budget_cap", capped),
        ("spend_limit", limited),
    ):
        await check(name, ask)
    return results


# What can go wrong on its own after launch, without anyone here doing anything.
HEALTH = {"token_and_permissions", "asset_roles", "account_active", "payment_method",
          "restriction"}


async def health(app: Sessions, tenant_id: UUID) -> None:
    """Daily. Tells the operator what stopped working."""
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        if await ingest.connection(ctx) is None:
            return
        wrong = failures([r for r in await run(ctx) if r.name in HEALTH])
        await audit.record(
            session,
            tenant_id,
            "health",
            "health.failed" if wrong else "health.ok",
            "meta_business",
            after={"reasons": wrong},
        )
    if wrong:
        await alerts.operator("Daily health check failed", f"Tenant {tenant_id}: {wrong}")


def failures(results: list[CheckResult]) -> str:
    """Empty when everything passed."""
    return ", ".join(f"preflight:{r.name} ({r.fix})" for r in results if not r.ok)


async def promotion(ctx: TenantContext) -> list[str]:
    """What must also be true before autopilot (DESIGN section 1). Preflight covers tracking."""
    handled = await ctx.session.scalar(
        text(
            "SELECT count(DISTINCT l.id) FROM leads l "
            "JOIN conversations v ON v.lead_id = l.id "
            "JOIN messages m ON m.conversation_id = v.id "
            "WHERE l.source = 'meta' AND m.direction = 'out' AND m.status IN ('sent', 'simulated')"
        )
    )
    rejected = await ctx.session.scalar(
        text(
            "SELECT count(*) FROM ad_objects "
            "WHERE kind = 'ad' AND effective_status = 'DISAPPROVED'"
        )
    )
    missing = []
    if handled < PROMOTION_LEADS:
        missing.append(f"{PROMOTION_LEADS} leads must be followed up first ({handled} so far)")
    if rejected:
        missing.append(f"{rejected} rejected ad(s) are still open")
    return missing
