"""Score rules come from the niche pack. Lead answers are untrusted data."""

import re
from collections.abc import Mapping, Sequence


def score(answers: Mapping[str, str], rules: Sequence[Mapping[str, str | int]]) -> int:
    total = 0
    for rule in rules:
        answer = answers.get(str(rule["question"]), "").strip().lower()
        if "at_least" in rule:
            number = re.search(r"\d+", answer.replace(",", ""))
            hit = bool(number) and int(number.group()) >= int(rule["at_least"])  # type: ignore[union-attr]
        else:
            hit = answer == str(rule.get("equals", "")).lower()
        total += int(rule["points"]) if hit else 0
    return total


def safe_first_name(name: str | None) -> str:
    """A form filled with someone else's address must not carry our email with their text."""
    first = (name or "").split(" ")[0]
    plain = 0 < len(first) <= 40 and all(c.isalpha() or c in "-'" for c in first)
    return first if plain else "there"
