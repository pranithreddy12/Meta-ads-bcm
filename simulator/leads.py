"""Fake Meta lead reads. Tests and local runs add leads with add()."""

from datetime import UTC, datetime

from core.vault import Secret
from products.meta_ads.meta.leads import RawLead


class SimulatedLeads:
    def __init__(self) -> None:
        self.leads: dict[str, tuple[RawLead, datetime]] = {}
        self.failures = 0  # this many reads fail first

    def add(self, lead: RawLead, at: datetime | None = None) -> None:
        self.leads[lead.id] = (lead, at or datetime.now(UTC))

    async def get_lead(self, token: Secret, lead_id: str) -> RawLead:
        if self.failures:
            self.failures -= 1
            raise TimeoutError(lead_id)
        return self.leads[lead_id][0]

    async def list_forms(self, token: Secret, page_id: str) -> list[str]:
        return sorted({lead.form_id for lead, _ in self.leads.values()})

    async def list_lead_ids(self, token: Secret, form_id: str, since: datetime) -> list[str]:
        return [i for i, (lead, at) in self.leads.items() if lead.form_id == form_id and at > since]
