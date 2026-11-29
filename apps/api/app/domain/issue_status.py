"""A decision on each data issue of the guide, so a High issue is never just left standing.

The AI lists issues. The team decides what to do about each one: it is still open, the client
answered it, the team accepts the risk, or it was fixed. A High issue that is still open blocks
approving Discovery (the team can still approve with a written reason, which is audited).

The decisions live in the guide's own answer (`issue_status`, by card id), so they travel with every
edited copy of the proposal. A full rerun is a fresh analysis, so it starts with every issue open.

Pure: no I/O.
"""

from typing import Any

from app.domain import discovery_cards as dc

OPEN, ANSWERED, ACCEPTED, FIXED = "open", "answered", "accepted_risk", "fixed"
STATUSES = (OPEN, ANSWERED, ACCEPTED, FIXED)
WORDS = {
    OPEN: "Open",
    ANSWERED: "Answered by the client",
    ACCEPTED: "Risk accepted",
    FIXED: "Fixed",
}
NOTE_MAX = 500


def issue_id(issue: dict[str, Any]) -> str:
    return dc.card_id("issue", issue)


def status_of(out: dict[str, Any], issue: dict[str, Any]) -> dict[str, Any]:
    found = (out.get("issue_status") or {}).get(issue_id(issue)) or {}
    return {
        "status": found.get("status", OPEN),
        **{k: v for k, v in found.items() if k != "status"},
    }


def set_status(
    out: dict[str, Any], cid: str, status: str, note: str, by: str, at: str
) -> dict[str, Any]:
    """A copy of the answer with one issue's decision recorded. Accepting a risk needs a reason."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    ids = {issue_id(i) for i in out.get("quality_issues", [])}
    if cid not in ids:
        raise ValueError("that issue is not in the guide")
    note = " ".join(note.split())[:NOTE_MAX]
    if status == ACCEPTED and len(note) < 5:
        raise ValueError("say why the risk is accepted (a few words)")
    new = {**out, "issue_status": {**(out.get("issue_status") or {})}}
    if status == OPEN:
        new["issue_status"].pop(cid, None)
    else:
        new["issue_status"][cid] = {"status": status, "note": note, "by": by, "at": at}
    return new


def undecided_high(out: dict[str, Any]) -> list[dict[str, Any]]:
    """The High issues that still have no decision."""
    return [
        i
        for i in out.get("quality_issues", [])
        if i.get("severity") == "high" and status_of(out, i)["status"] == OPEN
    ]


def summary(out: dict[str, Any]) -> dict[str, int]:
    counts = dict.fromkeys(STATUSES, 0)
    for i in out.get("quality_issues", []):
        counts[status_of(out, i)["status"]] += 1
    return counts
