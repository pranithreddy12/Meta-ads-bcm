import pytest

from products.meta_ads.meta.client import (
    AccountRestricted,
    Kind,
    MetaClient,
    MetaTimeout,
    RateLimited,
    Status,
)
from simulator.meta import Fault, SimulatedMeta


async def test_timeout_after_success_leaves_one_findable_paused_object() -> None:
    meta = SimulatedMeta()
    client: MetaClient = meta
    meta.faults = [Fault.TIMEOUT_AFTER_SUCCESS]
    spec = {"objective": "leads", "daily_budget_minor": 5000, "special_ad_category": "NONE",
            "spend_cap_minor": 700_000}
    with pytest.raises(MetaTimeout):
        await client.create("act_1", Kind.CAMPAIGN, "t_p_1_abc", spec)
    [found] = await client.find("act_1", Kind.CAMPAIGN, "t_p_1_abc")
    assert (await client.get(Kind.CAMPAIGN, found)).status is Status.PAUSED


async def test_rate_limit_and_restriction_write_nothing() -> None:
    meta = SimulatedMeta()
    meta.faults = [Fault.RATE_LIMIT]
    with pytest.raises(RateLimited):
        await meta.create("act_1", Kind.CREATIVE, "a", {})
    meta.restricted.add("act_1")
    with pytest.raises(AccountRestricted):
        await meta.create("act_1", Kind.CREATIVE, "a", {})
    assert meta.objects == {}
