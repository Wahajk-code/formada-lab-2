# ruff: noqa: E501  (the plain-words sentences are product copy)
"""What changed between two Discovery scans of the same customer (pure, no I/O).

After a re-run, the first question is "what is different now?": new or gone tables and views,
coverage that moved, issues that appeared or were solved, new measured dates and cross-check
figures. The comparison is made by code on the two answers and the two profiles they were made
from, so it never depends on the AI's wording.
"""

from typing import Any

from app.domain import discovery_cards as dc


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
    oi = {i["title"].strip().lower(): i for i in old.get("quality_issues", [])}
    ni = {i["title"].strip().lower(): i for i in new.get("quality_issues", [])}
    for key, i in ni.items():
        if key not in oi:
            changes["issues"].append(f"New {i.get('severity', '')} issue: {i['title']}.")
        elif oi[key].get("severity") != i.get("severity"):
            changes["issues"].append(
                f"{i['title']}: {oi[key].get('severity')} before, {i.get('severity')} now."
            )
    for key, i in oi.items():
        if key not in ni:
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
    oq = {q["question"].strip().lower() for q in old.get("questions", [])}
    nq = {q["question"].strip().lower(): q for q in new.get("questions", [])}
    for key, q in nq.items():
        if key not in oq:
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
