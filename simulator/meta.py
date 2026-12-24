"""Fake Meta. Phase 0: objects and injected faults. Leads and spend arrive with phases 2 and 3."""

from dataclasses import replace
from enum import StrEnum

from products.meta_ads.meta.client import (
    AccountRestricted,
    Kind,
    MetaObject,
    MetaTimeout,
    RateLimited,
    Status,
)


class Fault(StrEnum):
    TIMEOUT_AFTER_SUCCESS = "timeout_after_success"
    RATE_LIMIT = "rate_limit"


class SimulatedMeta:
    def __init__(self) -> None:
        self.objects: dict[str, MetaObject] = {}
        self.restricted: set[str] = set()
        self.faults: list[Fault] = []  # each is consumed by the next write

    def _write(self, account_id: str) -> Fault | None:
        if account_id in self.restricted:
            raise AccountRestricted(account_id)
        fault = self.faults.pop(0) if self.faults else None
        if fault is Fault.RATE_LIMIT:
            raise RateLimited(account_id)
        return fault

    async def create(
        self,
        account_id: str,
        kind: Kind,
        name: str,
        daily_budget_minor: int | None = None,
        parent_id: str | None = None,
    ) -> MetaObject:
        fault = self._write(account_id)
        obj = MetaObject(
            f"sim_{len(self.objects) + 1}",
            account_id,
            kind,
            name,
            Status.PAUSED,
            daily_budget_minor,
            parent_id,
        )
        self.objects[obj.id] = obj
        if fault is Fault.TIMEOUT_AFTER_SUCCESS:
            raise MetaTimeout(name)
        return obj

    async def get(self, object_id: str) -> MetaObject:
        return self.objects[object_id]

    async def find_by_name(self, account_id: str, name: str) -> list[MetaObject]:
        return [o for o in self.objects.values() if (o.account_id, o.name) == (account_id, name)]

    async def set_status(self, object_id: str, status: Status) -> None:
        obj = self.objects[object_id]
        fault = self._write(obj.account_id)
        self.objects[object_id] = replace(obj, status=status)
        if fault is Fault.TIMEOUT_AFTER_SUCCESS:
            raise MetaTimeout(object_id)
