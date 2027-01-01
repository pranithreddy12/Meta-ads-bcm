"""Turn an approved plan into ads. Code only: create PAUSED, read back, compare, then activate.

Every write asks the policy engine again, so a kill switch or a new mandate stops a launch
half way. Nothing is created without first looking for it by its unique name, so a timeout or a
crash never makes a second copy. The campaign is switched on last: until then nothing delivers.
"""

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import text

from core import ai, alerts, audit, brain, business, mandates, niche, policy, storage
from core.contract import ActionKind, ProposedAction, TenantContext
from core.db import Sessions, tenant_session
from products.meta_ads import compliance, ingest, optimiser, sync
from products.meta_ads.meta.client import (
    DELIVERS,
    AccountRestricted,
    Kind,
    MetaClient,
    MetaError,
    RateLimited,
    Status,
)
from products.meta_ads.meta.leads import may_claude_act_live, may_read_live, may_write_live
from products.meta_ads.meta.write import LiveMeta

log = logging.getLogger(__name__)

# Set by the process entry point, like ingest.simulated_source.
simulated_writer: MetaClient | None = None


class Blocked(Exception): ...


class Mismatch(Exception): ...


class Processing(Exception):
    """Meta is still working on a video. Not an error: look again shortly, unless `late`."""

    def __init__(self, late: bool) -> None:
        super().__init__(
            "Meta never got the video ready" if late else "waiting for Meta to process the video"
        )
        self.late = late


def action(row: Any, creatives: list[str]) -> ProposedAction:
    """What the owner approves. Any change to it needs a new click."""
    return ProposedAction(
        name="launch",
        kind=ActionKind.SPEND,
        target=row["campaign_name"],
        account_id=row["account_id"],
        params={"creatives": creatives},
        mandate_version=row["mandate_version"],
        daily_budget_minor=row["daily_budget"],
        offer=row["offer"],
        locations=tuple(row["locations"]),
        area=row["area"],
    )


SPECIAL_KM = 25  # [A] Meta's least radius for job, credit and housing ads, where it has one


def consent_words(email: str, also: Mapping[str, Any] | None) -> str:
    return f"{email} . {also['text']}" if also else email


def wording(ads: Sequence[Mapping[str, Any]], questions: Sequence[Mapping[str, Any]]) -> str:
    """Everything a reader of the ads and the form would see, for the category rules."""
    parts = [
        str(v) for ad in ads for k, v in ad.items() if k not in ("claim_ids", "angle", "round")
    ]
    return " . ".join(parts + [str(q["label"]) for q in questions])


def scored(pack: niche.NichePack) -> set[str]:
    """Questions the score reads. Leave one out and every lead is unscored."""
    return {str(rule["question"]) for rule in pack.score_rules}


def asked(pack: niche.NichePack, facts: dict[str, Any]) -> list[niche.Question]:
    """The questions the client chose from their industry pack, or its first three."""
    offered = {q.key: q for q in pack.form_questions}
    chosen = facts.get("lead_questions")
    keys = chosen if isinstance(chosen, list) else []
    picked = [offered[k] for k in keys if isinstance(k, str) and k in offered]
    complete = scored(pack) <= {q.key for q in picked}
    return picked[:3] if picked and complete else pack.form_questions[:3]


