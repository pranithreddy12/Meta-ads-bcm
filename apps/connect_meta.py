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


async def connect(
    admin: Sessions, tenant_id: UUID, ids: dict[str, str], token: vault.Secret
) -> None:
    async with tenant_session(admin, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        # A different ad account starts its warm-up again.
        await session.execute(
            text(
                "UPDATE connections SET created_at = now() WHERE tenant_id = :t "
                "AND provider = :p AND external_ids->>'ad_account_id' IS DISTINCT FROM :a"
            ),
            {"t": tenant_id, "p": PROVIDER, "a": ids["ad_account_id"]},
        )
        await vault.store(ctx, vault.LocalKeys.from_env(), PROVIDER, token)
        await session.execute(
            text(
                "UPDATE connections SET external_ids = CAST(:i AS jsonb) "
                "WHERE tenant_id = :t AND provider = :p"
            ),
            {"i": json.dumps(ids), "t": tenant_id, "p": PROVIDER},
        )
        # A Page already routed to another tenant is an error, not a silent takeover.
        owner = await session.scalar(
            text("SELECT tenant_id FROM webhook_routes WHERE external_id = :page"),
            {"page": ids["page_id"]},
        )
        if owner is None:
            await session.execute(
                text(
                    "INSERT INTO webhook_routes (tenant_id, provider, external_id) "
                    "VALUES (:t, 'meta', :page)"
                ),
                {"t": tenant_id, "page": ids["page_id"]},
            )
        elif owner != tenant_id:
            raise ValueError("that Page is connected to another tenant")
        await audit.record(session, tenant_id, "operator", "meta.connected", ids["page_id"])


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
