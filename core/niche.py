"""Niche behaviour is data: niches/<key>.yaml, stored as immutable versions."""

import json
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from core.contract import TenantContext
from core.db import Sessions


class NichePack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    version: int
    offers: list[str]
    ad_angles: list[str]
    form_questions: list[str]
    score_rules: list[dict[str, str | int]]
    follow_up_copy: dict[str, str]
    banned_phrases: list[str]
    special_category_hints: list[str]
    cost_per_lead_range: tuple[int, int]  # minor units
    currency: str


def read(path: Path) -> NichePack:
    return NichePack.model_validate(yaml.safe_load(path.read_text("utf-8")))


async def load_packs(admin: Sessions, folder: Path = Path("niches")) -> None:
    """Deploy step, run with the migrator URL. A changed pack needs a new version number."""
    async with admin() as session, session.begin():
        for path in sorted(folder.glob("*.yaml")):  # noqa: ASYNC240 - deploy script
            pack = read(path)
            data = json.dumps(pack.model_dump(mode="json"))
            key = {"k": pack.key, "v": pack.version}
            await session.execute(
                text(
                    "INSERT INTO niche_pack_versions (key, version, data) "
                    "VALUES (:k, :v, CAST(:d AS jsonb)) ON CONFLICT (key, version) DO NOTHING"
                ),
                {**key, "d": data},
            )
            same = await session.scalar(
                text(
                    "SELECT data = CAST(:d AS jsonb) FROM niche_pack_versions "
                    "WHERE key = :k AND version = :v"
                ),
                {**key, "d": data},
            )
            if not same:
                raise ValueError(f"{path}: changed without raising its version")


async def latest(ctx: TenantContext, key: str) -> NichePack | None:
    data = await ctx.session.scalar(
        text(
            "SELECT data FROM niche_pack_versions WHERE key = :k ORDER BY version DESC LIMIT 1"
        ),
        {"k": key},
    )
    return None if data is None else NichePack.model_validate(data)


if __name__ == "__main__":
    import asyncio
    import os

    from core.db import make_sessions

    asyncio.run(load_packs(make_sessions(os.environ["DATABASE_URL_MIGRATOR"])))
