"""Versioned, signed, never edited. A new signature makes a new version."""

import hashlib
import json
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from core import audit
from core.contract import Area, TenantContext
from core.events import emit

Mode = Literal["shadow", "supervised", "autopilot"]


class MandateTerms(BaseModel):
    """Money is in the tenant currency's minor units."""

    model_config = ConfigDict(extra="forbid")

    daily_cap: int = Field(gt=0)
    weekly_cap: int = Field(gt=0)
    monthly_cap: int = Field(gt=0)
    max_step_pct: int = Field(ge=0, le=100)
    cooldown_hours: int = Field(ge=0)
    offers: list[str] = Field(min_length=1)
    locations: list[str] = Field(min_length=1)
    area: Area | None = None  # ads show only here, inside the one country in `locations`
    mode: Mode
    watchdog_may_pause: bool
    starts_at: AwareDatetime
    ends_at: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> "MandateTerms":
        if not self.daily_cap <= self.weekly_cap <= self.monthly_cap:
            raise ValueError("caps must satisfy daily <= weekly <= monthly")
        if self.starts_at >= self.ends_at:
            raise ValueError("starts_at must be before ends_at")
        if self.area and len(self.locations) != 1:
            raise ValueError("an area is inside exactly one country")
        return self


class Mandate(MandateTerms):
    version: int
    signed_at: datetime


def content_hash(terms: MandateTerms) -> str:
    canonical = json.dumps(terms.model_dump(mode="json", exclude_none=True), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def sign(ctx: TenantContext, terms: MandateTerms, signer: str, signer_name: str) -> int:
    # Serialises concurrent signing for this tenant until commit.
    await ctx.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"mandate:{ctx.tenant_id}"}
    )
    version: int = (
        await ctx.session.scalar(text("SELECT coalesce(max(version), 0) + 1 FROM mandates"))
    )
    data = terms.model_dump()
    data["offers"], data["locations"] = json.dumps(terms.offers), json.dumps(terms.locations)
    data["area"] = terms.area.model_dump_json() if terms.area else None
    await ctx.session.execute(
        text(
            "INSERT INTO mandates (tenant_id, version, daily_cap, weekly_cap, monthly_cap, "
            "max_step_pct, cooldown_hours, offers, locations, area, mode, "
            "watchdog_may_pause, starts_at, ends_at, signer, signer_name, content_hash) "
            "VALUES (:t, :version, "
            ":daily_cap, :weekly_cap, :monthly_cap, :max_step_pct, :cooldown_hours, "
            "CAST(:offers AS jsonb), CAST(:locations AS jsonb), CAST(:area AS jsonb), "
            ":mode, :watchdog_may_pause, :starts_at, :ends_at, :signer, :signer_name, :hash)"
        ),
        {
            **data,
            "t": ctx.tenant_id,
            "version": version,
            "signer": signer,
            "signer_name": signer_name,
            "hash": content_hash(terms),
        },
    )
    await audit.record(
        ctx.session,
        ctx.tenant_id,
        signer,
        "mandate.signed",
        str(version),
        after=terms.model_dump(mode="json"),
        mandate_version=version,
    )
    await emit(ctx, "mandate.updated", {"version": version}, f"mandate:{version}")
    return version


async def latest(ctx: TenantContext) -> Mandate | None:
    """The newest version. Whether it is in date is the policy engine's check."""
    columns = ", ".join(Mandate.model_fields)
    row = (
        await ctx.session.execute(
            text(f"SELECT {columns} FROM mandates ORDER BY version DESC LIMIT 1")
        )
    ).first()
    return None if row is None else Mandate.model_validate(row._asdict())


