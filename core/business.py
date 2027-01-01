"""What a business enters about itself in the app (docs/PILOT.md). Nothing specific to one
business lives in a file or in code: its lead form, scoring and first email come from here."""

import hashlib
import re
from datetime import date
from string import Formatter
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import text

from core.contract import Area, TenantContext

KEY = "business_settings"  # the confirmed fact that holds them; brain.confirmed_facts hides it
PACK = "own"  # what the niche_pack fact says when the pack is made from these settings
GOOD = 30  # [A] points for each good answer
PLACES = {"first_name", "offer", "booking_link"}
CHANNELS = {"phone": "call me", "whatsapp": "message me on WhatsApp"}

Line = Field(min_length=1, max_length=80, pattern=r"^[^\r\n]+$")


class Ask(BaseModel, extra="forbid"):
    """One question for a lead. With no answers to choose from, the person types theirs."""

    label: str = Line
    answers: list[str] = Field(default=[], max_length=10)
    good: list[str] = []  # which of the answers make a good lead
    at_least: int | None = Field(default=None, gt=0, le=1_000_000_000)  # for a typed number

    @model_validator(mode="after")
    def fits(self) -> "Ask":
        if any(not 0 < len(a) <= 80 for a in self.answers):
            raise ValueError("an answer has 1 to 80 characters")
        if len({a.lower() for a in self.answers}) != len(self.answers) or len(self.answers) == 1:
            raise ValueError("give at least two different answers, or none")
        if not set(self.good) <= set(self.answers) or len(set(self.good)) != len(self.good):
            raise ValueError("a good answer must be one of the answers")
        if self.at_least is not None and self.answers:
            raise ValueError("a smallest number is only for an answer people type")
        return self


class Settings(BaseModel, extra="forbid"):
    language: str = Field(min_length=2, max_length=40, pattern=r"^[^\r\n{}<>]+$")
    area: Area | None = None  # empty: the whole country
    questions: list[Ask] = Field(min_length=1, max_length=3)
    banned_phrases: list[str] = Field(default=[], max_length=50)
    qualified_means: str = Field(min_length=5, max_length=500)
    first_email: str = Field(min_length=20, max_length=2000)
    # Besides email, which every lead is asked about.
    also_by: list[Literal["phone", "whatsapp"]] = []
    consent_wording: str | None = Field(default=None, min_length=10, max_length=300)
    # Stop rule: email when this much is spent, before tax, with fewer qualified leads than this.
    review_at_minor: int | None = Field(default=None, gt=0, le=1_000_000_000)
    review_min_qualified: int | None = Field(default=None, gt=0, le=10_000)
    review_since: date | None = None  # set by us: the day these two numbers were given

    @field_validator("banned_phrases")
    @classmethod
    def short(cls, value: list[str]) -> list[str]:
        if any(not 0 < len(p.strip()) <= 80 for p in value):
            raise ValueError("a banned phrase has 1 to 80 characters")
        return [p.strip() for p in value]

    @field_validator("first_email")
    @classmethod
    def only_our_places(cls, value: str) -> str:
        """It is filled in with format_map, which would otherwise reach into objects."""
        for _, name, spec, conversion in Formatter().parse(value):
            if name is not None and (name not in PLACES or spec or conversion):
                raise ValueError("use only {first_name}, {offer} and {booking_link} in braces")
        return value

    @model_validator(mode="after")
    def complete(self) -> "Settings":
        if len({q.label.lower() for q in self.questions}) != len(self.questions):
            raise ValueError("two questions are the same")
        if (self.review_at_minor is None) != (self.review_min_qualified is None):
            raise ValueError("the stop rule needs both the amount and the number of leads")
        if len(set(self.also_by)) != len(self.also_by):
            raise ValueError("a way to follow up is named twice")
        return self

    def also_consent(self, legal_name: str) -> dict[str, Any] | None:
        """The second, optional box on the lead form, apart from the one for email."""
        if not self.also_by:
            return None
        ways = " or ".join(CHANNELS[c] for c in self.also_by)
        wording = self.consent_wording or f"{legal_name} may {ways} about my enquiry."
        return {
            "key": "_".join(["consent", *self.also_by]),
            "text": wording,
            "channels": list(self.also_by),
        }


def key_for(label: str) -> str:
    """The same words always get the same key, so an answer to an old form is never scored by a
    new question."""
    plain = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:28]
    return f"q_{plain}_{hashlib.sha256(label.encode()).hexdigest()[:8]}".replace("__", "_")


async def load(ctx: TenantContext) -> Settings | None:
    stored = await ctx.session.scalar(
        text("SELECT value FROM brain_facts WHERE confirmed_at IS NOT NULL AND key = :k"),
        {"k": KEY},
    )
    return None if stored is None else Settings.model_validate(stored)
