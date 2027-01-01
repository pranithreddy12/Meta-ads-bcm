"""The product contract. A product is a folder with manifest.yaml and product.py."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from core.db import Sessions


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    version: int = Field(ge=1)
    needs_connections: list[str] = []
    needs_brain_fields: list[str] = []
    publishes: list[str] = []
    consumes: list[str] = []
    meters: list[str] = []


@dataclass(frozen=True)
class TenantContext:
    tenant_id: UUID
    session: AsyncSession


@dataclass(frozen=True)
class Event:
    id: UUID
    tenant_id: UUID
    type: str
    payload: Mapping[str, Any]


EventHandler = Callable[[TenantContext, Event], Awaitable[None]]


class Area(BaseModel):
    """A map point and how far around it ads may show. Meta takes 1 to 80 km."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    radius_km: int = Field(ge=1, le=80)


class ActionKind(StrEnum):
    REDUCE_RISK = "reduce_risk"  # pause: skips the gates that only limit spending
    SPEND = "spend"  # create, activate, raise budget
    NEUTRAL = "neutral"


@dataclass(frozen=True)
class ProposedAction:
    name: str
    kind: ActionKind
    target: str  # for spend actions, the campaign that holds the budget
    account_id: str
    params: Mapping[str, Any] = field(default_factory=dict)
    mandate_version: int | None = None  # the version the plan was made under
    daily_budget_minor: int | None = None  # the target's daily budget after the action
    offer: str | None = None
    locations: tuple[str, ...] = ()
    area: Mapping[str, Any] | None = None  # an Area, when it targets less than the country


@dataclass(frozen=True)
class Allowed:
    """Permission to execute one exact action. Only core/policy.py makes these."""

    action_hash: str
    mandate_version: int
    expires_at: datetime


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    detail: str


@dataclass(frozen=True)
class JobSpec:
    name: str
    every: timedelta
    run: Callable[[Sessions, UUID], Awaitable[None]]  # opens its own transactions


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    fix: str = ""


class Health(StrEnum):
    GREEN = "green"
    AMBER = "amber"
    RED = "red"


class Action(Protocol):
    name: str
    kind: ActionKind

    async def propose(self, ctx: TenantContext) -> Sequence[ProposedAction]: ...

    async def execute(
        self, ctx: TenantContext, action: ProposedAction, approved: Allowed
    ) -> ActionResult: ...


class Product(Protocol):
    manifest: Manifest
    settings_model: type[BaseModel]

    def actions(self) -> Sequence[Action]: ...

    def jobs(self) -> Sequence[JobSpec]: ...

    def consumers(self) -> Mapping[str, EventHandler]: ...

    async def preflight(self, ctx: TenantContext) -> Sequence[CheckResult]: ...

    async def health(self, ctx: TenantContext) -> Health: ...
