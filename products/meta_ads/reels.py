"""A client's clip goes to Reel Studio (a separate app, `docs/API.md` there) and comes back as a
reel. Our own claim rules read everything said and shown in it, and the owner approves it.
Nothing here publishes anything.

REEL_URL and REEL_KEY name the Reel Studio server and our one key to it. Its `external_ref` is
our reel id, so sending the same reel twice makes one job.
"""

import json
import logging
import os
import re
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text

from core import alerts, audit, brain, niche, storage
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import compliance

log = logging.getLogger(__name__)
MONTHLY = 20  # [A] reels per client in 30 days: each one costs a model call and server time
LARGEST = 200 * 2**20
GIVE_UP_HOURS = 24
transport: httpx.AsyncBaseTransport | None = None  # tests answer for Reel Studio


class Refused(ValueError):
    """Why a reel cannot be asked for or approved, in words for the screen."""


def configured() -> bool:
    return bool(os.environ.get("REEL_URL") and os.environ.get("REEL_KEY"))


def _studio() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=os.environ["REEL_URL"].rstrip("/"),
        headers={"Authorization": f"Bearer {os.environ['REEL_KEY']}"},
        timeout=180,
        transport=transport,
    )


async def _file(ctx: TenantContext, file_id: Any, kind: str) -> tuple[str, str] | None:
    """(storage key, content type) of one of this client's files."""
    row = (
        await ctx.session.execute(
            text("SELECT storage_key, content_type FROM brand_assets WHERE id = :id AND kind = :k"),
            {"id": file_id, "k": kind},
        )
    ).first()
    return (row.storage_key, row.content_type) if row else None


async def _logo(ctx: TenantContext) -> str | None:
    key: str | None = await ctx.session.scalar(
        text(
            "SELECT storage_key FROM brand_assets WHERE kind = 'logo' "
            "ORDER BY created_at DESC LIMIT 1"
        )
    )
    return key


async def want(
    ctx: TenantContext,
    clip_id: UUID,
    facts: dict[str, str],
    photos: list[tuple[UUID, str]],
    style: str,
    cta_word: str,
) -> UUID:
    """The caller has had the client confirm that the facts are correct."""
    if not configured():
        raise Refused("clip editing is not set up yet")
    if not await _file(ctx, clip_id, "clip"):
        raise LookupError("no such clip")
    for photo_id, _ in photos:
        if not await _file(ctx, photo_id, "photo"):
            raise LookupError("no such photo")
    brand = (await brain.confirmed_facts(ctx)).get("brand_kit")
    if not brand or not await _logo(ctx):
        raise Refused("add your brand colours and logo in the Business Brain first")
    made = await ctx.session.scalar(
        text("SELECT count(*) FROM reels WHERE created_at > now() - interval '30 days'")
    )
    if made >= MONTHLY:
        raise Refused(f"this month's {MONTHLY} reels are used up")
    form = {
        "vertical": "general",
        "language": "en",
        "style": style,
        "business_name": str(brand["name"])[:40],
        "accent": brand["accent"],
        "cta_word": cta_word,
        "facts": {k: v for k, v in facts.items() if v},
        "photo_labels": [label for _, label in photos],
        # The library took these on the client's word that they may use them.
        "confirm_facts": True,
        "confirm_rights": True,
    }
    reel_id: UUID = await ctx.session.scalar(
        text(
            "INSERT INTO reels (tenant_id, clip_id, form, photo_ids) "
            "VALUES (:t, :c, CAST(:f AS jsonb), CAST(:p AS jsonb)) RETURNING id"
        ),
        {
            "t": ctx.tenant_id,
            "c": clip_id,
            "f": json.dumps(form),
            "p": json.dumps([str(i) for i, _ in photos]),
        },
    )
    return reel_id


async def _set(app: Sessions, tenant_id: UUID, reel_id: UUID, status: str, **more: Any) -> None:
    async with tenant_session(app, tenant_id) as session:
        # The owner may have discarded it while we were talking to Reel Studio.
        await session.execute(
            text(
                "UPDATE reels SET status = :s, job_id = coalesce(:job, job_id), "
                "video_key = coalesce(:video, video_key), "
                "words = coalesce(CAST(:words AS jsonb), words), reasons = CAST(:r AS jsonb) "
                "WHERE id = :id AND status IN ('wanted', 'rendering')"
            ),
            {
                "s": status,
                "job": more.get("job"),
                "video": more.get("video"),
                "words": json.dumps(more["words"]) if "words" in more else None,
                "r": json.dumps(more.get("reasons", [])),
                "id": reel_id,
            },
        )


async def _fail(app: Sessions, tenant_id: UUID, reel_id: UUID, reasons: list[str]) -> None:
    await _set(app, tenant_id, reel_id, "failed", reasons=reasons)
    await alerts.operator(
        "A reel could not be made",
        f"Tenant {tenant_id}, reel {reel_id}: {'; '.join(reasons)}",
    )


