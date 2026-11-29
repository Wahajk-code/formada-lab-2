# ruff: noqa: E501  (the plain-words sentences are product copy)
"""What changed between two Discovery scans of the same customer (pure, no I/O).

After a re-run, the first question is "what is different now?": new or gone tables and views,
coverage that moved, issues that appeared or were solved, new measured dates and cross-check
figures. The comparison is made by code on the two answers and the two profiles they were made
from, so it never depends on the AI's wording.
"""

import re
from typing import Any

from app.domain import discovery_cards as dc

STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "the",
        "to",
        "was",
        "were",
        "with",
        "no",
        "not",
    ]
)


def _words(text: Any) -> set[str]:
    """The distinctive words of a sentence, crudely stemmed, so "Copied stock rows" and "Copies and
    back-filled stock rows" share what they are about."""
    found = re.findall(r"[a-z0-9]+", str(text).lower())
    return {w[:-1][:5] if len(w) > 3 and w.endswith("s") else w[:5] for w in found if w not in STOP}


def _alike(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _pair(
    old: list[dict[str, Any]], new: list[dict[str, Any]], key: str, threshold: float
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Match each new item with the old one it is the same thing as: the same title, else the most
    similar wording. Wording only: two different problems about the same columns stay two issues, because
    hiding a new issue is the worst thing a comparison can do. What is left over is new, or gone."""
    # Every possible match with how alike the two are, best first, so the closest pairs are made
    # before a weaker one can take an old item that belongs to a better match.
    candidates = []
    for ni, n in enumerate(new):
        for oi, o in enumerate(old):
            exact = str(o[key]).strip().lower() == str(n[key]).strip().lower()
            sim = 1.0 if exact else _alike(_words(o[key]), _words(n[key]))
            if sim >= threshold:
                candidates.append((sim, ni, oi))
    taken_new: set[int] = set()
    taken_old: set[int] = set()
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for _sim, ni, oi in sorted(candidates, key=lambda c: (-c[0], c[1], c[2])):
        if ni in taken_new or oi in taken_old:
            continue
        taken_new.add(ni)
        taken_old.add(oi)
        pairs.append((old[oi], new[ni]))
    fresh = [n for i, n in enumerate(new) if i not in taken_new]
    free = [o for i, o in enumerate(old) if i not in taken_old]
    return pairs, fresh, free


def _by(items: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {str(i.get(key, "")).upper(): i for i in items}


def _facts(profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for v in profile.get("semantic_views", []):
        for t in v.get("tables", []):
            if t.get("measured"):
                out[f"{v['view']}.{t['table']}".upper()] = t["measured"]
    return out


def _overlaps(profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f"{o['left']} > {o['right']}": o for o in profile.get("key_overlaps", [])}


def _short(name: str) -> str:
    return name.split(".")[-1]


def diff(
    old: dict[str, Any],
    new: dict[str, Any],
    old_profile: dict[str, Any],
    new_profile: dict[str, Any],
) -> dict[str, Any]:
    """The differences, grouped, each as one plain sentence."""
    changes: dict[str, list[str]] = {
        "views and tables": [],
        "coverage": [],
        "issues": [],
        "measured data": [],
        "cross-checks": [],
        "questions": [],
        "guide wording": [],
    }

    # views and tables
    old_views = {str(v["view"]).upper() for v in old_profile.get("semantic_views", [])}
    new_views = {str(v["view"]).upper() for v in new_profile.get("semantic_views", [])}
    for v in sorted(new_views - old_views):
        changes["views and tables"].append(f"New view: {v}.")
    for v in sorted(old_views - new_views):
        changes["views and tables"].append(f"View gone: {v}.")
    old_t = {str(t["table"]).upper(): t for t in old_profile.get("tables", [])}
    new_t = {str(t["table"]).upper(): t for t in new_profile.get("tables", [])}
    for t in sorted(new_t.keys() - old_t.keys()):
        changes["views and tables"].append(f"New table read: {t}.")
    for t in sorted(old_t.keys() - new_t.keys()):
        changes["views and tables"].append(f"Table no longer read: {t}.")
    for t in sorted(new_t.keys() & old_t.keys()):
        a, b = int(old_t[t].get("rows") or 0), int(new_t[t].get("rows") or 0)
        if a and abs(b - a) / a >= 0.02:
            changes["views and tables"].append(f"{_short(t)}: {a:,} rows before, {b:,} now.")

    # coverage
    oc, nc = _by(old.get("coverage", []), "family"), _by(new.get("coverage", []), "family")
    for fam in sorted(nc):
        was = oc.get(fam, {}).get("status")
        now = nc[fam].get("status")
        if was != now:
            changes["coverage"].append(
                f"{fam.lower().replace('_', ' ').capitalize()}: {was or 'not listed'} before, {now} now."
            )

    # issues
    # An issue the AI only worded differently is the same issue: it is not "new" and "gone".
    same, fresh_issues, gone_issues = _pair(
        old.get("quality_issues", []), new.get("quality_issues", []), "title", 0.4
    )
    for was, now in same:
        if was.get("severity") != now.get("severity"):
            changes["issues"].append(
                f"{now['title']}: {was.get('severity')} before, {now.get('severity')} now."
            )
    for i in fresh_issues:
        changes["issues"].append(f"New {i.get('severity', '')} issue: {i['title']}.")
    for i in gone_issues:
        changes["issues"].append(f"No longer listed ({i.get('severity', '')}): {i['title']}.")

    # measured data
    of, nf = _facts(old_profile), _facts(new_profile)
    for key in sorted(nf):
        if key in of:
            was_last, now_last = of[key].get("last_date"), nf[key].get("last_date")
            if was_last != now_last:
                changes["measured data"].append(
                    f"{_short(key)}: latest date {was_last} before, {now_last} now."
                )
            da, db = int(of[key].get("dates") or 0), int(nf[key].get("dates") or 0)
            if da and db != da:
                changes["measured data"].append(f"{_short(key)}: {da} dates before, {db} now.")
        else:
            changes["measured data"].append(f"{_short(key)} was measured this time.")

    # cross-checks between areas
    oo, no = _overlaps(old_profile), _overlaps(new_profile)
    for key, o in no.items():
        label = f"{_short(o['left'].rsplit('.', 1)[0])} and {_short(o['right'].rsplit('.', 1)[0])}"
        if key not in oo:
            tail = f", {o['weight_pct']}% of the volume" if o.get("weight_pct") is not None else ""
            changes["cross-checks"].append(
                f"New check, {label}: {o['pct_of_right']}% of items match{tail}."
            )
        elif oo[key].get("pct_of_right") != o.get("pct_of_right"):
            changes["cross-checks"].append(
                f"{label}: {oo[key].get('pct_of_right')}% of items matched before, {o['pct_of_right']}% now."
            )

    # questions to the client
    _, fresh_questions, _ = _pair(
        old.get("questions", []), new.get("questions", []), "question", 0.5
    )
    for q in fresh_questions:
        changes["questions"].append(f"New question: {q['question']}")

    if (old.get("summary") or "").strip() != (new.get("summary") or "").strip():
        changes["guide wording"].append("The summary was rewritten.")
    if (old.get("cadence") or "").strip() != (new.get("cadence") or "").strip():
        changes["guide wording"].append("The description of how often data arrives changed.")

    groups = {k: v for k, v in changes.items() if v}
    return {
        "changed": bool(groups),
        "total": sum(len(v) for v in groups.values()),
        "groups": groups,
        "unchanged": [k for k, v in changes.items() if not v and k != "guide wording"],
    }


def as_text(result: dict[str, Any], when: str = "") -> str:
    if not result["changed"]:
        return f"Nothing differs from the previous scan{when}."
    lines = [f"{result['total']} differences from the previous scan{when}:"]
    for group, items in result["groups"].items():
        lines += ["", group.capitalize()] + [f"- {i}" for i in items[:12]]
        if len(items) > 12:
            lines.append(f"- and {len(items) - 12} more")
    return "\n".join(lines)


def issue_ids(out: dict[str, Any]) -> list[str]:
    return [dc.card_id("issue", i) for i in out.get("quality_issues", [])]
