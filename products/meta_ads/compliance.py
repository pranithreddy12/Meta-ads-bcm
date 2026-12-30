"""Rules that no model can overrule. The AI reviewer can only make a verdict stricter."""

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

SEVERITY = {"pass": 0, "fix": 1, "block": 2}

PERSONAL = re.compile(
    r"\b(are you|you're|you are|do you (have|suffer|struggle)|struggling with|"
    r"your (age|race|religion|health|disability|diagnosis|debt|criminal record|weight))\b",
    re.I,
)
BEFORE_AFTER = re.compile(r"\bbefore\s*(and|&|/|vs\.?)\s*after\b", re.I)
QUOTE = re.compile(r'["“”★⭐]|\b(says|said a|testimonial)\b', re.I)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*\s*%?")


class Rules(BaseModel):
    max_length: dict[str, int]
    banned_phrases: list[str]
    claim_words: list[str]
    min_contrast: float
    sensitive_questions: list[str]
    employment_phrases: list[str]
    category_unsure_words: list[str]


@lru_cache
def load_rules(path: Path = Path("config/compliance.yaml")) -> Rules:
    return Rules.model_validate(yaml.safe_load(path.read_text("utf-8")))


def _has(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase.lower())}(?!\w)", text.lower()) is not None


def for_fields(rules: Rules, ad: Mapping[str, str]) -> Rules:
    """The rules for an ad that has only these texts: a video ad has no lines on a picture."""
    return rules.model_copy(
        update={"max_length": {k: v for k, v in rules.max_length.items() if k in ad}}
    )


def check(
    ad: Mapping[str, str],
    claim_ids: Sequence[str],
    approved: Mapping[str, str],
    facts: str,
    banned: Sequence[str],
    rules: Rules,
) -> tuple[str, list[str]]:
    """(verdict, reasons). `facts` is what the client confirmed, as one string."""
    block: list[str] = []
    fix: list[str] = []
    words = " ".join(ad.values()).replace("’", "'")
    cited = " ".join(approved[i] for i in claim_ids if i in approved)

    block += [f"cites a claim that is not approved: {i}" for i in claim_ids if i not in approved]
    block += [f"banned phrase: {p}" for p in [*rules.banned_phrases, *banned] if _has(words, p)]
    if PERSONAL.search(words):
        block.append("wording implies a personal attribute of the reader")
    if BEFORE_AFTER.search(words):
        block.append("before and after claim")
    if QUOTE.search(words):
        block.append("looks like a review or testimonial")
    # A number or a superlative must come from a cited claim or a confirmed fact.
    support = f"{cited} {facts}"
    known = {n.replace(" ", "") for n in NUMBER.findall(support)}
    block += [
        f"number with no approved source: {n.strip()}"
        for n in NUMBER.findall(words)
        if n.replace(" ", "") not in known
    ]
    block += [
        f"'{w}' with no approved claim behind it"
        for w in rules.claim_words
        if _has(words, w) and not _has(support, w)
    ]
    for name, limit in rules.max_length.items():
        value = ad.get(name, "")
        if not value.strip():
            fix.append(f"{name} is empty")
        elif len(value) > limit:
            fix.append(f"{name} is longer than {limit} characters")

    if block:
        return "block", block + fix
    return ("fix", fix) if fix else ("pass", [])


def check_form(
    questions: Sequence[Mapping[str, Any]],
    consent_text: str,
    banned: Sequence[str],
    support: str,
    rules: Rules,
) -> list[str]:
    """Why the lead form as it will be sent may not be used. Empty means it may."""
    asked = " . ".join(
        [str(q["label"]) for q in questions]
        + [str(o["label"]) for q in questions for o in q.get("options", [])]
    ).replace("\u2019", "'")
    everything = f"{asked} . {consent_text}"
    reasons = [f"asks about {w}" for w in rules.sensitive_questions if _has(asked, w)]
    reasons += [
        f"banned phrase: {p}" for p in [*rules.banned_phrases, *banned] if _has(everything, p)
    ]
    reasons += [
        f"'{w}' with no approved claim behind it"
        for w in rules.claim_words
        if _has(everything, w) and not _has(support, w)
    ]
    return reasons


def category(words: str, planned: str, rules: Rules) -> tuple[str | None, str]:
    """(special ad category, why a person must decide). Rules decide; the planner's opinion
    can only add doubt."""
    words = words.replace("\u2019", "'")
    if any(_has(words, p) for p in rules.employment_phrases):
        return "EMPLOYMENT", ""
    if found := [w for w in rules.category_unsure_words if _has(words, w)]:
        return None, f"the wording says {', '.join(found)}"
    if planned != "NONE":
        return None, "the planner took these for recruitment ads"
    return "NONE", ""


def worst(*verdicts: str) -> str:
    return max(verdicts, key=SEVERITY.__getitem__)


def contrast(first: str, second: str) -> float:
    """WCAG contrast ratio of two #rrggbb colours."""

    def light(colour: str) -> float:
        channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    low, high = sorted((light(first), light(second)))
    return (high + 0.05) / (low + 0.05)
