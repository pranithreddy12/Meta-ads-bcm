from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path

from core.contract import Action, CheckResult, EventHandler, Health, JobSpec, TenantContext
from core.registry import load_manifest
from products.meta_ads import generate, ingest, launch, optimiser, reconcile, sync
from products.meta_ads.settings import Settings


class MetaAds:
    manifest = load_manifest(Path(__file__).parent)
    settings_model = Settings

    def actions(self) -> Sequence[Action]:
        return []  # nothing is written to Meta before phase 5

    def jobs(self) -> Sequence[JobSpec]:
        return [
            JobSpec("backfill", timedelta(minutes=15), ingest.backfill),
            JobSpec("insights", timedelta(hours=3), sync.sync),
            JobSpec("optimise", timedelta(days=1), optimiser.optimise),
            JobSpec("generate", timedelta(seconds=15), generate.run),
            JobSpec("launch", timedelta(seconds=15), launch.run),
            JobSpec("reconcile", timedelta(minutes=15), reconcile.reconcile),
        ]

    def consumers(self) -> Mapping[str, EventHandler]:
        return {}

    async def preflight(self, ctx: TenantContext) -> Sequence[CheckResult]:
        connected = await ingest.connection(ctx) is not None
        return [CheckResult("meta_connected", connected, "Connect your Meta business account")]

    async def health(self, ctx: TenantContext) -> Health:
        return Health.GREEN if await ingest.connection(ctx) else Health.RED


product = MetaAds()
