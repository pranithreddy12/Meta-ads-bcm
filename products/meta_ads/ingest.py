"""From a lead id to a CRM lead. Used by the webhook path and by the backfill."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text

from core import crm, vault
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads.meta.leads import LeadSource, LiveLeads, RawLead, may_read_live

log = logging.getLogger(__name__)
PROVIDER = "meta_business"
MAX_ATTEMPTS = 8

# Set by the process entry point: the simulator by default. Live never comes from here.
simulated_source: LeadSource | None = None


class NotAllowed(Exception): ...


@dataclass(frozen=True)
class Connection:
    token: vault.Secret
    ids: dict[str, str]  # page_id, ad_account_id, consent_key, consent_text


async def connection(ctx: TenantContext) -> Connection | None:
    ids: Any = await ctx.session.scalar(
        text("SELECT external_ids FROM connections WHERE provider = :p AND status = 'active'"),
        {"p": PROVIDER},
    )
    if ids is None:
        return None
    token = await vault.load(ctx, vault.LocalKeys.from_env(), PROVIDER)
    return Connection(token, ids) if token else None


def source_for(conn: Connection) -> LeadSource:
    """Live if the flag and the allowlist say so, else the simulator, else nothing."""
    if may_read_live(conn.ids.get("ad_account_id", "")):
        return LiveLeads()
    if simulated_source is None:
        raise NotAllowed("no lead source: live reads are off for this ad account")
    return simulated_source


async def _asked(ctx: TenantContext, form_id: str) -> dict[str, Any] | None:
    """The box for calls and WhatsApp on the form this lead filled in, as we made it. The wording
    may have been changed since, so it is read from that form and not from the settings."""
    found: dict[str, Any] | None = await ctx.session.scalar(
        text(
            "SELECT spec->'also_consent' FROM desired_objects "
            "WHERE kind = 'lead_form' AND meta_id = :f AND spec ? 'also_consent' LIMIT 1"
        ),
        {"f": form_id},
    )
    return found


def to_new_lead(
    raw: RawLead, ids: dict[str, str], also: dict[str, Any] | None = None
) -> crm.NewLead:
    answers = dict(raw.answers)
    consents = []
    if ids.get("consent_key") in raw.checked and ids.get("consent_text"):
        consents.append(crm.Consent("email", ids["consent_text"]))
    if also and also["key"] in raw.checked:
        consents += [crm.Consent(channel, also["text"]) for channel in also["channels"]]
    return crm.NewLead(
        source="meta",
        external_id=raw.id,
        name=answers.pop("full_name", None),
        email=answers.pop("work_email", None) or answers.pop("email", None),
        phone=answers.pop("phone_number", None),
        answers=answers,
        consents=tuple(consents),
        ad_id=raw.ad_id,
    )


async def ingest(app: Sessions, tenant_id: UUID, lead_id: str) -> str:
    """Returns what happened. The network call is made outside any transaction."""
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        installed = await session.scalar(
            text(
                # Switched off stops our jobs, not the ads: their leads still have to land.
                "SELECT 1 FROM product_installs "
                "WHERE product_key = 'meta_ads' AND status IN ('installed', 'off')"
            )
        )
        if not installed:
            return "not_installed"
        if await crm.lead_exists(ctx, lead_id):
            return "duplicate"
        conn = await connection(ctx)
    if conn is None:
        return "not_connected"
    raw = await source_for(conn).get_lead(conn.token, lead_id)
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        also = await _asked(ctx, raw.form_id)
        added = await crm.add_lead(ctx, to_new_lead(raw, conn.ids, also))
    return "added" if added else "duplicate"


async def process_webhooks(app: Sessions) -> int:
    """Handle due webhook events. Returns how many were finished."""
    finished = 0
    for _ in range(100):
        async with app() as session, session.begin():
            row = (
                await session.execute(
                    text(
                        "SELECT id, payload, attempts FROM webhook_events WHERE provider = 'meta' "
                        "AND processed_at IS NULL AND next_attempt_at <= now() "
                        "ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED"
                    )
                )
            ).first()
            if row is None:
                break
            tenant_id = await session.scalar(
                text(
                    "SELECT tenant_id FROM webhook_routes "
                    "WHERE provider = 'meta' AND external_id = :p"
                ),
                {"p": row.payload["page_id"]},
            )
            attempts, outcome, done = row.attempts + 1, "unknown_page", True
            if tenant_id is not None:
                try:
                    outcome = await ingest(app, UUID(str(tenant_id)), row.payload["lead_id"])
                except Exception as error:
                    log.exception("lead fetch failed, attempt %s", attempts)
                    # The backfill still finds the lead if we give up here.
                    outcome, done = type(error).__name__, attempts >= MAX_ATTEMPTS
            await session.execute(
                text(
                    "UPDATE webhook_events SET attempts = :n, outcome = :o, "
                    "processed_at = CASE WHEN :done THEN now() END, "
                    "next_attempt_at = now() + make_interval(secs => :delay) WHERE id = :id"
                ),
                {"n": attempts, "o": outcome, "done": done, "delay": 2.0**attempts, "id": row.id},
            )
            finished += done
    return finished


async def backfill(app: Sessions, tenant_id: UUID) -> None:
    """Catches leads whose webhook never arrived."""
    now = datetime.now(UTC)
    async with tenant_session(app, tenant_id) as session:
        conn = await connection(TenantContext(tenant_id, session))
        connected = await session.scalar(
            text(
                # Connecting again starts a new date, so leads we already had count too.
                "SELECT least(created_at, (SELECT min(created_at) FROM leads "
                "WHERE source = 'meta')) FROM connections WHERE provider = :p AND status = 'active'"
            ),
            {"p": PROVIDER},
        )
    if conn is None:
        return
    # ponytail: a fixed week, so an outage that long loses nothing. Leads from before we
    # were first connected are the client's own business: they get no email from us.
    since = min(now - timedelta(hours=24), max(now - timedelta(days=7), connected))
    source = source_for(conn)
    for form_id in await source.list_forms(conn.token, conn.ids["page_id"]):
        for lead_id in await source.list_lead_ids(conn.token, form_id, since):
            await ingest(app, tenant_id, lead_id)


async def forget_pending_logins(app: Sessions, tenant_id: UUID) -> None:
    """A Facebook login the client never finished leaves a token. Drop it after an hour."""
    async with tenant_session(app, tenant_id) as session:
        await session.execute(
            text(
                "DELETE FROM connections WHERE provider = 'meta_pending' "
                "AND created_at < now() - interval '1 hour'"
            )
        )
