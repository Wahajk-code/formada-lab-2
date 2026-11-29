# ruff: noqa: E501  (plain-words text)
"""What a mapping says about itself, kept to what a reader needs.

The mapper explains each shape in `filters` (the rules applied to the customer's rows) and `questions`
(what must be confirmed). After a repair it sometimes tells the story of the repair instead ("the
previous error came from qualifying output columns"): true, but it is about our query, not about the
customer's data, and it confuses the person deciding. This drops those lines and repeats of a line.

Pure: no I/O.
"""

import re
from typing import Any

# A line that narrates a fix or an error of ours rather than a rule on the customer's rows.
NARRATION = re.compile(
    r"(previous (?:error|attempt|version|query)|earlier (?:error|attempt)|was refused|were refused|"
    r"warehouse refused|compilation error|invalid identifier|now unqualified|now fixed|"
    r"repaired|re-?wrote|rewritten to|this time|first attempt)",
    re.IGNORECASE,
)


def _clean(lines: list[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in lines:
        text = " ".join(str(raw).split())
        key = text.lower().rstrip(".")
        if not text or NARRATION.search(text) or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def settle_status(data: dict[str, Any], checks: dict[str, Any]) -> dict[str, Any]:
    """`mapped` only when every field has a source that holds data. The mapper says mapped while a
    field is NULL, or reads a column that is empty in every row; code knows better after the check."""
    per = checks.get("archetypes") or {}
    shapes = []
    for a in data.get("archetypes", []):
        if a.get("status") == "mapped":
            fills = {
                f["field"]: f["fill_pct"] for f in (per.get(a["archetype"]) or {}).get("fills", [])
            }
            gaps = [
                f
                for f in a.get("fields", [])
                if not f.get("source_columns") or fills.get(f["field"]) == 0
            ]
            if gaps:
                a = {**a, "status": "partial"}
        shapes.append(a)
    return {**data, "archetypes": shapes}


def clean(data: dict[str, Any]) -> dict[str, Any]:
    """A copy of a mapping answer with the narration of repairs left out of filters and questions."""
    shapes = []
    for a in data.get("archetypes", []):
        shapes.append(
            {
                **a,
                "filters": _clean(a.get("filters", [])),
                "questions": _clean(a.get("questions", [])),
            }
        )
    return {**data, "archetypes": shapes}
