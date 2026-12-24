"""The phase 4 gate: make ads from a brief with the real model and look at them.

    python -m apps.preview_ads briefs/mine.yaml review.html

Costs money. Creates a temporary tenant, uses the real pipeline, then deletes the tenant.
"""

import asyncio
import base64
import json
import os
import sys
from html import escape
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import text

from core import ai, storage, tenancy
from core.db import Sessions, make_sessions, tenant_session
from core.registry import discover, install
from products.meta_ads import generate


def page(plan: Any, ads: list[Any], images: dict[str, bytes]) -> str:
    out = [
        "<!doctype html><meta charset='utf-8'><title>Ads to review</title>",
        "<style>body{font-family:system-ui;max-width:40rem;margin:2rem auto;padding:0 1rem}"
        "img{width:100%}article{border-top:2px solid #8884;padding:1rem 0}"
        "p{white-space:pre-wrap}</style>",
        f"<h1>{len(ads)} ads</h1><p>Plan {escape(plan.status)} {escape(plan.error or '')}</p>",
    ]
    for n, ad in enumerate(ads, 1):
        content = ad.content
        out.append(f"<article><h2>{n}. {escape(content['angle'])}: {ad.verdict}</h2>")
        if ad.reasons:
            out.append(f"<p><b>{escape('; '.join(ad.reasons))}</b></p>")
        out.append(f"<p>{escape(content['primary_text'])}</p>")
        if ad.image_key:
            data = base64.b64encode(images[ad.image_key]).decode()
            out.append(f"<img alt='ad image' src='data:image/png;base64,{data}'>")
        headline, description = escape(content["headline"]), escape(content["description"])
        out.append(f"<h3>{headline}</h3><p>{description}</p></article>")
    return "".join(out)


async def preview(app: Sessions, brief: dict[str, Any], out: Path) -> None:
    tenant = await tenancy.create_tenant(
        app, "preview", "Ad preview", "Australia/Sydney", "AUD"
    )
    try:
        async with tenant_session(app, tenant) as session:
            for key, value in brief["facts"].items():
                await session.execute(
                    text(
                        "INSERT INTO brain_facts (tenant_id, key, value, source, confirmed_by, "
                        "confirmed_at) VALUES (:t, :k, CAST(:v AS jsonb), 'client', 'preview', "
                        "now())"
                    ),
                    {"t": tenant, "k": key, "v": json.dumps(value)},
                )
            for claim in brief["claims"]:
                await session.execute(
                    text(
                        "INSERT INTO claims (tenant_id, text, proof, approved_by, approved_at) "
                        "VALUES (:t, :x, :p, 'preview', now())"
                    ),
                    {"t": tenant, "x": claim["text"], "p": claim["proof"]},
                )
        await install(app, tenant, discover()["meta_ads"])
        async with tenant_session(app, tenant) as session:
            await session.execute(
                text("INSERT INTO ad_plans (tenant_id, ads) VALUES (:t, :n)"),
                {"t": tenant, "n": brief.get("ads", 10)},
            )
        await generate.run(app, tenant)
        async with tenant_session(app, tenant) as session:
            plan = (await session.execute(text("SELECT status, error FROM ad_plans"))).one()
            ads = (
                await session.execute(
                    text(
                        "SELECT content, verdict, reasons, image_key FROM creatives "
                        "ORDER BY created_at"
                    )
                )
            ).all()
            spent = await session.scalar(
                text("SELECT coalesce(sum(coalesce(actual, reserved)), 0) FROM llm_usage")
            )
        images = {a.image_key: await storage.store().get(a.image_key) for a in ads if a.image_key}
        out.write_text(page(plan, list(ads), images), "utf-8")  # noqa: ASYNC240 - a script
        print(f"{plan.status}: {len(ads)} ads, about US${spent / 1_000_000:.2f}. Open {out}")
    finally:
        await storage.store().delete_prefix(f"{tenant}/")
        async with tenant_session(app, tenant) as session:
            await tenancy.delete_tenant(session, tenant)


def main() -> None:
    brief_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    words = brief_path.read_text("utf-8")
    if "FILL IN" in words:
        sys.exit(f"{brief_path}: replace every FILL IN with something true first")
    ai.backend = ai.claude
    asyncio.run(
        preview(make_sessions(os.environ["DATABASE_URL"]), yaml.safe_load(words), out)
    )


if __name__ == "__main__":
    main()
