from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import text

from core.contract import (
    Action,
    CheckResult,
    Event,
    EventHandler,
    Health,
    JobSpec,
    TenantContext,
)
from core.events import emit
from core.registry import load_manifest


class Settings(BaseModel):
    greeting: str = "hi"


async def on_lead(ctx: TenantContext, event: Event) -> None:
    await ctx.session.execute(
        text("INSERT INTO dummy_notes (tenant_id, note) VALUES (:t, :n)"),
        {"t": ctx.tenant_id, "n": event.payload["lead"]},
    )
    await emit(ctx, "dummy.done", {}, f"dummy.done:{event.id}")
    if event.payload.get("explode"):
        raise RuntimeError("boom")


class Dummy:
    manifest = load_manifest(Path(__file__).parent)
    settings_model = Settings

    def actions(self) -> Sequence[Action]:
        return []

    def jobs(self) -> Sequence[JobSpec]:
        return []

    def consumers(self) -> Mapping[str, EventHandler]:
        return {"lead.created": on_lead}

    async def preflight(self, ctx: TenantContext) -> Sequence[CheckResult]:
        return []

    async def health(self, ctx: TenantContext) -> Health:
        return Health.GREEN


product = Dummy()
