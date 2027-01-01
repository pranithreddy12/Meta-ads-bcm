from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path

from core.contract import Action, CheckResult, EventHandler, Health, JobSpec, TenantContext
from core.registry import load_manifest
from products.meta_ads import (
    act,
    advise,
    changes,
    crm_feedback,
    generate,
    ingest,
    launch,
    notify,
    optimiser,
    posts,
    preflight,
    reconcile,
    reels,
    rejected,
    research,
    spend_caps,
    strategy,
    sync,
    turns,
)
from products.meta_ads.settings import Settings


class MetaAds:
    manifest = load_manifest(Path(__file__).parent)
    settings_model = Settings

    def actions(self) -> Sequence[Action]:
        return []  # writes go through launch.py and changes.py, both behind the policy engine

    def jobs(self) -> Sequence[JobSpec]:
        return [
            JobSpec("backfill", timedelta(minutes=15), ingest.backfill),
            JobSpec("insights", timedelta(hours=3), sync.sync),
            JobSpec("optimise", timedelta(days=1), optimiser.optimise),
            JobSpec("changes", timedelta(minutes=1), changes.run),
            JobSpec("generate", timedelta(seconds=15), generate.run),
            JobSpec("research", timedelta(seconds=15), research.run),
            JobSpec("strategy", timedelta(seconds=15), strategy.run),
            JobSpec("monthly_plan", timedelta(days=1), turns.unless_driven(strategy.monthly)),
            JobSpec("advise", timedelta(seconds=15), advise.run),
            JobSpec("wake_brain", timedelta(minutes=15), turns.wake),
            JobSpec("think", timedelta(seconds=15), turns.run),
            JobSpec("brain_failing", timedelta(minutes=15), turns.warn),
            JobSpec("weekly_advice", timedelta(days=1), turns.unless_driven(advise.weekly)),
            JobSpec("write_posts", timedelta(seconds=15), posts.write),
            JobSpec("publish_posts", timedelta(minutes=1), posts.publish),
            JobSpec("count_posts", timedelta(hours=6), posts.count),
            JobSpec("reels", timedelta(seconds=30), reels.run),
            JobSpec("act", timedelta(minutes=1), act.run),
            JobSpec("rounds", timedelta(days=1), turns.unless_driven(act.propose)),
            JobSpec("results", timedelta(hours=6), act.results),
            JobSpec("launch", timedelta(seconds=15), launch.run),
            JobSpec("reconcile", timedelta(minutes=15), reconcile.reconcile),
            JobSpec("health", timedelta(days=1), preflight.health),
            JobSpec("rejections", timedelta(minutes=15), rejected.run),
            JobSpec("crm_events", timedelta(hours=1), crm_feedback.run),
            JobSpec("pending_logins", timedelta(hours=1), ingest.forget_pending_logins),
            JobSpec("tell_client", timedelta(minutes=5), notify.tell),
            JobSpec("tell_new_leads", timedelta(minutes=1), notify.new_leads),
            JobSpec("stop_rule", timedelta(hours=1), notify.stop_rule),
            JobSpec("weekly_report", timedelta(days=1), notify.report),
            JobSpec("spend_caps", timedelta(hours=1), spend_caps.run),
        ]

    def consumers(self) -> Mapping[str, EventHandler]:
        return {"lead.created": crm_feedback.queue, "lead.stage_changed": crm_feedback.queue}

    async def preflight(self, ctx: TenantContext) -> Sequence[CheckResult]:
        return await preflight.run(ctx)

    async def health(self, ctx: TenantContext) -> Health:
        return Health.GREEN if await ingest.connection(ctx) else Health.RED


product = MetaAds()