async def request(
    ctx: TenantContext,
    plan_id: UUID,
    daily_budget: int,
    user: str,
    answer: str | None = None,
) -> UUID:
    """Write down what should exist. ValueError says why it cannot. `answer` is the owner's
    decision on the special ad category, used only when the rules are not sure."""
    plan: Any = await ctx.session.scalar(
        text("SELECT content FROM ad_plans WHERE id = :id AND status = 'ready'"), {"id": plan_id}
    )
    if plan is None:
        raise ValueError("that plan is not ready")
    ads = (
        await ctx.session.execute(
            text(
                "SELECT id, content, image_key, video_key FROM creatives c "
                "WHERE plan_id = :p AND verdict = 'pass' AND (video_key IS NULL OR EXISTS "
                "(SELECT 1 FROM reels r WHERE r.video_key = c.video_key "
                "AND r.status = 'approved')) ORDER BY created_at, id"
            ),
            {"p": plan_id},
        )
    ).all()
    if not ads:
        raise ValueError("no ad in that plan passed the checks")
    mandate = await mandates.latest(ctx)
    if mandate is None:
        raise ValueError("sign a mandate first")
    if plan["offer"] not in mandate.offers:
        raise ValueError("the mandate does not cover that offer")
    countries = sorted(mandate.locations)
    if not all(len(c) == 2 and c.isalpha() and c.isupper() for c in countries):
        raise ValueError("mandate locations must be two-letter country codes")
    settings = await business.load(ctx)
    if settings and settings.area != mandate.area:
        raise ValueError("where you sell has changed: sign your limits again for the new area")
    area = mandate.area.model_dump() if mandate.area else None
    conn = await ingest.connection(ctx)
    needed = ("page_id", "ad_account_id", "consent_key", "consent_text")
    if conn is None or not all(conn.ids.get(k) for k in needed):
        raise ValueError("connect Meta, with the consent wording, first")
    facts = await brain.confirmed_facts(ctx)
    links = (str(facts.get(k, "")) for k in ("privacy_url", "booking_link"))
    if not all(link.startswith("https://") for link in links):
        raise ValueError("confirm https privacy_url and booking_link facts first")

    pack = await niche.latest(ctx, str(facts.get("niche_pack", "")))
    if pack is None:
        raise ValueError("choose a niche pack first: its questions make the lead form")

    rules = compliance.load_rules()
    questions = [q.model_dump() for q in asked(pack, facts)]
    support = json.dumps({k: v for k, v in facts.items() if k != "brand_kit"})
    legal = await ctx.session.scalar(text("SELECT legal_name FROM tenants"))
    also = settings.also_consent(str(legal)) if settings else None
    if also and not legal:
        raise ValueError("add your business's legal name first")
    wrong = compliance.check_form(
        questions,
        consent_words(conn.ids["consent_text"], also),
        pack.banned_phrases,
        support,
        rules,
    )
    if wrong:
        raise ValueError(f"the lead form does not pass the checks: {'; '.join(wrong)}")
    decided, doubt = compliance.category(
        wording([a.content for a in ads], questions), plan["special_ad_category"], rules
    )
    by = "rules"
    if decided is None:
        if answer not in ("NONE", "EMPLOYMENT"):
            raise ValueError(f"a person needs to decide the special ad category: {doubt}")
        decided, by = answer, user
    if area and decided != "NONE" and area["radius_km"] < SPECIAL_KM:
        raise ValueError(f"Meta needs at least {SPECIAL_KM} km around the point for these ads")

    launch_id = uuid4()
    short = f"{str(ctx.tenant_id)[:8]}_{str(plan_id)[:8]}_{mandate.version}"

    def named(kind: Kind) -> str:
        return f"{short}_{kind.value}_{uuid4().hex}"

    objects: list[tuple[Kind, str, dict[str, Any]]] = [
        (
            Kind.LEAD_FORM,
            named(Kind.LEAD_FORM),
            {
                "questions": questions,
                "privacy_url": facts["privacy_url"],
                "follow_up_url": facts["booking_link"],
                "consent_key": conn.ids["consent_key"],
                "consent_text": conn.ids["consent_text"],
                **({"also_consent": also} if also else {}),
            },
        ),
        (
            Kind.CAMPAIGN,
            named(Kind.CAMPAIGN),
            {
                "objective": "leads",
                "daily_budget_minor": daily_budget,
                # Meta's own limit on this campaign, so it stops even if we are broken. It is
                # never raised by us. An account limit would also stop the client's own ads.
                "spend_cap_minor": mandate.monthly_cap,
                "special_ad_category": decided,
                "category_by": by,
            },
        ),
        (
            Kind.AD_SET,
            named(Kind.AD_SET),
            {"countries": countries, **({"area": area} if area else {})},
        ),
    ]
    for ad in ads:
        content = {k: ad.content[k] for k in ("primary_text", "headline", "description")}
        media = {"video_key": ad.video_key} if ad.video_key else {"image_key": ad.image_key}
        objects.append((Kind.CREATIVE, named(Kind.CREATIVE), {**content, **media}))
        objects.append((Kind.AD, named(Kind.AD), {"creative_id_of": str(ad.id)}))

    row = {
        "campaign_name": objects[1][1],
        "account_id": conn.ids["ad_account_id"],
        "mandate_version": mandate.version,
        "daily_budget": daily_budget,
        "offer": plan["offer"],
        "locations": countries,
        "area": area,
    }
    digest = policy.action_hash(action(row, [str(a.id) for a in ads]))
    await ctx.session.execute(
        text(
            "INSERT INTO launches (id, tenant_id, plan_id, account_id, campaign_name, offer, "
            "locations, area, daily_budget, mandate_version, approved_hash, approved_by) VALUES "
            "(:id, :t, :p, :account_id, :campaign_name, :offer, CAST(:loc AS jsonb), "
            "CAST(:where AS jsonb), :daily_budget, :mandate_version, :h, :u)"
        ),
        {
            **row,
            "loc": json.dumps(countries),
            "where": json.dumps(area) if area else None,
            "id": launch_id,
            "t": ctx.tenant_id,
            "p": plan_id,
            "h": digest,
            "u": user,
        },
    )
    for seq, (kind, name, spec) in enumerate(objects):
        await ctx.session.execute(
            text(
                "INSERT INTO desired_objects (tenant_id, launch_id, seq, kind, name, spec) "
                "VALUES (:t, :l, :s, :k, :n, CAST(:spec AS jsonb))"
            ),
            {
                "t": ctx.tenant_id,
                "l": launch_id,
                "s": seq,
                "k": kind.value,
                "n": name,
                "spec": json.dumps(spec),
            },
        )
    await audit.record(
        ctx.session, ctx.tenant_id, user, "launch.requested", str(launch_id), after=row
    )
    return launch_id


