"""Operator step until onboarding exists (phase 8). Uses DATABASE_URL_MIGRATOR.

python -m apps.connect_meta TENANT_ID PAGE_ID AD_ACCOUNT_ID CONSENT_CHECKBOX_KEY "CONSENT TEXT"
    [CRM_DATASET_ID]   without it no lead stages are sent back to Meta
The token is asked for, so it never lands in shell history."""

import asyncio
import getpass
import json
import os
import sys
from uuid import UUID

from sqlalchemy import text

from core import audit, vault
from core.contract import TenantContext
from core.db import Sessions, make_sessions, tenant_session

PROVIDER = "meta_business"


async def route(
    sessions: Sessions, tenant_id: UUID, external_id: str, provider: str = "meta",
    what: str = "Page",
) -> None:
    """A Page or ad account already held by another tenant is an error, not a silent takeover."""
    async with tenant_session(sessions, tenant_id) as session:
        query = text(
            "SELECT tenant_id FROM webhook_routes WHERE provider = :p AND external_id = :e"
        )
        values = {"t": tenant_id, "p": provider, "e": external_id}
        owner = await session.scalar(query, values)
        if owner is None:
            await session.execute(
                text(
                    "INSERT INTO webhook_routes (tenant_id, provider, external_id) "
                    "VALUES (:t, :p, :e) ON CONFLICT DO NOTHING"
                ),
                values,
            )
            owner = await session.scalar(query, values)
        if owner != tenant_id:
            raise ValueError(f"that {what} is connected to another tenant")


async def release_others(sessions: Sessions, tenant_id: UUID, held: list[str]) -> None:
    """Let go of the Pages and accounts this tenant no longer uses."""
    async with tenant_session(sessions, tenant_id) as session:
        await session.execute(
            text(
                "DELETE FROM webhook_routes WHERE tenant_id = :t "
                "AND provider IN ('meta', 'meta_ad_account') AND external_id <> ALL(:held)"
            ),
            {"t": tenant_id, "held": held},
        )


async def save(
    ctx: TenantContext, ids: dict[str, str], token: vault.Secret, actor: str
) -> None:
    # A different ad account starts its warm-up again.
    await ctx.session.execute(
        text(
            "UPDATE connections SET created_at = now() WHERE tenant_id = :t "
            "AND provider = :p AND external_ids->>'ad_account_id' IS DISTINCT FROM :a"
        ),
        {"t": ctx.tenant_id, "p": PROVIDER, "a": ids["ad_account_id"]},
    )
    await vault.store(ctx, vault.LocalKeys.from_env(), PROVIDER, token)
    await ctx.session.execute(
        text(
            "UPDATE connections SET external_ids = CAST(:i AS jsonb) "
            "WHERE tenant_id = :t AND provider = :p"
        ),
        {"i": json.dumps(ids), "t": ctx.tenant_id, "p": PROVIDER},
    )
    await audit.record(ctx.session, ctx.tenant_id, actor, "meta.connected", ids["page_id"])


async def connect(
    admin: Sessions, tenant_id: UUID, ids: dict[str, str], token: vault.Secret
) -> None:
    await route(admin, tenant_id, ids["page_id"])
    await route(admin, tenant_id, ids["ad_account_id"], "meta_ad_account", "ad account")
    await release_others(admin, tenant_id, [ids["page_id"], ids["ad_account_id"]])
    async with tenant_session(admin, tenant_id) as session:
        await save(TenantContext(tenant_id, session), ids, token, "operator")


def main() -> None:
    tenant, page, account, consent_key, consent_text, *dataset = sys.argv[1:]
    ids = {
        "page_id": page,
        "ad_account_id": account,
        "consent_key": consent_key,
        "consent_text": consent_text,
    }
    if dataset:
        ids["dataset_id"] = dataset[0]
    token = vault.Secret(getpass.getpass("Meta access token: "))
    asyncio.run(
        connect(make_sessions(os.environ["DATABASE_URL_MIGRATOR"]), UUID(tenant), ids, token)
    )


if __name__ == "__main__":
    main()
