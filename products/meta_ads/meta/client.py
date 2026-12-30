"""The only door to Meta for writes. Names here are ours; meta/write.py maps them to Meta's."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class Kind(StrEnum):
    LEAD_FORM = "lead_form"
    CAMPAIGN = "campaign"
    AD_SET = "ad_set"
    CREATIVE = "creative"
    AD = "ad"


class Status(StrEnum):
    PAUSED = "paused"
    ACTIVE = "active"


DELIVERS = (Kind.CAMPAIGN, Kind.AD_SET, Kind.AD)  # the kinds that have a status

# What the optimiser, reconciler and simulator need to know about an object.
VERIFY: dict[Kind, tuple[str, ...]] = {
    Kind.CAMPAIGN: ("objective", "daily_budget_minor", "spend_cap_minor", "special_ad_category"),
    Kind.AD_SET: ("campaign_id", "countries"),
    Kind.AD: ("ad_set_id",),
}


@dataclass(frozen=True)
class MetaObject:
    id: str
    kind: Kind
    name: str
    status: Status
    details: Mapping[str, Any] = field(default_factory=dict)
    raw: Mapping[str, Any] = field(default_factory=dict)  # as read, in Meta's names


class MetaError(Exception): ...


class MetaTimeout(MetaError):
    """Outcome unknown: look the object up by name before doing anything else."""


class RateLimited(MetaError): ...


class AccountRestricted(MetaError): ...


class MetaClient(Protocol):
    async def permissions(self) -> set[str]: ...

    async def account_facts(self, account_id: str) -> Mapping[str, Any]: ...

    async def page_facts(self, page_id: str) -> Mapping[str, Any]: ...

    async def url_works(self, url: str) -> bool: ...

    async def upload_image(self, account_id: str, image: bytes) -> str: ...

    async def upload_video(self, account_id: str, video: bytes) -> str: ...

    async def video_picture(self, video_id: str) -> bytes | None:
        """Meta's still of a processed video. None while it is still being processed."""
        ...

    async def create(self, account_id: str, kind: Kind, name: str, spec: Mapping[str, Any]) -> str:
        """Always creates PAUSED. Returns the new id."""
        ...

    async def get(self, kind: Kind, object_id: str) -> MetaObject: ...

    async def find(self, account_id: str, kind: Kind, name: str) -> list[str]: ...

    def differences(
        self, kind: Kind, name: str, spec: Mapping[str, Any], read: MetaObject
    ) -> list[str]:
        """Every field we sent that does not read back as sent."""
        ...

    async def set_status(self, object_id: str, status: Status) -> None: ...

    async def set_budget(self, object_id: str, daily_budget_minor: int) -> None: ...

    async def send_events(
        self, dataset_id: str, events: list[dict[str, Any]], test_code: str | None = None
    ) -> None:
        """Conversions API. Raises MetaError if any event is refused: none are kept then."""
        ...

    async def delete(self, object_id: str) -> None:
        """A campaign takes its ad sets and ads with it."""
        ...

    async def set_spend_cap(self, object_id: str, spend_cap_minor: int) -> None: ...

    async def lifetime_spend(self, object_id: str, currency: str) -> int:
        """Everything a campaign has ever spent, in minor units."""
        ...