def client_for(conn: ingest.Connection) -> MetaClient:
    account = conn.ids["ad_account_id"]
    if may_write_live(account):
        return LiveMeta(conn.token, conn.ids["page_id"])
    # A real account we may only read is never "launched" into the simulator.
    if may_read_live(account) or simulated_writer is None:
        raise ingest.NotAllowed("live writes are off for this ad account")
    return simulated_writer


def simulated(conn: ingest.Connection) -> bool:
    """Would writes to this account go to the simulator? Recommendations may act on no other."""
    try:
        return client_for(conn) is simulated_writer
    except ingest.NotAllowed:
        return False


def may_act(conn: ingest.Connection) -> bool:
    """May advice and Claude's picks be carried out on this account? On the pretend one, or on a
    real one that was switched on for it."""
    return may_claude_act_live(conn.ids.get("ad_account_id", "")) or simulated(conn)


async def brain_drives(ctx: TenantContext) -> str | None:
    """The mode, when Claude picks this business's steps and they are carried out
    (docs/BRAIN.md). None with AI off, in shadow, and on a real ad account not switched on."""
    if ai.backend is None:
        return None
    conn = await ingest.connection(ctx)
    if conn is not None and not may_act(conn):
        return None
    found = policy.effective_mode(await policy.load_controls(ctx, "meta_ads", datetime.now(UTC)))
    if found == "autopilot":
        english = brain.reads_english(await brain.confirmed_facts(ctx))
        found = "autopilot" if english else "supervised"
    return None if found == "shadow" else found


async def owner_has_launched(ctx: TenantContext) -> bool:
    """The owner approved a first launch themselves, on this account and with the same kind of
    money, so later ads may go out without them. A pretend launch earns no trust with real
    money."""
    conn = await ingest.connection(ctx)
    if conn is None:
        return False
    return bool(
        await ctx.session.scalar(
            text(
                "SELECT EXISTS (SELECT FROM launches WHERE status = 'live' "
                "AND approved_by <> 'brain' AND account_id = :a AND real = :real)"
            ),
            {"a": conn.ids.get("ad_account_id"), "real": not simulated(conn)},
        )
    )


async def claude_may_release(ctx: TenantContext) -> bool:
    """May something go out on Claude's say-so alone? Asked when it picks, and again just before
    what it approved is sent: the account, the switches or the mode may have changed since."""
    return await brain_drives(ctx) == "autopilot" and await owner_has_launched(ctx)


def reader_for(conn: ingest.Connection) -> MetaClient:
    """For reads only, so a real account we may not write to can still be checked."""
    account = conn.ids["ad_account_id"]
    if may_read_live(account) or may_write_live(account):
        return LiveMeta(conn.token, conn.ids["page_id"])
    if simulated_writer is None:
        raise ingest.NotAllowed("live reads are off for this ad account")
    return simulated_writer


