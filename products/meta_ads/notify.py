"""Email to the client. These are service messages about their own account, so they carry no
unsubscribe link. What happened is read from the audit log, so the watchdog need not change."""

import json
import os
from typing import Any
from uuid import UUID

from sqlalchemy import text

from core import alerts, audit, business, email
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import dashboard
from products.meta_ads.optimiser import QUALIFIED

mailer: email.Mailer | None = None  # tests replace it; otherwise chosen from the environment

STOPPED = (
    "Your ads were paused",
    "We paused your ads: a spending limit, unusual spend or a stop switch. Open Autopilot to "
    "see why. They do not start again by themselves.",
)
RUNNING = (
    "Your ads may still be running",
    "Your ads should have been paused and we could not confirm it. Please pause them in Meta "
    "Ads Manager now.",
)
RESTRICTED = (
    "Meta restricted your ad account",
    "Meta has restricted your ad account. We have stopped making changes. Open Meta Business "
    "Support Home to see why; do not create another ad account.",
)
NOTICES = (
    "'watchdog.paused', 'watchdog.alert', 'pause.confirmed', 'pause.failed', 'account.restricted'"
)


def notice(action: str, after: dict[str, Any]) -> tuple[str, str]:
    if action == "account.restricted":
        return RESTRICTED
    if action in ("watchdog.alert", "pause.failed") or after.get("failed"):
        return RUNNING
    return STOPPED


async def send(app: Sessions, tenant_id: UUID, subject: str, body: str) -> bool:
    """To the contact address the client confirmed. True only if a mail server took it."""
    async with tenant_session(app, tenant_id) as session:
        to = await session.scalar(
            text(
                "SELECT value #>> '{}' FROM brain_facts "
                "WHERE key = 'contact_email' AND confirmed_at IS NOT NULL"
            )
        )
    if not to:
        return False
    reply_to = os.environ.get("OPERATOR_EMAIL") or os.environ.get("EMAIL_FROM") or to
    sender = mailer or email.mailer_from_env()
    await sender.send(email.Email(to, "Autopilot", reply_to, subject, body, ""))
    return sender.status == "sent"


async def tell(app: Sessions, tenant_id: UUID) -> None:
    """Each notice once. A send that fails is tried again on each run for a day; after that the
    operator is told instead, so a warning is never dropped without anyone knowing."""
    async with tenant_session(app, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    "SELECT a.id::text AS id, a.action, a.after, "
                    "a.created_at <= now() - interval '1 day' AS late FROM audit_log a "
                    f"WHERE a.action IN ({NOTICES}) AND a.created_at > now() - interval '7 days' "
                    "AND NOT EXISTS (SELECT FROM audit_log t WHERE t.target = a.id::text "
                    "AND t.action IN ('client.told', 'client.untold')) ORDER BY a.created_at"
                )
            )
        ).all()
    for row in rows:
        after = json.loads(row.after) if isinstance(row.after, str) else row.after or {}
        subject, body = notice(row.action, after)
        if row.late:
            why = f"Tenant {tenant_id} has not had this email for a day: {subject}. Tell them."
            if not await alerts.operator("A client was not told", why):
                return
        elif not await send(app, tenant_id, subject, body):
            return  # no address, or no mail server took it: next run
        async with tenant_session(app, tenant_id) as session:
            done = "client.untold" if row.late else "client.told"
            await audit.record(session, tenant_id, "launcher", done, row.id)


async def _done(app: Sessions, tenant_id: UUID, action: str, target: str) -> None:
    async with tenant_session(app, tenant_id) as session:
        await audit.record(session, tenant_id, "launcher", action, target)


async def new_leads(app: Sessions, tenant_id: UUID) -> None:
    """One email to the business for each lead, whichever way it reached us. It names nobody:
    the lead itself is read in the app. A send that fails is tried again until it goes; after a
    day the operator is told too."""
    async with tenant_session(app, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    "SELECT l.id::text AS id, l.created_at <= now() - interval '1 day' AND NOT "
                    "EXISTS (SELECT FROM audit_log a WHERE a.target = l.id::text "
                    "AND a.action = 'lead.untold') AS late FROM leads l WHERE l.source = 'meta' "
                    "AND l.created_at > now() - interval '7 days' AND NOT EXISTS (SELECT FROM "
                    "audit_log a WHERE a.target = l.id::text AND a.action = 'lead.told') "
                    "ORDER BY l.created_at"
                )
            )
        ).all()
    link = f"{os.environ.get('WEB_URL', '').rstrip('/')}/t/{tenant_id}/leads"
    late = [row.id for row in rows if row.late]
    if late and await alerts.operator(
        "A client has not heard of their leads",
        f"Tenant {tenant_id}: {len(late)} new lead(s) for over a day. Tell them: {link}",
    ):
        for lead_id in late:
            await _done(app, tenant_id, "lead.untold", lead_id)
    for row in rows:
        body = (
            "Someone just asked to hear from you through your ad. The sooner you get in touch, "
            f"the better.\n\nOpen the lead: {link}#{row.id}\n\n"
            "Check there how they agreed to be contacted, and set the stage once you have."
        )
        if not await send(app, tenant_id, "You have a new lead", body):
            return  # no address, or no mail server took it: next run
        await _done(app, tenant_id, "lead.told", row.id)


