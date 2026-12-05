"""Scoring a card against the seven tests of docs/card-quality.md (ADR 0046). Pure.

The judge is an AI, used to compare versions of the engine and the prompts quickly. It is a proxy:
a person's grade always outranks it, and the two are compared whenever people grade.
"""

from collections.abc import Sequence
from statistics import mean
from typing import Any

DIMENSIONS = ("true", "fair", "material", "specific", "honest", "plain")
SEND_BAR = 4  # a card is "good" when every dimension is at least this


def summarize(scores: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Averages per test, the share a person would send as it is, and the weakest test."""
    if not scores:
        return {"cards": 0}
    per = {d: round(mean(float(s[d]) for s in scores), 2) for d in DIMENSIONS}
    good = sum(1 for s in scores if all(int(s[d]) >= SEND_BAR for d in DIMENSIONS))
    would = sum(1 for s in scores if s.get("would_send"))
    return {
        "cards": len(scores),
        "average": per,
        "overall": round(mean(per.values()), 2),
        "weakest": min(per, key=per.__getitem__),
        "every_test_at_4_or_more": f"{good}/{len(scores)}",
        "judge_would_send": f"{would}/{len(scores)}",
        "false_statements": sum(1 for s in scores if int(s["true"]) <= 2),
    }
