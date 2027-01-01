"""The only door to a language model: budget reserved first, reply validated against a schema.

Models get text and return data. They hold no tokens. The only tool any of them has is web
search, in search(), which runs at Anthropic and reaches nothing of ours.
"""

import base64
import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

import anthropic
import yaml
from anthropic.types.beta import BetaWebSearchTool20260318Param
from pydantic import BaseModel, ValidationError
from sqlalchemy import text

from core.db import Sessions, tenant_session

log = logging.getLogger(__name__)


class AIError(RuntimeError):
    pass


SPENT = "this month's AI budget is used up"


class OverBudget(AIError):
    pass


class Malformed(AIError):
    """The reply broke the schema. The same request can succeed the next time."""


class Config(BaseModel):
    monthly_budget_usd: float
    monthly_searches: int
    search_usd: float
    tokens_per_search: int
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
    searches: int = 0
    # Address of every page the search returned, and how old the search says it is.
    sources: dict[str, str | None] = field(default_factory=dict)


# (config, system, user, schema), and a list of PNG images as a fifth argument when there are any.
Backend = Callable[..., Awaitable[Reply]]
IMAGE_TOKENS = 2000  # [A] more than a 1080 px square costs, for reserving budget

# Set by the process entry point. None means AI is off; tests put a fake here.
backend: Backend | None = None

Searcher = Callable[[Config, str, str, type[BaseModel], int, Sequence[str]], Awaitable[Reply]]
searcher: Searcher | None = None


