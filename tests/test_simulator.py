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
    with pytest.raises(MetaTimeout):
        await client.create("act_1", Kind.CAMPAIGN, "t_p_1_abc", 5000)
    [found] = await client.find_by_name("act_1", "t_p_1_abc")
    assert found.status is Status.PAUSED


async def test_rate_limit_and_restriction_write_nothing() -> None:
    meta = SimulatedMeta()
    meta.faults = [Fault.RATE_LIMIT]
    with pytest.raises(RateLimited):
        await meta.create("act_1", Kind.AD, "a")
    meta.restricted.add("act_1")
    with pytest.raises(AccountRestricted):
        await meta.create("act_1", Kind.AD, "a")
    assert meta.objects == {}
