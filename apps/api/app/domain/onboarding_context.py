# ruff: noqa: E501  (the sentences are product copy: the AI and the owner read them)
"""What onboarding learned about a customer's data, in the form each later AI can use.

Discovery finds the traps in the data, the team decides what to do about each one, and the team
runs checks and saves decisions. That knowledge must not stop at the end of onboarding:

- The Mapping AI gets the issue decisions, the checks the team ran, and the item cross-checks, so it
  maps around a known trap instead of rediscovering it.
- The card writer gets, for each signal, the short caveats of the area the signal comes from, so a
  card about stock cover can say honestly that part of the sales has no stock record.

Nothing here is a number the writer may invent: the caveat sentences are stored in the signal's
evidence, so every number in them is one the card is allowed to quote (and is checked as such).

Pure: no I/O.
"""

from typing import Any

from app.domain import discovery_cards as dc
from app.domain import issue_status as ist
from app.domain import question_answers as qa

# The standard shape a metric reads -> the area of the customer's data it comes from.
SHAPE_AREA = {
    "sales_line": "sales",
    "wholesale_order_line": "sales",
    "purchase_order": "purchasing",
    "purchase_order_line": "purchasing",
    "inventory_position": "inventory",
    "inventory_snapshot": "inventory",
}
STOCK_WORDS = ("INVENTORY", "STOCK")
MAX_CAVEATS = 4
TEXT = 230


def _cut(text: Any, n: int = TEXT) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _areas(out: dict[str, Any], issue: dict[str, Any]) -> list[str]:
    return dc._issue_areas(out, issue)


def decision_of(out: dict[str, Any], issue: dict[str, Any]) -> str:
    """What the team decided, in a few words ("" while the issue is open)."""
    now = ist.status_of(out, issue)
    word = {
        ist.ANSWERED: "the client answered",
        ist.ACCEPTED: "our team accepted this risk",
        ist.FIXED: "fixed",
    }.get(now["status"])
    if not word:
        return ""
    note = _cut(now.get("note"), 160)
    return f"{word}: {note}" if note else word


def for_mapping(
    out: dict[str, Any], probes: list[dict[str, Any]] | None, saved_notes: list[str] | None = None
) -> dict[str, Any]:
    """The Mapping AI's context from Discovery. Small on purpose: titles, the decision and a line of
    evidence for each issue that matters, then the measured answers the team asked for."""
    issues = []
    for i in out.get("quality_issues", []):
        if i.get("severity") not in ("high", "medium"):
            continue
        now = ist.status_of(out, i)
        issues.append(
            {
                "issue": i.get("title"),
                "severity": i.get("severity"),
                "areas": _areas(out, i) or ["general"],
                "decision": now["status"],
                "team_note": _cut(now.get("note"), 200) or None,
                "found": _cut(i.get("evidence"), 200),
                "handling_we_suggested": _cut(i.get("suggested_handling"), 200),
            }
        )
    return {
        "issues_and_decisions": issues,
        "questions_answered": [
            {
                "question": a["question"],
                "answer": a["answer"],
                "answered_by": a.get("source", "team"),
            }
            for a in qa.answered(out)
        ],
        "checks_the_team_ran": [p.get("headline") for p in (probes or []) if p.get("headline")][
            -6:
        ],
        "saved_decisions": list(saved_notes or []),
    }


def _overlap_lines(profile: dict[str, Any], area: str) -> list[str]:
    lines = []
    for o in profile.get("key_overlaps", []):
        w = o.get("weight_pct")
        if w is None or w >= 95:
            continue
        left = str(o["left"]).split(".")
        right = str(o["right"]).split(".")
        left_t, right_t = (
            (left[-2] if len(left) > 1 else left[0]),
            (right[-2] if len(right) > 1 else right[0]),
        )
        stock_side = any(s in left_t.upper() for s in STOCK_WORDS)
        touches = area in ("inventory", "sales") if stock_side else dc.area_of(right_t) == area
        if touches:
            lines.append(
                f"Only {w:g}% of the recent {str(o.get('measure') or 'volume').lower().replace('_', ' ')} in {right_t.lower().replace('_', ' ')} is on items that also have a {left_t.lower().replace('_', ' ')} record, so figures that need both miss the other {100 - w:g}%."
            )
    return lines


def caveats_for_area(
    out: dict[str, Any],
    profile: dict[str, Any],
    probes: list[dict[str, Any]] | None,
    area: str,
) -> list[str]:
    """Short plain sentences about the limits of the data in one area, for the card writer. High
    issues first; fixed issues are left out; a decision is added to the sentence."""
    ranked = sorted(
        (i for i in out.get("quality_issues", []) if i.get("severity") in ("high", "medium")),
        key=lambda i: 0 if i.get("severity") == "high" else 1,
    )
    lines: list[str] = []
    for i in ranked:
        if ist.status_of(out, i)["status"] == ist.FIXED:
            continue
        areas = _areas(out, i)
        if areas and area not in areas:
            continue
        said = _cut(f"{i.get('title')}. {i.get('evidence')}", 190)
        decision = decision_of(out, i)
        lines.append(f"{said} ({decision})" if decision else said)
    lines += _overlap_lines(profile, area)
    if area in ("inventory", "sales"):
        lines += [
            f"Check on the warehouse: {p['headline']}"
            for p in (probes or [])
            if p.get("kind") == "unmatched_items" and p.get("headline")
        ][-1:]
    return lines[: MAX_CAVEATS + 2]