async def stop_rule(app: Sessions, tenant_id: UUID) -> None:
    """The business's own figure to stop and look at: this much spent, too few qualified leads.
    The operator and the business are each told once. Nothing is paused: a person does that."""
    async with tenant_session(app, tenant_id) as session:
        s = await business.load(TenantContext(tenant_id, session))
        if s is None or s.review_at_minor is None or s.review_since is None:
            return
        found = (
            await session.execute(
                text(
                    "SELECT t.currency, (SELECT coalesce(sum(spend), 0) FROM account_spend "
                    "WHERE date >= :since)::bigint AS spend, (SELECT count(*) FROM leads l "
                    "WHERE l.source = 'meta' AND (l.created_at AT TIME ZONE t.timezone)::date "
                    ">= :since AND EXISTS (SELECT FROM lead_stages s WHERE s.lead_id = l.id "
                    f"AND s.stage IN {QUALIFIED})) AS qualified FROM tenants t"
                ),
                {"since": s.review_since},
            )
        ).one()
        rule = f"{s.review_since}:{s.review_at_minor}:{s.review_min_qualified}"
        told = set(
            await session.scalars(
                text(
                    "SELECT action FROM audit_log WHERE target = :r "
                    "AND action IN ('stop_rule.operator', 'stop_rule.client')"
                ),
                {"r": rule},
            )
        )
    assert s.review_min_qualified is not None
    if found.spend < s.review_at_minor or found.qualified >= s.review_min_qualified:
        return
    facts = (
        f"{found.currency} {found.spend / 100:,.2f} has been spent since {s.review_since} and "
        f"{found.qualified} qualified lead(s) came of it. You set {found.currency} "
        f"{s.review_at_minor / 100:,.2f} and {s.review_min_qualified} as the point to stop and "
        "look. Leads only count once someone marks them qualified on the Leads page.\n\n"
        "Your ads are still running. Use Pause everything in the app if you want them to stop."
    )
    if "stop_rule.operator" not in told:
        if await alerts.operator("Stop rule reached", f"Tenant {tenant_id}. {facts}"):
            await _done(app, tenant_id, "stop_rule.operator", rule)
    if "stop_rule.client" not in told:
        if await send(app, tenant_id, "Time to review your ads", facts):
            await _done(app, tenant_id, "stop_rule.client", rule)


async def report(app: Sessions, tenant_id: UUID) -> None:
    """The week in plain words, over our own numbers. Nothing is sent for a week with none."""
    async with tenant_session(app, tenant_id) as session:
        sent = await session.scalar(
            text(
                "SELECT 1 FROM audit_log WHERE action = 'client.report' "
                "AND created_at > now() - interval '6 days 12 hours'"
            )
        )
        if sent:
            return
        week = await dashboard.summary(TenantContext(tenant_id, session), 7)
    if not (week["spend"] or week["leads"]):
        return

    def money(minor: int | None) -> str:
        return "none yet" if minor is None else f"{week['currency']} {minor / 100:,.2f}"

    done = [f"- {a['reason']}" for a in week["activity"] if a["reason"]][:10]
    body = "\n".join(
        [
            "The last 7 days:",
            f"Spend: {money(week['spend'])}",
            f"Leads: {week['leads']}",
            f"Qualified leads: {week['qualified']}",
            f"Bookings: {week['bookings']}",
            f"Cost per qualified lead: {money(week['cost_per_qualified'])}",
            "",
            "What Autopilot did or suggested:",
            *(done or ["- Nothing needed changing."]),
        ]
    )
    if await send(app, tenant_id, f"Your week: {week['leads']} leads", body):
        async with tenant_session(app, tenant_id) as session:
            await audit.record(session, tenant_id, "launcher", "client.report", "week")
