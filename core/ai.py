"""The only door to a language model: budget reserved first, reply validated against a schema.

Models get text and return data. They hold no tokens and have no tools.
"""

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

import anthropic
import yaml
from pydantic import BaseModel
from sqlalchemy import text

from core.db import Sessions, tenant_session

log = logging.getLogger(__name__)


class AIError(RuntimeError):
    pass


class OverBudget(AIError):
    pass


class Config(BaseModel):
    monthly_budget_usd: float
    model: str
    effort: str
    max_tokens: int
    prices: dict[str, tuple[float, float]]


@lru_cache
def load_config(path: Path = Path("config/ai.yaml")) -> Config:
    return Config.model_validate(yaml.safe_load(path.read_text("utf-8")))


@dataclass(frozen=True)
class Reply:
    data: BaseModel
    model: str
    input_tokens: int
    output_tokens: int


Backend = Callable[[Config, str, str, type[BaseModel]], Awaitable[Reply]]

# Set by the process entry point. None means AI is off; tests put a fake here.
backend: Backend | None = None


async def claude(config: Config, system: str, user: str, schema: type[BaseModel]) -> Reply:
    async with anthropic.AsyncAnthropic() as client:
        response = await client.beta.messages.parse(
            model=config.model,
            max_tokens=config.max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
            output_config={"effort": config.effort},  # type: ignore[arg-type]
            # A request a safety classifier declines is re-run on another model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise AIError(f"no usable reply: {response.stop_reason}")
    return Reply(
        response.parsed_output,
        response.model,
        response.usage.input_tokens,
        response.usage.output_tokens,
    )


def cost_micro_usd(config: Config, model: str, input_tokens: int, output_tokens: int) -> int:
    into, out = config.prices.get(model) or max(config.prices.values())
    return round(input_tokens * into + output_tokens * out)


async def ask[T: BaseModel](
    app: Sessions,
    tenant_id: UUID,
    purpose: str,
    system: str,
    data: Mapping[str, Any],
    schema: type[T],
) -> T:
    """`data` goes to the model as one JSON document, so untrusted text stays inside a value."""
    if backend is None:
        raise AIError("AI is off: set AI_MODE=live")
    config = load_config()
    user = json.dumps(data, ensure_ascii=False)
    # Two characters a token overestimates, so the reservation errs on the high side.
    worst = cost_micro_usd(
        config, config.model, (len(system) + len(user)) // 2, config.max_tokens
    )

    async with tenant_session(app, tenant_id) as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:t, 1))"), {"t": str(tenant_id)}
        )
        used = await session.scalar(
            text(
                "SELECT coalesce(sum(coalesce(actual, reserved)), 0) FROM llm_usage "
                "WHERE created_at >= date_trunc('month', now(), 'UTC')"
            )
        )
        if used + worst > config.monthly_budget_usd * 1_000_000:
            raise OverBudget("this month's AI budget is used up")
        row = await session.scalar(
            text(
                "INSERT INTO llm_usage (tenant_id, purpose, model, reserved) "
                "VALUES (:t, :p, :m, :r) RETURNING id"
            ),
            {"t": tenant_id, "p": purpose, "m": config.model, "r": worst},
        )

    async def settle(model: str, into: int, out: int, actual: int) -> None:
        async with tenant_session(app, tenant_id) as session:
            await session.execute(
                text(
                    "UPDATE llm_usage SET model = :m, input_tokens = :i, output_tokens = :o, "
                    "actual = :a WHERE id = :id"
                ),
                {"m": model, "i": into, "o": out, "a": actual, "id": row},
            )

    try:
        reply = await backend(config, system, user, schema)
    except anthropic.APIStatusError:
        await settle(config.model, 0, 0, 0)  # rejected by the API: nothing was billed
        raise
    # Any other failure keeps the reservation: it may have been billed.
    await settle(
        reply.model,
        reply.input_tokens,
        reply.output_tokens,
        cost_micro_usd(config, reply.model, reply.input_tokens, reply.output_tokens),
    )
    return schema.model_validate(reply.data.model_dump())
