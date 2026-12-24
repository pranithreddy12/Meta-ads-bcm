"""Fixes asked for before the live test, 2026-12-24. Each test failed before its fix."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from core.vault import Secret
from tests.test_ads import World as AdsWorld
from tests.test_ads import world as ads_world
from tests.test_audit import alerts  # noqa: F401 - fixture

# The phase 3 world: one live campaign "100" and a simulated account.
ads = pytest.fixture(ads_world._get_wrapped_function())

# --- 1: operator kill switches -------------------------------------------------------------

SWITCHES = [("global", ""), ("product", "meta_ads"), ("account", "act_1")]
OTHERS = [("product", "followup"), ("account", "act_999")]


@pytest.fixture
async def operator(ads: AdsWorld) -> AsyncIterator[Any]:
    """Press a switch only the operator has. Released afterwards: it reaches every tenant."""

    async def press(scope: str, target: str) -> None:
        async with ads.sessions["admin"]() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO kill_switches (scope, target, reason, set_by, by_operator) "
                    "VALUES (:s, :t, 'test', 'operator', true)"
                ),
                {"s": scope, "t": target},
            )

    yield press
    async with ads.sessions["admin"]() as session, session.begin():
        await session.execute(text("UPDATE kill_switches SET active = false WHERE by_operator"))


@pytest.mark.parametrize(("scope", "target"), SWITCHES, ids=[s for s, _ in SWITCHES])
async def test_the_watchdog_obeys_an_operator_switch(
    ads: AdsWorld, operator: Any, alerts: list[Any], scope: str, target: str  # noqa: F811
) -> None:
    await ads.sign(watchdog_may_pause=False)  # a stop asks no mandate
    await operator(scope, target)
    assert await ads.guard() == ["operator_stop"]
    assert ads.status() == "PAUSED" and not alerts
    assert await ads.guard() == ["operator_stop"]
    assert await ads.rows("SELECT action FROM audit_log WHERE actor = 'pause'") == [
        ("pause.confirmed",)
    ]


@pytest.mark.parametrize(("scope", "target"), OTHERS, ids=["other-product", "other-account"])
async def test_a_switch_for_something_else_leaves_the_ads_on(
    ads: AdsWorld, operator: Any, scope: str, target: str
) -> None:
    await ads.sign()
    await operator(scope, target)
    assert await ads.guard() == [] and ads.status() == "ACTIVE"


@pytest.mark.parametrize(("scope", "target"), SWITCHES, ids=[s for s, _ in SWITCHES])
async def test_an_operator_pause_that_is_not_confirmed_alerts_once(
    ads: AdsWorld,
    operator: Any,
    alerts: list[Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    target: str,
) -> None:
    async def refused(token: Secret, campaign: str) -> None:
        raise httpx.HTTPError("Meta said no")

    monkeypatch.setattr(ads.meta, "pause", refused)
    await ads.sign()
    await operator(scope, target)
    await ads.guard()
    await ads.guard()
    assert ads.status() == "ACTIVE"
    assert [a.subject for a in alerts] == ["Pause NOT confirmed"]


async def test_the_operator_can_set_every_scope_from_the_command_line(
    ads: AdsWorld, operator: Any
) -> None:
    from core import killswitch

    for scope, target in SWITCHES:
        await killswitch.operator(ads.sessions["admin"], "on", "drill", scope, target)
    live = "SELECT scope, target FROM kill_switches WHERE active AND by_operator ORDER BY 1"
    assert await ads.rows(live) == [("account", "act_1"), ("global", ""), ("product", "meta_ads")]
    await killswitch.operator(ads.sessions["admin"], "off", "over", "account", "act_1")
    assert await ads.rows(live) == [("global", ""), ("product", "meta_ads")]
