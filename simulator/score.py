"""How often a diagnosis names the right cause.

uv run python -m simulator.score            # the accounts used while building
uv run python -m simulator.score --unseen   # accounts never looked at while building
uv run python -m simulator.score --best     # if the right cause is always picked when offered
"""

import sys
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from functools import partial

from products.meta_ads import funnel
from simulator.funnel import CASES, Account, account

BUILDING, UNSEEN = range(0, 200), range(100_000, 100_400)


LIMITS = funnel.load_limits()
Found = dict[str, Counter[str]]  # case -> how often each cause was given


def code_only(a: Account) -> str:
    return funnel.diagnose(a.today, a.days, a.leads, a.connected, LIMITS).cause


def best_pick(a: Account) -> str:
    """The most anyone choosing from funnel.possible() could get right."""
    seen = funnel.diagnose(a.today, a.days, a.leads, a.connected, LIMITS)
    return CASES[a.case] if CASES[a.case] in funnel.possible(seen, LIMITS) else seen.cause


def score(
    seeds: Iterable[int], answer: Callable[[Account], str] = code_only
) -> tuple[Found, Found, Found]:
    """All accounts, those with a budget under 100 a day, and the rest."""

    def empty() -> Found:
        return {c: Counter() for c in CASES}

    found = empty(), empty(), empty()
    for seed in seeds:
        for case in CASES:
            a = account(case, seed)
            cause = answer(a)
            for table in (found[0], found[1 if a.daily_budget < 10_000 else 2]):
                table[case][cause] += 1
    return found


def right(found: Found, case: str) -> float:
    return found[case][CASES[case]] / max(found[case].total(), 1)


def show(found: Found) -> None:
    print(f"{'case':17}{'right':>7}{'unsure':>8}{'wrong':>7}   most often wrong as")
    for case, answers in found.items():
        n, truth = max(answers.total(), 1), CASES[case]
        unsure = 0 if truth == "not_enough_data" else answers["not_enough_data"]
        wrong = Counter({k: v for k, v in answers.items() if k not in (truth, "not_enough_data")})
        worst = ", ".join(f"{k} {v / n:.0%}" for k, v in wrong.most_common(3))
        shares = f"{answers[truth] / n:7.0%}{unsure / n:8.0%}{wrong.total() / n:7.0%}"
        print(f"{case:17}{shares}   {worst}")


if __name__ == "__main__":
    seeds = UNSEEN if "--unseen" in sys.argv else BUILDING
    with ProcessPoolExecutor() as pool:  # one piece each, added up again
        answer = best_pick if "--best" in sys.argv else code_only
        pieces = list(pool.map(partial(score, answer=answer), [seeds[i::8] for i in range(8)]))
    for i, title in enumerate(("All", "Under 100 a day", "100 a day and more")):
        print(f"\n{title}")
        show({c: sum((p[i][c] for p in pieces), Counter()) for c in CASES})
