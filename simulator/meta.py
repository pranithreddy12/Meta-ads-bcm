"""Fake Meta. Phase 0: objects and injected faults. Leads and spend arrive with phases 2 and 3."""

import hashlib
from collections.abc import Mapping
from dataclasses import replace
from enum import StrEnum
from typing import Any

from products.meta_ads.meta import readback
from products.meta_ads.meta.account import AdObject
from products.meta_ads.meta.client import (
    DELIVERS,
    VERIFY,
    AccountRestricted,
    Kind,
    MetaError,
    MetaObject,
    MetaTimeout,
    RateLimited,
    Status,
)
from products.meta_ads.meta.write import payload
from simulator.account import SimulatedAccount
from simulator.checks import SimulatedChecks

PAGE = "0"  # the simulator has one Page and does not check which


class Fault(StrEnum):
    TIMEOUT_AFTER_SUCCESS = "timeout_after_success"
    RATE_LIMIT = "rate_limit"
    REFUSED = "refused"  # an error answer: nothing was written


class SimulatedMeta(SimulatedChecks):
    """Writes. Given a SimulatedAccount, what is written there is also what gets read."""

    def __init__(self, account: SimulatedAccount | None = None) -> None:
        self.account = account
        self.broken: dict[str, Any] = {}
        self.objects: dict[str, MetaObject] = {}
        self.owner: dict[str, str] = {}  # object id -> ad account
        self.restricted: set[str] = set()
        self.faults: list[Fault] = []  # each is consumed by the next write
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.unknown_leads: set[int] = set()
        self.writes = 0

    def _write(self, account_id: str) -> Fault | None:
        if account_id in self.restricted:
            raise AccountRestricted(account_id)
        fault = self.faults.pop(0) if self.faults else None
        if fault is Fault.RATE_LIMIT:
            raise RateLimited(account_id)
        if fault is Fault.REFUSED:
            raise MetaError(account_id)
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

    async def upload_video(self, account_id: str, video: bytes) -> str:
        self._write(account_id)
        return str(int(hashlib.sha256(video).hexdigest()[:12], 16))

    async def video_picture(self, video_id: str) -> bytes | None:
        return b"\x89PNG\r\n\x1a\n" + video_id.encode()

    async def create(self, account_id: str, kind: Kind, name: str, spec: Mapping[str, Any]) -> str:
        fault = self._write(account_id)
        keep = {k: spec[k] for k in VERIFY.get(kind, ())}
        raw = readback.expected(kind, payload(kind, name, spec, PAGE))
        obj = MetaObject(str(len(self.objects) + 1), kind, name, Status.PAUSED, keep, raw)
        self.objects[obj.id], self.owner[obj.id] = obj, account_id
        self._show(obj)
        if fault is Fault.TIMEOUT_AFTER_SUCCESS:
            raise MetaTimeout(name)
        return obj.id

    async def get(self, kind: Kind, object_id: str) -> MetaObject:
        return self._current(object_id)

    def _current(self, object_id: str) -> MetaObject:
        """What the account shows wins: a hand edit, or an object not made through here."""
        obj = self.objects.get(object_id)
        seen = self.account.things.get(object_id) if self.account else None
        if seen is None:
            if obj is None:
                raise MetaError(f"no such object: {object_id}")
            return obj
        details = dict(obj.details) if obj else {}
        if seen.daily_budget is not None:
            details["daily_budget_minor"] = seen.daily_budget
        status = Status.ACTIVE if seen.status == "ACTIVE" else Status.PAUSED
        raw = dict(obj.raw) if obj else {}
        raw["name"] = seen.name
        if seen.daily_budget is not None:
            raw["daily_budget"] = str(seen.daily_budget)
        return MetaObject(object_id, Kind(seen.kind), seen.name, status, details, raw)

    def _change(self, object_id: str, **changes: Any) -> None:
        obj = self._current(object_id)
        fault = self._write(self.owner.get(object_id, ""))
        if object_id in self.objects:
            self.objects[object_id] = replace(obj, **changes)
        if self.account and object_id in self.account.things:
            status = changes.get("status", obj.status).value.upper()
            details = changes.get("details", obj.details)
            self.account.put(
                replace(
                    self.account.things[object_id],
                    status=status,
                    effective_status=status,
                    daily_budget=details.get("daily_budget_minor"),
                )
            )
        if fault is Fault.TIMEOUT_AFTER_SUCCESS:
            raise MetaTimeout(object_id)

    async def set_budget(self, object_id: str, daily_budget_minor: int) -> None:
        details = {**self._current(object_id).details, "daily_budget_minor": daily_budget_minor}
        self._change(object_id, details=details)

    async def set_spend_cap(self, object_id: str, spend_cap_minor: int) -> None:
        obj = self._current(object_id)
        self._change(
            object_id,
            details={**obj.details, "spend_cap_minor": spend_cap_minor},
            raw={**obj.raw, "spend_cap": str(spend_cap_minor)},
        )

    async def lifetime_spend(self, object_id: str, currency: str) -> int:
        assert self.account is not None
        rows = sum(r.spend for r in self.account.rows if r.campaign_id == object_id)
        return self.account.lifetime.get(object_id, rows)

    async def send_events(
        self, dataset_id: str, events: list[dict[str, Any]], test_code: str | None = None
    ) -> None:
        if any(e["user_data"]["lead_id"] in self.unknown_leads for e in events):
            raise MetaError("unknown lead_id")  # Meta discards the whole batch
        self.events += [(dataset_id, e) for e in events]

    async def delete(self, object_id: str) -> None:
        self._write(self.owner.get(object_id, ""))
        gone = {object_id}
        for _ in range(2):  # ad sets, then their ads
            gone |= {
                o.id
                for o in self.objects.values()
                if {o.details.get("campaign_id"), o.details.get("ad_set_id")} & gone
            }
        for i in gone:
            if self.objects[i].kind in DELIVERS:
                del self.objects[i]
                if self.account:
                    self.account.things.pop(i, None)

    async def find(self, account_id: str, kind: Kind, name: str) -> list[str]:
        return [
            o.id
            for o in self.objects.values()
            if (self.owner[o.id], o.kind, o.name) == (account_id, kind, name)
        ]

    def differences(
        self, kind: Kind, name: str, spec: Mapping[str, Any], read: MetaObject
    ) -> list[str]:
        return readback.differences(kind, payload(kind, name, spec, PAGE), read.raw)

    async def set_status(self, object_id: str, status: Status) -> None:
        self._change(object_id, status=status)