async def claude(
    config: Config,
    system: str,
    user: str,
    schema: type[BaseModel],
    images: Sequence[bytes] = (),
) -> Reply:
    content: Any = user
    if images:
        content = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.b64encode(png).decode(),
                },
            }
            for png in images
        ] + [{"type": "text", "text": user}]
    async with anthropic.AsyncAnthropic() as client:
        response = await client.beta.messages.parse(
            model=config.model,
            max_tokens=config.max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_format=schema,
            output_config={"effort": config.effort},  # type: ignore[arg-type]
            # A request a safety classifier declines is re-run on another model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    if response.stop_reason == "schema_enforcement_failed":
        raise Malformed("the model's reply did not have the expected shape")
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise AIError(f"no usable reply: {response.stop_reason}")
    return Reply(
        response.parsed_output,
        response.model,
        response.usage.input_tokens,
        response.usage.output_tokens,
    )


MAX_PAUSES = 3


async def claude_search(
    config: Config,
    system: str,
    user: str,
    schema: type[BaseModel],
    searches: int,
    blocked: Sequence[str],
) -> Reply:
    tool: BetaWebSearchTool20260318Param = {
        "type": "web_search_20260318",
        "name": "web_search",
        "max_uses": searches,
        "blocked_domains": list(blocked),
        # Straight from the model, so every result comes back to be checked.
        "allowed_callers": ["direct"],
    }
    shape: Any = {
        "effort": config.effort,
        "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
    }
    messages: list[Any] = [{"role": "user", "content": user}]
    into = out = used = 0
    sources: dict[str, str | None] = {}
    async with anthropic.AsyncAnthropic() as client:
        for turn in range(MAX_PAUSES + 1):
            try:
                response = await client.beta.messages.create(
                    model=config.model,
                    max_tokens=config.max_tokens - out,
                    system=system,
                    messages=messages,
                    tools=[tool],
                    output_config=shape,
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                )
            except anthropic.APIStatusError as error:
                if turn:  # what came before the pause was billed, so keep the reservation
                    raise AIError("the search stopped part way") from error
                raise
            usage = response.usage
            # Writing to the cache costs a quarter more than plain input. Reading it costs less,
            # and is counted in full.
            into += usage.input_tokens + (usage.cache_read_input_tokens or 0)
            into += (usage.cache_creation_input_tokens or 0) * 5 // 4
            out += usage.output_tokens
            used += usage.server_tool_use.web_search_requests if usage.server_tool_use else 0
            for block in response.content:
                if block.type == "web_search_tool_result" and isinstance(block.content, list):
                    sources |= {r.url: r.page_age for r in block.content}
            if response.stop_reason != "pause_turn" or out >= config.max_tokens:
                break
            messages.append({"role": "assistant", "content": response.content})
    # The reply is the last text: earlier ones are the model talking between searches.
    words = [b.text for b in response.content if b.type == "text"]
    if response.stop_reason != "end_turn" or not words:
        raise AIError(f"no usable reply: {response.stop_reason}")
    data = schema.model_validate_json(words[-1])
    return Reply(data, response.model, into, out, used, sources)


def cost_micro_usd(
    config: Config, model: str, input_tokens: int, output_tokens: int, searches: int = 0
) -> int:
    into, out = config.prices.get(model) or max(config.prices.values())
    tokens = input_tokens * into + output_tokens * out
    return round(tokens + searches * config.search_usd * 1_000_000)


async def ask[T: BaseModel](
    app: Sessions,
    tenant_id: UUID,
    purpose: str,
    system: str,
    data: Mapping[str, Any],
    schema: type[T],
    images: Sequence[bytes] = (),
) -> T:
    """`data` goes to the model as one JSON document, so untrusted text stays inside a value."""
    use = backend
    if use is None:
        raise AIError("AI is off: set AI_MODE=live")
    more = (list(images),) if images else ()

    async def once() -> T:
        reply = await _paid(
            app,
            tenant_id,
            purpose,
            system,
            data,
            0,
            lambda c, user, _: use(c, system, user, schema, *more),
            len(images) * IMAGE_TOKENS,
        )
        return schema.model_validate(reply.data.model_dump())

    try:
        return await once()
    except (Malformed, ValidationError) as error:
        log.warning("%s for tenant %s: malformed reply, asking again: %s", purpose, tenant_id,
                    type(error).__name__)
        return await once()


async def search[T: BaseModel](
    app: Sessions,
    tenant_id: UUID,
    purpose: str,
    system: str,
    data: Mapping[str, Any],
    schema: type[T],
    searches: int,
    blocked: Sequence[str] = (),
) -> tuple[T, dict[str, str | None]]:
    """ask(), with up to `searches` web searches. Also returns the pages that were really found,
    because an address in the reply is only the model's word."""
    use = searcher
    if use is None:
        raise AIError("AI is off: set AI_MODE=live")
    reply = await _paid(
        app,
        tenant_id,
        purpose,
        system,
        data,
        searches,
        lambda c, user, allowed: use(c, system, user, schema, allowed, blocked),
    )
    return schema.model_validate(reply.data.model_dump()), reply.sources


async def _paid(
    app: Sessions,
    tenant_id: UUID,
    purpose: str,
    system: str,
    data: Mapping[str, Any],
    searches: int,
    call: Callable[[Config, str, int], Awaitable[Reply]],
    extra_tokens: int = 0,
) -> Reply:
    config = load_config()
    user = json.dumps(data, ensure_ascii=False)

    async with tenant_session(app, tenant_id) as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:t, 1))"), {"t": str(tenant_id)}
        )
        used, searched = (
            await session.execute(
                text(
                    "SELECT coalesce(sum(coalesce(actual, reserved)), 0), "
                    "coalesce(sum(searches), 0) FROM llm_usage "
                    "WHERE created_at >= date_trunc('month', now(), 'UTC')"
                )
            )
        ).one()
        allowed = max(0, min(searches, config.monthly_searches - searched))
        if searches and allowed < 1:
            raise OverBudget("this month's web searches are used up")
        # Two characters a token overestimates, so the reservation errs on the high side. The
        # model reads everything again after each search, with one more set of results.
        prompt = (len(system) + len(user)) // 2 + extra_tokens
        results = config.tokens_per_search * allowed * (allowed + 1) // 2
        worst = cost_micro_usd(
            config, config.model, prompt * (allowed + 1) + results, config.max_tokens, allowed
        )
        if used + worst > config.monthly_budget_usd * 1_000_000:
            raise OverBudget(SPENT)
        row = await session.scalar(
            text(
                "INSERT INTO llm_usage (tenant_id, purpose, model, reserved, searches) "
                "VALUES (:t, :p, :m, :r, :s) RETURNING id"
            ),
            {"t": tenant_id, "p": purpose, "m": config.model, "r": worst, "s": allowed},
        )

    async def settle(model: str, into: int, out: int, searched: int) -> None:
        actual = cost_micro_usd(config, model, into, out, searched)
        async with tenant_session(app, tenant_id) as session:
            await session.execute(
                text(
                    "UPDATE llm_usage SET model = :m, input_tokens = :i, output_tokens = :o, "
                    "actual = :a, searches = :s WHERE id = :id"
                ),
                {"m": model, "i": into, "o": out, "a": actual, "s": searched, "id": row},
            )

    try:
        reply = await call(config, user, allowed)
    except anthropic.APIStatusError:
        await settle(config.model, 0, 0, 0)  # rejected by the API: nothing was billed
        raise
    # Any other failure keeps the reservation: it may have been billed.
    await settle(reply.model, reply.input_tokens, reply.output_tokens, reply.searches)
    return reply
