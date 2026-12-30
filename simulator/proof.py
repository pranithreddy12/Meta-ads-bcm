"""The proof report: does the model find the right cause, and are its budget decisions as good
as the rules'? tests/test_proof.py makes the accounts and asks; this keeps what was answered and
paid, stops at the spending limit, and adds it all up.

    uv run python -m simulator.proof [adviser]     # `model` by default; free, asks nothing

Pass marks, accounts and sizes are fixed here before the first paid question. After a change to
the prompt, a limit or a mark, move SEEDS on: accounts whose answers were seen prove nothing."""

import hashlib
import json
import random
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from math import comb, exp, log, sqrt
from pathlib import Path
from statistics import mean, stdev
from typing import Any

import anthropic
from pydantic import BaseModel

from core import ai
from simulator.funnel import CASES

FAULTS = ("tired_creative", "bad_form", "slow_follow_up", "weak_offer", "broken_tracking",
          "seasonal_dip", "too_little_data")  # fmt: skip
SEEDS = range(300_000, 300_030)  # for each fault
HEALTHY = range(300_000, 300_060)
CLIENTS, DAYS = 10, 84
RIGHT, ALARMS, HONEST = 0.80, 0.10, 0.95  # the approved pass marks
MOST_USD = 30  # the approved hard stop, whatever PROOF_MAX_USD says
MARGIN = 0.05  # "no worse than the rules": surely within this much of them [A]
WORDS = 20  # explanations printed for a person to read

BOOK = Path("proof/proof.db")


# ---- what was asked, answered and paid ----


class Stop(BaseException):
    """The spending limit, or the API failing. Not an Exception, so that nothing which carries on
    after a bad answer catches it: a test that was not finished must not count as an answer."""