class Run:
    def __init__(
        self, app: Sessions, tenant_id: UUID, launch: Mapping[str, Any], client: MetaClient
    ) -> None:
        self.app, self.tenant_id, self.launch, self.client = app, tenant_id, launch, client
        self.account: str = launch["account_id"]
        self.config = policy.load_config()
        self.creatives: list[str] = []
        self.objects: list[dict[str, Any]] = []

    async def load(self) -> None:
        async with tenant_session(self.app, self.tenant_id) as session:
            ctx = TenantContext(self.tenant_id, session)
            found = await session.execute(
                text(
                    "SELECT id, seq, kind, name, spec, meta_id FROM desired_objects "
                    "WHERE launch_id = :l AND NOT spec ? 'dropped' ORDER BY seq"
                ),
                {"l": self.launch["id"]},
            )
            self.objects = [dict(r._mapping) for r in found]
            self.creatives = [
                o["spec"]["creative_id_of"] for o in self.objects if o["kind"] == Kind.AD
            ]
            # A reel discarded since it was chosen is not uploaded.
            for spec in (o["spec"] for o in self.objects if not o["meta_id"]):
                if "video_key" in spec and not await session.scalar(
                    text("SELECT 1 FROM reels WHERE video_key = :v AND status = 'approved'"),
                    {"v": spec["video_key"]},
                ):
                    raise Blocked("a reel in these ads is no longer approved")
            # A claim revoked since the ad was written takes the ad with it.
            claims = await brain.approved_claims(ctx)
            facts = await brain.confirmed_facts(ctx)
            pack = await niche.latest(ctx, str(facts.get("niche_pack", "")))
            support = json.dumps({k: v for k, v in facts.items() if k != "brand_kit"})
            words = []
            for creative_id in self.creatives:
                content: Any = await session.scalar(
                    text("SELECT content FROM creatives WHERE id = :id"), {"id": creative_id}
                )
                cited = content.pop("claim_ids")
                content.pop("round", None)  # what a round changed: not words of the ad
                rules = compliance.load_rules()
                if content.pop("angle") == "reel":
                    rules = compliance.for_fields(rules, content)
                verdict, reasons = compliance.check(
                    content,
                    cited,
                    claims,
                    support,
                    pack.banned_phrases if pack else [],
                    rules,
                )
                if verdict != "pass":
                    raise Blocked(f"an ad no longer passes the checks: {'; '.join(reasons)}")
                words.append(content)
            questions = []
            for form in (o["spec"] for o in self.objects if o["kind"] == Kind.LEAD_FORM):
                wrong = compliance.check_form(
                    form["questions"],
                    consent_words(form["consent_text"], form.get("also_consent")),
                    pack.banned_phrases if pack else [],
                    support,
                    compliance.load_rules(),
                )
                if wrong:
                    raise Blocked(f"the lead form no longer passes the checks: {'; '.join(wrong)}")
                questions += form["questions"]
            campaign = self.objects[1]["spec"]
            decided, doubt = compliance.category(
                wording(words, questions), "NONE", compliance.load_rules()
            )
            # A person's answer stands while the rules are unsure; a clear rule overrides it.
            unanswered = decided is None and campaign.get("category_by") == "rules"
            if unanswered or decided not in (None, campaign["special_ad_category"]):
                raise Blocked(f"the special ad category needs deciding again: {doubt or decided}")

    async def gate(self) -> None:
        """Ask the policy engine, with what is true now, before every write."""
        async with tenant_session(self.app, self.tenant_id) as session:
            ctx = TenantContext(self.tenant_id, session)
            snapshot = await optimiser.snapshot(ctx, datetime.now(UTC))
            ours = self.meta_id(1)
            committed = snapshot.committed
            if committed is not None and ours:  # not counted twice when resuming
                committed = {k: v for k, v in committed.items() if k != ours}
            snapshot = replace(
                snapshot,
                committed=committed,
                launching=True,
                approved_hash=self.launch["approved_hash"],
            )
            verdict = await policy.decide(
                ctx, action(self.launch, self.creatives), snapshot, self.config
            )
        if isinstance(verdict, policy.Denied):
            raise Blocked(", ".join(verdict.reasons))
        await asyncio.sleep(self.config.write_pace_seconds)

    async def wrote(self, target: str, what: str) -> None:
        async with tenant_session(self.app, self.tenant_id) as session:
            await audit.record(
                session, self.tenant_id, "launcher", "meta.write", target, after={"did": what}
            )
            # A write that worked breaks a run of errors.
            await session.execute(
                text("UPDATE ad_accounts SET consecutive_errors = 0 WHERE external_id = :a"),
                {"a": self.account},
            )

    def meta_id(self, seq: int) -> str | None:
        return next((o["meta_id"] for o in self.objects if o["seq"] == seq), None)

    def spec(self, obj: dict[str, Any]) -> dict[str, Any]:
        """The stored spec with the ids of the objects it hangs from."""
        spec = dict(obj["spec"])
        if obj["kind"] == Kind.AD_SET:
            spec["campaign_id"] = self.meta_id(1)
        elif obj["kind"] == Kind.CREATIVE:
            # The newest form made before it: a changed form is for the ads that come after.
            forms = [o for o in self.objects if o["kind"] == Kind.LEAD_FORM and o["meta_id"]]
            spec["form_id"] = next(
                (f["meta_id"] for f in reversed(forms) if f["seq"] < obj["seq"]), None
            )
        elif obj["kind"] == Kind.AD:
            spec["ad_set_id"] = self.meta_id(2)
            spec["creative_id"] = self.meta_id(obj["seq"] - 1)
        return spec

    async def ensure(self, obj: dict[str, Any]) -> None:
        if obj["meta_id"]:
            return
        kind = Kind(obj["kind"])
        found = await self.client.find(self.account, kind, obj["name"])
        if len(found) > 1:
            raise Mismatch(f"more than one {kind} is named {obj['name']}")
        if found:
            meta_id = found[0]
        else:
            if kind is Kind.CAMPAIGN:
                await self.cap(obj)
            spec = self.spec(obj)
            if kind is Kind.CREATIVE:
                if "video_key" in spec:
                    image = await self.video(obj)
                    spec = self.spec(obj)
                else:
                    image = await storage.store().get(spec.pop("image_key"))
                await self.gate()
                spec["image_hash"] = await self.client.upload_image(self.account, image)
                await self.wrote(obj["name"], "image")
                await self.keep(obj, "image_hash", spec["image_hash"])
            await self.gate()
            meta_id = await self.client.create(self.account, kind, obj["name"], spec)
            await self.wrote(meta_id, f"create {kind}")
        async with tenant_session(self.app, self.tenant_id) as session:
            await session.execute(
                text("UPDATE desired_objects SET meta_id = :m WHERE id = :id"),
                {"m": meta_id, "id": obj["id"]},
            )
        obj["meta_id"] = meta_id

    async def video(self, obj: dict[str, Any]) -> bytes:
        """Uploads it once, then returns Meta's picture of it, which the ad needs."""
        video_id = obj["spec"].get("video_id")
        if not video_id:
            await self.gate()
            data = await storage.store().get(obj["spec"]["video_key"])
            video_id = await self.client.upload_video(self.account, data)
            await self.wrote(obj["name"], "video")
            await self.keep(obj, "video_id", video_id)
        picture = await self.client.video_picture(video_id)
        if picture is None:
            # A day from the first look that found it unready. retry() starts the day again.
            since = obj["spec"].get("waiting_since")
            if not since:
                since = datetime.now(UTC).isoformat()
                await self.keep(obj, "waiting_since", since)
            raise Processing(datetime.fromisoformat(since) < datetime.now(UTC) - timedelta(days=1))
        return picture

    async def cap(self, obj: dict[str, Any]) -> None:
        """The new campaign's share of what is left this month, taken from the others first."""
        from products.meta_ads import spend_caps  # it imports this module

        try:
            share = await spend_caps.make_room(
                self.app,
                self.tenant_id,
                self.client,
                obj["spec"]["daily_budget_minor"],
                datetime.now(UTC),
            )
        except spend_caps.Failed as why:
            raise Blocked(f"no room for its spend cap: {why}") from why
        if share <= 0:
            raise Blocked("nothing is left of this month's cap for its spend cap")
        await self.keep(obj, "spend_cap_minor", share)

    async def keep(self, obj: dict[str, Any], key: str, value: str | int) -> None:
        """Remembered before the object is made: read-back compares against it."""
        obj["spec"] = {**obj["spec"], key: value}
        async with tenant_session(self.app, self.tenant_id) as session:
            await session.execute(
                text("UPDATE desired_objects SET spec = CAST(:s AS jsonb) WHERE id = :id"),
                {"s": json.dumps(obj["spec"]), "id": obj["id"]},
            )

    async def verify(self, only: list[dict[str, Any]] | None = None) -> None:
        for obj in self.objects if only is None else only:
            kind = Kind(obj["kind"])
            read = await self.client.get(kind, obj["meta_id"])
            wrong = self.client.differences(kind, obj["name"], self.spec(obj), read)
            if wrong:
                raise Mismatch(f"{kind} {read.id} differs from the plan in: {', '.join(wrong)}")

    async def activate(self, only: list[dict[str, Any]] | None = None) -> None:
        # Ads, then the ad set, then the campaign: nothing delivers until the last step.
        for obj in sorted(
            (o for o in (self.objects if only is None else only) if o["kind"] in DELIVERS),
            key=lambda o: (Kind.AD, Kind.AD_SET, Kind.CAMPAIGN).index(Kind(o["kind"])),
        ):
            kind = Kind(obj["kind"])
            if (await self.client.get(kind, obj["meta_id"])).status is Status.ACTIVE:
                continue
            await self.gate()
            await self.client.set_status(obj["meta_id"], Status.ACTIVE)
            await self.wrote(obj["meta_id"], "activate")
            if (await self.client.get(kind, obj["meta_id"])).status is not Status.ACTIVE:
                raise Mismatch(f"{kind} {obj['meta_id']} did not switch on")


