"""Niche behaviour is data: what the business entered itself (core/business.py), or
niches/<key>.yaml stored as immutable versions."""

import json
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from core import business
from core.contract import TenantContext
from core.db import Sessions

# The one key shared by a lead form question and the rules that score its answer.
KEY = r"^[a-z][a-z0-9_]{0,39}$"


class Option(BaseModel):
    key: str = Field(pattern=KEY)
    label: str


class Question(BaseModel):
    key: str = Field(pattern=KEY)
    label: str
    options: list[Option] = []  # empty: the person types their answer


class NichePack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    version: int
    offers: list[str]
    ad_angles: list[str]
    form_questions: list[Question]
    score_rules: list[dict[str, str | int]]
    follow_up_copy: dict[str, str]
    banned_phrases: list[str]
    special_category_hints: list[str]
    cost_per_lead_range: tuple[int, int]  # minor units
    currency: str

    @model_validator(mode="after")
    def rules_match_questions(self) -> "NichePack":
        asked = {q.key: q for q in self.form_questions}
        if len(asked) != len(self.form_questions):
            raise ValueError("two form questions have the same key")
        for rule in self.score_rules:
            question = asked.get(str(rule["question"]))
            if question is None:
                raise ValueError(f"a score rule names no form question: {rule['question']}")
            keys = {o.key for o in question.options}
            if "equals" in rule and keys and rule["equals"] not in keys:
                raise ValueError(f"a score rule names no option of {question.key}")
        return self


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


ANGLES = ["pain", "result", "proof", "comparison", "question"]


def from_settings(s: business.Settings) -> NichePack:
    questions, rules = [], list[dict[str, str | int]]()
    for asked in s.questions:
        key = business.key_for(asked.label)
        options = [Option(key=business.key_for(a), label=a) for a in asked.answers]
        questions.append(Question(key=key, label=asked.label, options=options))
        for good in asked.good:
            points = business.GOOD
            rules.append({"question": key, "equals": business.key_for(good), "points": points})
        if asked.at_least:
            rules.append({"question": key, "at_least": asked.at_least, "points": business.GOOD})
    return NichePack(
        key=business.PACK,
        version=1,
        offers=[],  # the confirmed offer, or what the mandate covers
        ad_angles=ANGLES,
        form_questions=questions,
        score_rules=rules,
        follow_up_copy={"first_email": s.first_email},
        banned_phrases=s.banned_phrases,
        special_category_hints=[],
        cost_per_lead_range=(0, 0),  # not known until the first weeks are measured
        currency="",
    )


async def latest(ctx: TenantContext, key: str) -> NichePack | None:
    if key == business.PACK:
        settings = await business.load(ctx)
        return from_settings(settings) if settings else None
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