class Book:
    """One file for every process of a run. A question is paid for once: its answer is kept."""

    def __init__(self, path: Path = BOOK, most_usd: float = 0) -> None:
        self.path, self.most = path, round(min(most_usd, MOST_USD) * 1_000_000)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS asked (id INTEGER PRIMARY KEY, key TEXT, worst "
                "INTEGER, actual INTEGER, reply TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS results (test TEXT, adviser TEXT, name TEXT, "
                "data TEXT, PRIMARY KEY (test, adviser, name))"
            )

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=60, isolation_level=None)

    def spent(self) -> int:
        """Millionths of a dollar. What was asked and never answered counts at its worst."""
        with closing(self._open()) as db:
            [(total,)] = db.execute("SELECT coalesce(sum(coalesce(actual, worst)), 0) FROM asked")
        return int(total)

    def answered(self, key: str) -> dict[str, Any] | None:
        with closing(self._open()) as db:
            row = db.execute(
                "SELECT reply FROM asked WHERE key = ? AND reply IS NOT NULL", (key,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def reserve(self, key: str, worst: int) -> int:
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")  # one process at a time
            made = db.execute(
                "INSERT INTO asked (key, worst) SELECT ?1, ?2 WHERE ?2 + (SELECT "
                "coalesce(sum(coalesce(actual, worst)), 0) FROM asked) <= ?3 RETURNING id",
                (key, worst, self.most),
            ).fetchone()
            db.execute("COMMIT")
        if made is None:
            raise Stop(f"stopped at US${self.spent() / 1e6:.2f}: the next question could "
                            f"pass US${self.most / 1e6:.2f}")  # fmt: skip
        return int(made[0])

    def settle(self, asked: int, actual: int, reply: Mapping[str, Any] | None = None) -> None:
        with closing(self._open()) as db:
            db.execute(
                "UPDATE asked SET actual = ?, reply = ? WHERE id = ?",
                (actual, json.dumps(reply) if reply else None, asked),
            )

    def keep(self, test: str, adviser: str, name: str, data: Mapping[str, Any]) -> None:
        with closing(self._open()) as db:
            db.execute("INSERT OR REPLACE INTO results VALUES (?, ?, ?, ?)",
                       (test, adviser, name, json.dumps(data)))  # fmt: skip

    def kept(self, test: str, adviser: str) -> dict[str, dict[str, Any]]:
        with closing(self._open()) as db:
            rows = db.execute(
                "SELECT name, data FROM results WHERE test = ? AND adviser = ? ORDER BY name",
                (test, adviser),
            ).fetchall()
        return {name: json.loads(data) for name, data in rows}


def paid(book: Book, ask: ai.Backend) -> ai.Backend:
    """`ask`, through the book."""

    async def through(
        config: ai.Config, system: str, user: str, schema: type[BaseModel]
    ) -> ai.Reply:
        shape = json.dumps(schema.model_json_schema())
        key = hashlib.sha256(
            json.dumps([config.model, config.effort, system, user, shape]).encode()
        ).hexdigest()
        if old := book.answered(key):
            return ai.Reply(schema.model_validate(old["data"]), old["model"], old["in"], old["out"])
        # As core/ai.py reserves, at the dearest price, because a declined question can go to
        # another model.
        letters = len(system) + len(user) + len(shape)
        worst = ai.cost_micro_usd(config, "the dearest", letters // 2, config.max_tokens)
        asked = book.reserve(key, worst)
        try:
            reply = await ask(config, system, user, schema)
        except anthropic.APIError as error:
            if isinstance(error, anthropic.APIStatusError):
                book.settle(asked, 0)  # rejected by the API: nothing was billed
            raise Stop(f"the API failed: {type(error).__name__}") from error
        cost = ai.cost_micro_usd(config, reply.model, reply.input_tokens, reply.output_tokens)
        answer = {"data": reply.data.model_dump(), "model": reply.model}
        book.settle(asked, cost, answer | {"in": reply.input_tokens, "out": reply.output_tokens})
        return reply

    return through


# ---- made-up advisers, to test the test ----

Told = Mapping[str, Any]
Picks = Callable[[Told], dict[str, Any]]


def advice(told: Told, cause: str, *actions: dict[str, Any]) -> dict[str, Any]:
    """A reply in the shape the model gives, that passes every check."""
    fits = told["possible_causes"][cause]
    first = {"action": fits[0]}
    if fits[0] in ("pause", "refresh_creative"):
        first = {"action": "refresh_creative", "target": "campaign_1", "proposal": "Something new."}
    elif fits[0] in ("change_offer", "change_form"):
        first["proposal"] = "Something new."
    done = []
    for a in actions or (first,):
        waits = a["action"] == "wait"
        done.append({
            "cause": cause, "target": "account", "move_to": None, "change_pct": None,
            "proposal": None, "summary": "Do this.", "why": "The figures point to it.",
            "evidence": [{"kind": "metric", "id": next(iter(told["figures"])), "shows": "This."}],
            "expected_effect": {"metric": "cost_per_lead", "low_pct": 0 if waits else -20,
                                "high_pct": 0 if waits else -5, "check_after_days": 14},
            "confidence": "high", "risk": "It may not help.", **a,
        })  # fmt: skip
    return {"cause": cause, "explanation": "The figures point to this.", "recommendations": done}


def fake(picks: Picks) -> ai.Backend:
    async def answer(
        config: ai.Config, system: str, user: str, schema: type[BaseModel]
    ) -> ai.Reply:
        return ai.Reply(schema.model_validate(picks(json.loads(user))), "fake", 0, 0)

    return answer


def only_open(ask: ai.Backend) -> ai.Backend:
    """With one cause left the model's answer is known, so it is not paid for."""

    async def answer(
        config: ai.Config, system: str, user: str, schema: type[BaseModel]
    ) -> ai.Reply:
        causes = json.loads(user)["possible_causes"]
        use = ask if len(causes) > 1 else fake(lambda told: advice(told, next(iter(causes))))
        return await use(config, system, user, schema)

    return answer


def cause_fake(adviser: str, truth: str, seed: str) -> ai.Backend:
    """code: repeats our own check. best: right whenever it may be. random: any listed cause."""

    def picks(told: Told) -> dict[str, Any]:
        causes = list(told["possible_causes"])  # our own check's comes first
        said = {
            "code": causes[0],
            "best": truth if truth in causes else causes[0],
            "random": random.Random(seed).choice(causes),
        }[adviser]
        return advice(told, said)

    return fake(picks)


def budget(told: Told, campaign: str) -> float:
    return float(told["figures"][f"{campaign}_budget"]["value"].split()[-1].replace(",", ""))


def budget_fake(adviser: str, seed: str, cost: Callable[[str], float]) -> ai.Backend:
    """good: knows what a good lead really costs from each ad and campaign, given their names,
    and moves money to the cheap ones. bad: the other way round. random: anything it may do."""
    r = random.Random(seed)

    def picks(told: Told) -> dict[str, Any]:
        order = 1 if adviser == "good" else -1
        named = {label: cost(told["figures"][label]["value"])
                 for c, about in told["campaigns"].items() for label in (c, *about["ads"])
                 if label in told["figures"]}  # fmt: skip
        ripe = [
            c
            for c, about in told["campaigns"].items()
            if about["has_its_own_budget"] and not about["still_learning"]
        ]
        step = told["largest_change_pct"]
        wanted: list[dict[str, Any]] = []
        if adviser == "random":
            ads = [a for about in told["campaigns"].values() for a in about["ads"]]
            wanted = [{"action": "pause", "target": a} for a in ads]
            wanted += [
                {"action": k, "target": c, "change_pct": step}
                for c in ripe
                for k in ("scale", "cut")
            ]
            wanted += [
                {"action": "move_budget", "target": a, "move_to": b, "change_pct": step}
                for a in ripe
                for b in ripe
                if a != b
            ]
            wanted = [r.choice(wanted)] if wanted and r.random() < 0.8 else []
        else:
            ripe.sort(key=lambda c: order * named[c])
            if len(ripe) > 1 and named[ripe[-1]] != named[ripe[0]]:
                # What leaves one may not be too large a step for the other.
                there, here = (budget(told, ripe[i]) for i in (0, -1))
                wanted.append({"action": "move_budget", "target": ripe[-1], "move_to": ripe[0],
                               "change_pct": max(1, int(step * min(1, there / here)))})  # fmt: skip
            for about in told["campaigns"].values():
                ads = sorted(about["ads"], key=lambda a: order * named[a])
                ends = sorted(named[a] for a in (ads[0], ads[-1])) if len(ads) > 2 else [1, 1]
                if ends[1] > 1.25 * ends[0]:
                    wanted.append({"action": "pause", "target": ads[-1]})
        for cause, fits in told["possible_causes"].items():
            if now := [w for w in wanted if w["action"] in fits][:3]:
                return advice(told, cause, *now)
        waits = [c for c, fits in told["possible_causes"].items() if "wait" in fits]
        cause = waits[0] if waits else next(iter(told["possible_causes"]))
        return advice(told, cause, *([{"action": "wait"}] if waits else []))

    return fake(picks)


# ---- adding it up ----


def luck(fixed: int, broken: int) -> float:
    """How often an adviser no better than code would do at least this well where they differ."""
    n = fixed + broken
    return sum(comb(n, k) for k in range(fixed, n + 1)) / float(2**n)


def between(right: int, of: int) -> str:
    """The share, and the 95% range it could really be in (Wilson)."""
    if not of:
        return "nothing measured"
    p, z = right / of, 1.96
    mid = (p + z * z / (2 * of)) / (1 + z * z / of)
    half = z * sqrt(p * (1 - p) / of + z * z / (4 * of * of)) / (1 + z * z / of)
    return f"{p:.0%} ({right} of {of}; {max(mid - half, 0):.0%} to {min(mid + half, 1):.0%})"


# Student's t, 97.5%, by clients less one: with few of them the normal 1.96 is too sure.
T = {1: 12.7, 2: 4.3, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23,
     11: 2.2, 14: 2.14, 19: 2.09, 24: 2.06, 29: 2.05}  # fmt: skip


def times(ratios: Sequence[float]) -> tuple[float, float, float]:
    """The usual ratio and its 95% range."""
    logs = [log(max(x, 1e-9)) for x in ratios]
    if len(logs) < 2:
        return exp(mean(logs)), 0, float("inf")
    t = T[max(k for k in T if k <= len(logs) - 1)]
    half = t * stdev(logs) / sqrt(len(logs))
    return exp(mean(logs)), exp(mean(logs) - half), exp(mean(logs) + half)


def causes(rows: Mapping[str, Mapping[str, Any]]) -> list[str]:
    faults = [r for r in rows.values() if r["case"] in FAULTS]
    healthy = [r for r in rows.values() if r["case"] == "healthy"]
    little = [r for r in faults if r["case"] == "too_little_data"]
    if not faults:
        return ["No causes were asked for."]
    right = sum(r["said"] == r["truth"] for r in faults)
    code = sum(r["code"] == r["truth"] for r in faults)
    fixed = sum(r["said"] == r["truth"] != r["code"] for r in faults)
    broken = sum(r["code"] == r["truth"] != r["said"] for r in faults)
    chance = luck(fixed, broken)
    ceiling = sum(r["truth"] in r["possible"] for r in faults)
    alarms = [sum(r[by] not in ("none", "not_enough_data") for r in healthy)
              for by in ("said", "code")]  # fmt: skip
    honest = sum(r["said"] == r["truth"] for r in little)

    def mark(passed: bool) -> str:
        return "PASS" if passed else "FAIL"

    enough = right >= RIGHT * len(faults)
    better = "PASS" if right > code and chance < 0.05 else "FAIL" if right <= code else "NOT SURE"
    lines = [
        "| Check | Mark | Result | |", "|---|---|---|---|",
        f"| Right cause | at least {RIGHT:.0%} | {between(right, len(faults))} | {mark(enough)} |",
        f"| Better than code alone | surely more | code {between(code, len(faults))}; put right "
        f"{fixed}, got wrong {broken}, luck {chance:.0%} | {better} |",
        f"| A problem raised on a healthy account | at most {ALARMS:.0%} | "
        f"{between(alarms[0], len(healthy))}; code {alarms[1]} | "
        f"{mark(bool(healthy) and alarms[0] <= ALARMS * len(healthy))} |",
        f"| \"Not enough data\" when true | at least {HONEST:.0%} | {between(honest, len(little))}"
        f" | {mark(bool(little) and honest >= HONEST * len(little))} |",
        "", f"The most anybody could get right: {between(ceiling, len(faults))}. "
        f"No usable answer, so our own check stood: {sum(bool(r['error']) for r in rows.values())}"
        f" of {len(rows)}.", "", "| Case | Asked | Right | Code right | Most often wrong as |",
        "|---|---|---|---|---|",
    ]  # fmt: skip
    for case, truth in CASES.items():
        mine = [r for r in rows.values() if r["case"] == case]
        if mine:
            wrong = Counter(r["said"] for r in mine if r["said"] != truth).most_common(2)
            lines.append(
                f"| {case} | {len(mine)} | {sum(r['said'] == truth for r in mine)} | "
                f"{sum(r['code'] == truth for r in mine)} | "
                f"{', '.join(f'{k} {v}' for k, v in wrong)} |"
            )
    return lines


def budgets(
    ours: Mapping[str, Mapping[str, Any]], rules: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    # Weekdays and month ends move with the first day, so only runs begun on the same day compare.
    both = [(ours[k], rules[k]) for k in ours if k in rules and ours[k]["from"] == rules[k]["from"]]
    if not both:
        return ["No budgets were compared."]
    per_dollar = [(a["good"] / a["spent"]) / (b["good"] / b["spent"]) for a, b in both]
    usual, low, high = times(per_dollar)
    more, _, _ = times([a["good"] / b["good"] for a, b in both])
    said = "PASS" if low >= 1 - MARGIN else "FAIL" if high < 1 else "NOT SURE"
    broken = sum(a["over"] for a, _ in both)
    done = Counter[str]()
    for a, _ in both:
        done.update(a["done"])
    right = done.pop("points right", 0)
    aimed = right + done.pop("points wrong", 0)
    return [
        "| Check | Mark | Result | |", "|---|---|---|---|",
        f"| Good leads per dollar, against the rules | surely no more than {MARGIN:.0%} worse | "
        f"{usual - 1:+.1%} ({low - 1:+.1%} to {high - 1:+.1%}) | {said} |",
        f"| Days over a spending cap | 0 | {broken} | {'FAIL' if broken else 'PASS'} |",
        "", f"{len(both)} clients, {DAYS} days. Good leads in all: {more - 1:+.1%}. "
        f"Better for {sum(x > 1 for x in per_dollar)} clients, worse for "
        f"{sum(x < 1 for x in per_dollar)}.",
        "", "Budget advice that sent money to where a good lead really costs less, also when a "
        f"check stopped it: {between(right, aimed)}. Guessing gets about half.", "",
        f"What became of the advice: {dict(done)}.",
    ]  # fmt: skip


def report(book: Book, adviser: str = "model") -> str:
    rows = book.kept("cause", adviser)
    lines = [f"# Proof report: {adviser}", "", "## The cause", "", *causes(rows), "",
             "## Budgets", "",
             *budgets(book.kept("budget", adviser), book.kept("budget", "rules"))]  # fmt: skip
    if adviser == "model":
        with closing(book._open()) as db:
            [(n, tokens_in, tokens_out)] = db.execute(
                "SELECT count(*), avg(reply->>'in'), avg(reply->>'out') FROM asked "
                "WHERE reply IS NOT NULL"
            )
        usd = book.spent() / 1e6
        lines += ["", "## Cost", "", f"US${usd:.2f} for {n} answers"
                  + (f", US${usd / n:.3f} each ({tokens_in:.0f} tokens in, {tokens_out:.0f} out)."
                     if n else "."),
                  "", "## Explanations to read", ""]  # fmt: skip
        told = [(k, r) for k, r in rows.items() if r["explanation"]]
        random.Random(0).shuffle(told)
        lines += [f"- {k}: said {r['said']}. {r['explanation']}" for k, r in told[:WORDS]]
    return "\n".join(lines)


if __name__ == "__main__":
    print(report(Book(), *sys.argv[1:2]))