def _detail(response: httpx.Response) -> str:
    try:
        return str(response.json()["detail"])
    except (ValueError, KeyError, TypeError):
        return f"Reel Studio answered {response.status_code}"


async def _send(app: Sessions, tenant_id: UUID, reel: Any) -> None:
    async with tenant_session(app, tenant_id) as session:
        ctx = TenantContext(tenant_id, session)
        clip = await _file(ctx, reel.clip_id, "clip")
        logo = await _logo(ctx)
        photos = [await _file(ctx, i, "photo") for i in reel.photo_ids]
    if not clip or not logo or not all(photos):
        await _fail(app, tenant_id, reel.id, ["a file for this reel was deleted"])
        return
    store = storage.store()
    files = [
        ("video", ("clip", await store.get(clip[0]), clip[1])),
        ("logo", ("logo", await store.get(logo), "application/octet-stream")),
    ]
    for photo in photos:
        assert photo
        files.append(("photos", ("photo", await store.get(photo[0]), photo[1])))
    async with _studio() as studio:
        response = await studio.post(
            "/jobs", data={"form": json.dumps(reel.form), "external_ref": str(reel.id)}, files=files
        )
    if response.status_code in (200, 201):
        await _set(app, tenant_id, reel.id, "rendering", job=response.json()["id"])
    elif response.status_code in (413, 422):  # about their material: say what
        await _fail(app, tenant_id, reel.id, [_detail(response)])
    elif reel.late:
        await _fail(app, tenant_id, reel.id, [f"not accepted for a day: {_detail(response)}"])
    else:  # our key, their server: tried again on the next run
        log.warning("Reel Studio refused reel %s: %s", reel.id, response.status_code)


def plain(words: str) -> str:
    """One way of writing a number, so a spoken "$1.2 million" matches a typed "$1,200,000".
    Reel Studio has already matched numbers said against the form; this is for our own check."""
    words = re.sub(r"(?<=\d),(?=\d{3})", "", words)
    return re.sub(
        r"(\d+(?:\.\d+)?)\s*((?i:million|thousand)\b|[MKk]\b)",
        lambda m: f"{float(m[1]) * (1e6 if m[2][0] in 'mM' else 1e3):.0f}",
        words,
    )


async def check(ctx: TenantContext, form: dict[str, Any], words: list[str]) -> list[str]:
    """Why what is said and shown may not be used. Empty means it may."""
    claims = await brain.approved_claims(ctx)
    facts = await brain.confirmed_facts(ctx)
    pack = await niche.latest(ctx, str(facts.get("niche_pack", "")))
    support = json.dumps([{k: v for k, v in facts.items() if k != "brand_kit"}, form["facts"]])
    rules = compliance.load_rules().model_copy(update={"max_length": {}})  # these are for feed ads
    _, reasons = compliance.check(
        {str(i): plain(w) for i, w in enumerate(words)},
        list(claims),
        claims,
        plain(support),
        pack.banned_phrases if pack else [],
        rules,
    )
    return reasons


async def _collect(app: Sessions, tenant_id: UUID, reel: Any) -> None:
    async with _studio() as studio:
        response = await studio.get(f"/jobs/{reel.job_id}")
        if response.status_code == 404:
            await _fail(app, tenant_id, reel.id, ["Reel Studio no longer has this job"])
            return
        response.raise_for_status()
        job = response.json()
        if job["status"] in ("flagged", "rejected"):
            await _fail(app, tenant_id, reel.id, [str(r) for r in job["reasons"]])
            return
        if job["status"] != "done":
            if reel.late:
                await _fail(app, tenant_id, reel.id, ["it took more than a day"])
            return
        video = bytearray()
        async with studio.stream("GET", f"/jobs/{reel.job_id}/download") as download:
            download.raise_for_status()
            async for chunk in download.aiter_bytes():
                video += chunk
                if len(video) > LARGEST:
                    await _fail(app, tenant_id, reel.id, ["the finished video is too large"])
                    return
    result = job["result"]
    words = [str(result["transcript"]), *map(str, result["on_screen_text"])]
    async with tenant_session(app, tenant_id) as session:
        reasons = await check(TenantContext(tenant_id, session), reel.form, words)
    key = storage.tenant_key(tenant_id, "reels", f"{reel.id}.mp4")
    await storage.store().put(key, bytes(video), "video/mp4")
    status = "blocked" if reasons else "ready"
    await _set(app, tenant_id, reel.id, status, video=key, words=words, reasons=reasons)


