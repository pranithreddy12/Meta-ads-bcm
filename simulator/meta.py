"""Fake Meta. Phase 0: objects and injected faults. Leads and spend arrive with phases 2 and 3."""

import hashlib
from collections.abc import Mapping
from dataclasses import replace
from enum import StrEnum
from typing import Any

from products.meta_ads.meta.account import AdObject
from products.meta_ads.meta.client import (
    DELIVERS,
    VERIFY,
    AccountRestricted,
    Kind,
    MetaObject,
    MetaTimeout,
    RateLimited,
    Status,
)
from simulator.account import SimulatedAccount


class Fault(StrEnum):
    TIMEOUT_AFTER_SUCCESS = "timeout_after_success"
    RATE_LIMIT = "rate_limit"


class SimulatedMeta:
    """Writes. Given a SimulatedAccount, what is written there is also what gets read."""

    def __init__(self, account: SimulatedAccount | None = None) -> None:
        self.account = account
        self.objects: dict[str, MetaObject] = {}
        self.owner: dict[str, str] = {}  # object id -> ad account
        self.restricted: set[str] = set()
        self.faults: list[Fault] = []  # each is consumed by the next write
        self.writes = 0

    def _write(self, account_id: str) -> Fault | None:
        if account_id in self.restricted:
            raise AccountRestricted(account_id)
        fault = self.faults.pop(0) if self.faults else None
        if fault is Fault.RATE_LIMIT:
            raise RateLimited(account_id)
        self.writes += 1
        return fault

    def _show(self, obj: MetaObject) -> None:
        if self.account is None or obj.kind not in DELIVERS:
            return
        campaign = obj.id if obj.kind is Kind.CAMPAIGN else obj.details.get("campaign_id")
        if obj.kind is Kind.AD:
            campaign = self.objects[obj.details["ad_set_id"]].details["campaign_id"]
        status = obj.status.value.upper()
        self.account.put(
            AdObject(
                obj.id,
                obj.kind.value,
                obj.name,
                status,
                status,
                None if obj.kind is Kind.CAMPAIGN else campaign,
                obj.details.get("daily_budget_minor"),
            )
        )

    async def upload_image(self, account_id: str, image: bytes) -> str:
        self._write(account_id)
        return hashlib.sha256(image).hexdigest()

    async def create(
        self, account_id: str, kind: Kind, name: str, spec: Mapping[str, Any]
    ) -> str:
        fault = self._write(account_id)
        keep = {k: spec[k] for k in VERIFY.get(kind, ())}
        obj = MetaObject(str(len(self.objects) + 1), kind, name, Status.PAUSED, keep)
        self.objects[obj.id], self.owner[obj.id] = obj, account_id
        self._show(obj)
        if fault is Fault.TIMEOUT_AFTER_SUCCESS:
            raise MetaTimeout(name)
        return obj.id

    async def get(self, kind: Kind, object_id: str) -> MetaObject:
        return self.objects[object_id]

    async def find(self, account_id: str, kind: Kind, name: str) -> list[str]:
        return [
            o.id
            for o in self.objects.values()
            if (self.owner[o.id], o.kind, o.name) == (account_id, kind, name)
        ]

    async def set_status(self, object_id: str, status: Status) -> None:
        obj = self.objects[object_id]
        fault = self._write(self.owner[object_id])
        self.objects[object_id] = replace(obj, status=status)
        self._show(self.objects[object_id])
        if fault is Fault.TIMEOUT_AFTER_SUCCESS:
            raise MetaTimeout(object_id)