async def _finish(
    app: Sessions, tenant_id: UUID, launch_id: UUID, status: str, error: str | None
) -> None:
    async with tenant_session(app, tenant_id) as session:
        await session.execute(
            text("UPDATE launches SET status = :s, error = :e WHERE id = :id"),
            {"s": status, "e": error, "id": launch_id},
        )
        await audit.record(
            session,
            tenant_id,
            "launcher",
            f"launch.{status}",
            str(launch_id),
            after={"reasons": error or "Your new ads are live."},
        )


async def count_error(app: Sessions, tenant_id: UUID, account: str, to: int | None = None) -> int:
    async with tenant_session(app, tenant_id) as session:
        return int(
            await session.scalar(
                text(
                    "UPDATE ad_accounts SET consecutive_errors = "
                    "coalesce(CAST(:to AS int), consecutive_errors + 1) "
                    "WHERE external_id = :a RETURNING consecutive_errors"
                ),
                {"to": to, "a": account},
            )
            or 0
        )


async def failed_write(app: Sessions, tenant_id: UUID, account: str) -> bool:
    """One more error in a row. True when that stops the queue, which alerts."""
    limit = policy.load_config().max_consecutive_errors
    errors = await count_error(app, tenant_id, account)
    if errors == limit:
        await alerts.operator(
            "Write queue stopped",
            f"Tenant {tenant_id}, account {account}: {limit} errors in a row. Nothing more is "
            "written until someone looks.",
        )
    return errors >= limit


