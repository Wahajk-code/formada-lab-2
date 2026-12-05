"""Our reviewer's verdict on a trial card, and what each workspace learns from it (ADR 0052).

During the trial, a person who knows the business reads every card and says one of:

  actionable    send it as it is: the owner would act on it
  rewrite       the finding is right and worth sending, the words or the action are not
  not_relevant  true, but not worth this role's time
  impossible    this role cannot act on it
  wrong         a number, a direction or a fact on the card is wrong

with reason codes (below) and a note in their own words. Three things follow, all per workspace:

1. Lessons: the newest verdicts, same role and same measure first, are given to the card writer and
   to the second reader on every later run, so the writer stops writing what the reviewer refuses
   and the reader blocks it when it does.
2. Rules: not relevant and cannot act propose a downweight or a forbid rule (domain/feedback), which
   our team accepts or rejects. Nothing changes detection until a person accepts it.
3. The same finding is not shown again: a refused one for the suppression period, any reviewed one
   in later trial rounds.

The scoreboard counts actionable cards against `trial_target_pct`. Pure.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.domain.agents import mask_numbers

VERDICTS: dict[str, str] = {
    "actionable": "Actionable: send as it is",
    "rewrite": "Right finding, needs rewording",
    "not_relevant": "Not relevant to this role",
    "impossible": "This role cannot act on it",
    "wrong": "Wrong: a number or fact is off",
}
GOOD = "actionable"
# The verdicts that stop the same finding from coming back to this role for a while.
REFUSED = frozenset({"not_relevant", "impossible", "wrong"})

REASONS: dict[str, str] = {
    "too_small": "Too small to matter",
    "normal_pattern": "Normal for this business (season, planned build, promotion)",
    "already_known": "The owner already knows or handles it",
    "wrong_owner": "Belongs to another role",
    "data_problem": "The data behind it is off",
    "wrong_number": "A number on the card is wrong",
    "wrong_direction": "Says up when it is down, or good when it is bad",
    "unclear": "Hard to understand",
    "wrong_action": "The suggested action is wrong or too vague",
    "missing_context": "Leaves out something the owner needs",
    "duplicate": "Same problem as another card",
    "other": "Something else",
}
# Reasons that say the finding itself should not have been raised (an engine matter), as opposed to
# the words of the card (a writer matter). The scoreboard splits misses this way.
ENGINE_REASONS = frozenset(
    {"too_small", "normal_pattern", "already_known", "wrong_owner", "data_problem", "duplicate"}
)
NOTE_LIMIT = 1000


def check_review(verdict: str, reasons: list[str], note: str | None) -> str | None:
    """Error message, or None. Anything short of actionable needs a reason code or a note."""
    if verdict not in VERDICTS:
        return f"unknown verdict {verdict!r}"
    unknown = [r for r in reasons if r not in REASONS]
    if unknown:
        return f"unknown reason {unknown[0]!r}"
    if len((note or "").strip()) > NOTE_LIMIT:
        return f"keep the note under {NOTE_LIMIT} characters"
    if verdict != GOOD and not reasons and not (note or "").strip():
        return "say why: pick a reason or write a few words"
    return None


# The trial ratings the console used before verdicts (kept for old clients and the rules path).
RATING_OF = {
    "actionable": "useful",
    "rewrite": "useful",
    "not_relevant": "not_relevant",
    "impossible": "impossible",
    "wrong": "wrong_number",
}
VERDICT_OF = {"useful": "actionable", "wrong_number": "wrong"}


def verdict_from_rating(rating: str) -> str:
    return VERDICT_OF.get(rating, rating)


@dataclass(frozen=True)
class Reviewed:
    """One stored review, as the lessons and the scoreboard read it."""

    role_node_id: Any
    metric_key: str | None
    signal_kind: str | None
    verdict: str
    reasons: tuple[str, ...]
    note: str | None
    title: str
    at: datetime
    run_id: Any = None


def lessons(
    reviews: Iterable[Reviewed], role_id: Any, metric_keys: set[str], since: datetime, limit: int
) -> list[Reviewed]:
    """The reviews to teach from, best first: same role, then same measure, then newest. Refused
    and rewritten cards teach most, so they fill the list before actionable ones; at least one
    actionable card stays in when there is one, as an example of what good looks like."""
    if limit <= 0:
        return []
    recent = [r for r in reviews if r.at >= since]

    def rank(r: Reviewed) -> tuple[bool, bool, datetime]:
        return (r.role_node_id == role_id, (r.metric_key or "") in metric_keys, r.at)

    bad = sorted((r for r in recent if r.verdict != GOOD), key=rank, reverse=True)
    good = sorted((r for r in recent if r.verdict == GOOD), key=rank, reverse=True)
    keep_good = 1 if good else 0
    picked = bad[: limit - keep_good] + good[:keep_good]
    room = limit - len(picked)
    if room > 0:
        picked += good[keep_good : keep_good + room]
    return picked


def _said(r: Reviewed) -> str:
    why = "; ".join(REASONS[c] for c in r.reasons if c in REASONS)
    note = mask_numbers((r.note or "").strip())
    return ": ".join(x for x in (why, note) if x)


def lessons_block(picked: list[Reviewed], for_checker: bool = False) -> str:
    """The section added to the writer's prompt (or the checker's). Numbers are masked: a lesson
    is about the kind of card, never a figure to copy. Empty when there is nothing yet."""
    if not picked:
        return ""
    head = (
        "# What our reviewer said about earlier cards for this customer\n"
        "A person who knows this business judged these cards. They outrank your own view of what "
        "is worth sending. Numbers are masked as N."
    )
    if for_checker:
        tail = (
            "Use them when you judge: a card that repeats what the reviewer refused (the same kind "
            "of finding for the same reason) is a block, and name the lesson in your reason."
        )
    else:
        tail = (
            "Do not write a card the reviewer would refuse for the same reason. Where they said "
            "how to word or act on a card, do that."
        )
    lines = [head]
    for r in picked:
        what = f"{r.metric_key or 'a measure'}" + (f", {r.signal_kind}" if r.signal_kind else "")
        said = _said(r)
        lines.append(
            f"- [{VERDICTS[r.verdict]}] ({what}) {mask_numbers(r.title)}"
            + (f". Reviewer said: {said}" if said else "")
        )
    lines.append(tail)
    return "\n".join(lines)


def scoreboard(reviews: Iterable[Reviewed], target_pct: float) -> dict[str, Any]:
    """How far the reviewed cards are from the target, overall and for the latest rounds."""
    items = list(reviews)
    total = len(items)
    good = sum(1 for r in items if r.verdict == GOOD)
    verdicts = Counter(r.verdict for r in items)
    reasons = Counter(c for r in items if r.verdict != GOOD for c in r.reasons)
    engine = sum(
        1 for r in items if r.verdict != GOOD and any(c in ENGINE_REASONS for c in r.reasons)
    )
    by_metric: dict[str, Counter[str]] = {}
    for r in items:
        by_metric.setdefault(r.metric_key or "-", Counter())[r.verdict] += 1
    pct = round(100 * good / total, 1) if total else None
    return {
        "reviewed": total,
        "actionable": good,
        "actionable_pct": pct,
        "target_pct": target_pct,
        "met": pct is not None and pct >= target_pct,
        "verdicts": dict(verdicts),
        "reasons": dict(reasons.most_common()),
        "misses_from_engine": engine,
        "misses_from_words": total - good - engine,
        "by_metric": [
            {
                "metric": m,
                "reviewed": sum(c.values()),
                "actionable": c[GOOD],
                "verdicts": dict(c),
            }
            for m, c in sorted(by_metric.items(), key=lambda kv: -sum(kv[1].values()))
        ],
    }


def card_copy(card: Any) -> dict[str, Any]:
    """What is kept of a card with its review: the words and the evidence the reviewer read."""
    ev = card.evidence or {}
    keep = (
        "metric", "metric_key", "unit", "entity", "signal_kind", "current_value", "baseline_mean",
        "baseline_weeks", "change_vs_baseline_pct", "peers", "money", "data_notes",
        "estimated_impact", "series",
    )  # fmt: skip
    return {
        "title": card.title,
        "what": card.what,
        "so_what": card.so_what,
        "now_what": card.now_what,
        "decision_used": card.decision_used,
        "expected_impact": float(card.expected_impact),
        "evidence": {k: ev[k] for k in keep if k in ev},
    }
