"""The only door to Meta. Names here are ours, not Meta's: the live client maps them
after its author has read the current API docs."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Kind(StrEnum):
    CAMPAIGN = "campaign"
    AD_SET = "ad_set"
    AD = "ad"


class Status(StrEnum):
    PAUSED = "paused"
    ACTIVE = "active"


@dataclass(frozen=True)
class MetaObject:
    id: str
    account_id: str
    kind: Kind
    name: str
    status: Status
    daily_budget_minor: int | None = None
    parent_id: str | None = None


class MetaError(Exception): ...


class MetaTimeout(MetaError):
    """Outcome unknown: look the object up by name before doing anything else."""


class RateLimited(MetaError): ...


class AccountRestricted(MetaError): ...


class MetaClient(Protocol):
    async def create(
        self,
        account_id: str,
        kind: Kind,
        name: str,
        daily_budget_minor: int | None = None,
        parent_id: str | None = None,
    ) -> MetaObject:
        """Always creates PAUSED."""
        ...

    async def get(self, object_id: str) -> MetaObject: ...

    async def find_by_name(self, account_id: str, name: str) -> list[MetaObject]: ...

    async def set_status(self, object_id: str, status: Status) -> None: ...
