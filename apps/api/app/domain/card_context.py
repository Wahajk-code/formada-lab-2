"""What else moved for the same item (ADR 0046). Pure.

A card about one store's empty shelves is better when it can say the store's backorders rose too, or
that its sales did not. The writer cannot see other measures, so code finds the ones that moved for
the same item and hands them over with their direction. Matching is by the item's own name in each
measure, so nothing here knows what an item is.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import median
from typing import Any

from app.domain.config import RulesConfig
from app.domain.detection import Point


@dataclass(frozen=True)
class Related:
    key: str
    name: str
    unit: str
    higher_is_better: bool
    series: Mapping[str, Sequence[Point]]
    since: date | None = None  # nothing older is compared (a change in the data)
    template: str = ""  # which standard measure it is, so a library rule can name it


def related_measures(
    entity: str,
    others: Sequence[Related],
    exclude_key: str,
    rules: RulesConfig,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """The other measures that moved clearly for this item, biggest move first."""
    out: list[dict[str, Any]] = []
    need = rules.break_min_baseline_points
    for r in others:
        if r.key == exclude_key or entity not in r.series:
            continue
        pts = sorted(
            (p for p in r.series[entity] if r.since is None or p.period_start >= r.since),
            key=lambda p: p.period_start,
        )
        recent = pts[-rules.recent_weeks :]
        before = pts[-rules.recent_weeks - rules.trailing_weeks : -rules.recent_weeks]
        if len(recent) < rules.recent_weeks or len(before) < need:
            continue
        usual = median(p.value for p in before)
        now = sum(p.value for p in recent) / len(recent)
        if usual == 0:
            continue
        change = (now - usual) / abs(usual) * 100
        if abs(change) < rules.related_min_change_pct:
            continue
        out.append(
            {
                "measure": r.name,
                "unit": r.unit,
                "recent_level": round(now, 2),
                "usual_level": round(usual, 2),
                "change_pct": round(change),
                "direction": "worse" if (change < 0) == r.higher_is_better else "better",
                "template": r.template,
            }
        )
    out.sort(key=lambda d: -abs(d["change_pct"]))
    return out[: rules.related_max if limit is None else limit]


def explained_by_demand(
    own_change_pct: float | None, related: Sequence[Mapping[str, Any]], explainers: Sequence[str]
) -> dict[str, Any] | None:
    """A cost that grew because the demand behind it grew (stock up as sales rose more). Returns the
    explaining measure when one of `explainers` moved the good way by at least as much."""
    if own_change_pct is None:
        return None
    for r in related:
        if (
            r.get("template") in explainers
            and r["direction"] == "better"
            and abs(float(r["change_pct"])) >= abs(own_change_pct)
        ):
            return dict(r)
    return None