async def freeze(app: Sessions, tenant_id: UUID, account: str) -> None:
    """Meta restricted the account: no more writes, and a person is told."""
    await count_error(app, tenant_id, account, policy.load_config().max_consecutive_errors)
    async with tenant_session(app, tenant_id) as session:
        told = await session.scalar(
            text(
                "SELECT 1 FROM audit_log WHERE action = 'account.restricted' AND target = :a "
                "AND created_at > now() - interval '1 day'"
            ),
            {"a": account},
        )
        if not told:
            await audit.record(session, tenant_id, "launcher", "account.restricted", account)
    await alerts.operator(
        "Ad account restricted", f"Tenant {tenant_id}, account {account}: writes are frozen."
    )


async def run(app: Sessions, tenant_id: UUID) -> None:
    """Take one launch. It stays 'requested' until it is live or stopped, so a crash resumes."""
    async with tenant_session(app, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    "SELECT * FROM launches WHERE status = 'requested' AND not_before <= now() "
                    "ORDER BY created_at LIMIT 1"
                )
            )
        ).first()
    if row is None:
        return
    launch = dict(row._mapping)
    account = launch["account_id"]
    # One write queue per ad account: the lock lasts as long as this transaction.
    async with app() as lock, lock.begin():
        if not await lock.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:a, 2))"), {"a": account}
        ):
            return
        from products.meta_ads import preflight  # it imports this module

        try:
            async with tenant_session(app, tenant_id) as session:
                conn = await ingest.connection(TenantContext(tenant_id, session))
            if conn is None or conn.ids.get("ad_account_id") != account:
                raise Blocked("the ad account is no longer connected")
            if launch["approved_by"] == "brain":
                async with tenant_session(app, tenant_id) as session:
                    if not await claude_may_release(TenantContext(tenant_id, session)):
                        raise Blocked("Claude may no longer launch this without your click")
            client = client_for(conn)
            work = Run(app, tenant_id, launch, client)
            await sync.sync(app, tenant_id)  # caps and account health are judged on fresh data
            await work.load()
            async with tenant_session(app, tenant_id) as session:
                checks = await preflight.run(TenantContext(tenant_id, session))
            if failed := preflight.failures(checks):
                raise Blocked(failed)
            for obj in work.objects:
                await work.ensure(obj)
            await work.verify()
            await work.activate()
        except Processing as error:
            if error.late:
                await _finish(app, tenant_id, launch["id"], "failed", str(error))
                return
            async with tenant_session(app, tenant_id) as session:
                await session.execute(
                    text("UPDATE launches SET not_before = :t, error = :e WHERE id = :id"),
                    {
                        "t": datetime.now(UTC) + timedelta(minutes=1),
                        "e": str(error),
                        "id": launch["id"],
                    },
                )
        except Blocked as error:
            await _finish(app, tenant_id, launch["id"], "blocked", str(error))
        except Mismatch as error:
            log.error("launch stopped for tenant %s: %s", tenant_id, error)
            await _finish(app, tenant_id, launch["id"], "mismatch", str(error))
            await alerts.operator(
                "Read-back mismatch, launch stopped", f"Tenant {tenant_id}: {error}"
            )
        except AccountRestricted:
            log.error("ad account of tenant %s is restricted: writes frozen", tenant_id)
            await freeze(app, tenant_id, account)
            await _finish(app, tenant_id, launch["id"], "blocked", "the ad account is restricted")
        except (MetaError, httpx.HTTPError) as error:
            if await failed_write(app, tenant_id, account):
                log.error("write queue stopped for tenant %s: %s", tenant_id, error)
                await _finish(app, tenant_id, launch["id"], "failed", str(error))
                return
            wait = timedelta(minutes=15 if isinstance(error, RateLimited) else 1)
            log.warning("launch will retry for tenant %s: %s", tenant_id, error)
            async with tenant_session(app, tenant_id) as session:
                await session.execute(
                    text("UPDATE launches SET not_before = :t, error = :e WHERE id = :id"),
                    {"t": datetime.now(UTC) + wait, "e": str(error), "id": launch["id"]},
                )
        except Exception:
            log.exception("launch failed for tenant %s", tenant_id)
            await _finish(
                app, tenant_id, launch["id"], "failed", "something went wrong on our side"
            )
        else:
            await count_error(app, tenant_id, account, 0)
            async with tenant_session(app, tenant_id) as session:
                await session.execute(
                    text("UPDATE launches SET real = :r WHERE id = :id"),
                    {"r": client is not simulated_writer, "id": launch["id"]},
                )
            await _finish(app, tenant_id, launch["id"], "live", None)


async def retry(ctx: TenantContext, launch_id: UUID, user: str) -> bool:
    """The owner looked at a stopped launch and says go again. Restarts the write queue."""
    account = await ctx.session.scalar(
        text(
            "UPDATE launches SET status = 'requested', error = NULL, not_before = now(), "
            "approved_by = :u "
            "WHERE id = :id AND status IN ('blocked', 'mismatch', 'failed') "
            "AND approved_by <> 'live test' AND NOT EXISTS "  # a test is never switched on
            "(SELECT FROM launches o WHERE o.plan_id = launches.plan_id AND o.id <> :id "
            "AND o.status IN ('requested', 'live')) RETURNING account_id"
        ),
        {"id": launch_id, "u": user},
    )
    if account is None:
        return False
    await ctx.session.execute(
        text("UPDATE desired_objects SET spec = spec - 'waiting_since' WHERE launch_id = :id"),
        {"id": launch_id},
    )
    await ctx.session.execute(
        text("UPDATE ad_accounts SET consecutive_errors = 0 WHERE external_id = :a"),
        {"a": account},
    )
    await audit.record(ctx.session, ctx.tenant_id, user, "launch.retry", str(launch_id))
    return True