async def run(app: Sessions, tenant_id: UUID) -> None:
    """Send what was asked for and fetch what is finished. A server that cannot be reached is
    tried again next time, for a day."""
    if not configured():
        return
    async with tenant_session(app, tenant_id) as session:
        open_reels = list(
            await session.execute(
                text(
                    "SELECT id, clip_id, form, photo_ids, status, job_id, "
                    "created_at < now() - make_interval(hours => :h) AS late FROM reels "
                    "WHERE status IN ('wanted', 'rendering') ORDER BY created_at"
                ),
                {"h": GIVE_UP_HOURS},
            )
        )
    for reel in open_reels:
        try:
            await (_send if reel.status == "wanted" else _collect)(app, tenant_id, reel)
        except Exception:
            log.exception("reel %s of tenant %s did not move", reel.id, tenant_id)
            if reel.late:
                await _fail(app, tenant_id, reel.id, ["Reel Studio could not be reached"])


async def as_ad(
    ctx: TenantContext, reel_id: UUID, plan_id: UUID, words: dict[str, str], by: str
) -> UUID:
    """An approved reel becomes one more ad in a plan, to be launched with the others: paused,
    read back, and only then switched on. `words` are the text shown with the video."""
    reel = (
        await ctx.session.execute(
            text("SELECT status, video_key, form, words FROM reels WHERE id = :id"),
            {"id": reel_id},
        )
    ).first()
    if not reel:
        raise LookupError("no such reel")
    if reel.status != "approved":
        raise Refused("approve the reel first")
    ready = await ctx.session.scalar(
        text(
            "SELECT 1 FROM ad_plans p WHERE p.id = :p AND p.status = 'ready' "
            "AND NOT EXISTS (SELECT 1 FROM launches l WHERE l.plan_id = p.id "
            "AND l.status IN ('requested', 'live')) "
            "AND NOT EXISTS (SELECT 1 FROM ad_additions a WHERE a.plan_id = p.id)"
        ),
        {"p": plan_id},
    )
    if not ready:
        raise Refused("choose a plan that is ready and not yet launched")
    if await ctx.session.scalar(
        text("SELECT 1 FROM creatives WHERE plan_id = :p AND video_key = :k"),
        {"p": plan_id, "k": reel.video_key},
    ):
        raise Refused("that reel is already in this plan")
    claims = await brain.approved_claims(ctx)
    facts = await brain.confirmed_facts(ctx)
    pack = await niche.latest(ctx, str(facts.get("niche_pack", "")))
    rules = compliance.for_fields(compliance.load_rules(), words)
    # As the launch will check them again: no claim is cited, so the facts must carry them.
    _, reasons = compliance.check(
        words,
        [],
        claims,
        json.dumps({k: v for k, v in facts.items() if k != "brand_kit"}),
        pack.banned_phrases if pack else [],
        rules,
    )
    reasons += await check(ctx, reel.form, reel.words)  # claims may have changed since
    said = " . ".join([*words.values(), *reel.words])
    category, doubt = compliance.category(said, "NONE", rules)
    if category != "NONE":
        reasons.append(f"a video ad in a special ad category is not supported yet: {doubt}")
    if reasons:
        raise Refused("; ".join(dict.fromkeys(reasons)))
    made: UUID = await ctx.session.scalar(
        text(
            "INSERT INTO creatives (tenant_id, plan_id, content, verdict, reasons, video_key) "
            "VALUES (:t, :p, CAST(:c AS jsonb), 'pass', '[]', :k) RETURNING id"
        ),
        {
            "t": ctx.tenant_id,
            "p": plan_id,
            "c": json.dumps({**words, "claim_ids": [], "angle": "reel"}),
            "k": reel.video_key,
        },
    )
    await audit.record(ctx.session, ctx.tenant_id, by, "reel.used_as_ad", str(reel_id))
    return made


async def approve(ctx: TenantContext, reel_id: UUID, by: str) -> None:
    done = await ctx.session.scalar(
        text(
            "UPDATE reels SET status = 'approved', approved_by = :u, approved_at = now() "
            "WHERE id = :id AND status = 'ready' RETURNING id"
        ),
        {"id": reel_id, "u": by},
    )
    if not done:
        await _there(ctx, reel_id)
        raise Refused("only a finished reel that passed the checks can be approved")
    await audit.record(ctx.session, ctx.tenant_id, by, "reel.approved", str(reel_id))


async def discard(ctx: TenantContext, reel_id: UUID, by: str) -> None:
    await _there(ctx, reel_id)
    await ctx.session.execute(
        text("UPDATE reels SET status = 'discarded' WHERE id = :id"), {"id": reel_id}
    )
    await audit.record(ctx.session, ctx.tenant_id, by, "reel.discarded", str(reel_id))


async def _there(ctx: TenantContext, reel_id: UUID) -> None:
    if not await ctx.session.scalar(text("SELECT 1 FROM reels WHERE id = :id"), {"id": reel_id}):
        raise LookupError("no such reel")


async def shown(ctx: TenantContext) -> dict[str, Any]:
    found = await ctx.session.execute(
        text(
            "SELECT id, status, created_at, reasons, words, form->'facts'->>'offering' AS title "
            "FROM reels WHERE status <> 'discarded' ORDER BY created_at DESC LIMIT 50"
        )
    )
    return {"available": configured(), "reels": [dict(r._mapping) for r in found]}
