"""Score rules come from the niche pack. Lead answers are untrusted data."""

import re
from collections.abc import Mapping, Sequence

from core.niche import NichePack, Question

# What Meta fills in itself. Everything else must be a question the form asked.
CONTACT_FIELDS = {"full_name", "first_name", "last_name", "email", "phone_number", "work_email"}


def _value(question: Question, answer: str) -> str | None:
    """The answer in the rules' terms, or None if it cannot be read."""
    answer = answer.strip().lower()
    if not question.options:
        return answer or None
    return next((o.key for o in question.options if answer in (o.key, o.label.lower())), None)


def score(answers: Mapping[str, str], pack: NichePack) -> int | None:
    """None means a person needs to look: never a quiet zero."""
    asked = {q.key: q for q in pack.form_questions}
    if set(answers) - set(asked) - CONTACT_FIELDS:
        return None
    rules: Sequence[Mapping[str, str | int]] = pack.score_rules
    total = 0
    for rule in rules:
        key = str(rule["question"])
        value = _value(asked[key], answers.get(key, ""))
        if value is None:
            return None
        if "at_least" in rule:
            number = re.search(r"\d+", value.replace(",", ""))
            if number is None:
                return None
            hit = int(number.group()) >= int(rule["at_least"])
        else:
            hit = value == str(rule.get("equals", "")).lower()
        total += int(rule["points"]) if hit else 0
    return total


def safe_first_name(name: str | None) -> str:
    """A form filled with someone else's address must not carry our email with their text."""
    first = (name or "").split(" ")[0]
    plain = 0 < len(first) <= 40 and all(c.isalpha() or c in "-'" for c in first)
    return first if plain else "there"
