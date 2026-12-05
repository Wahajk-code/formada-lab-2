"""The second reader of every card (ADR 0042). Pure: what it is given and what its answer does."""

from typing import Any

from app.domain.prompting import RoleProfile

SEND, FIX, BLOCK = "send", "fix", "block"
UNCHECKED = "unchecked"  # the second reader could not answer: never silently a pass


def payload(
    profile: RoleProfile, cards: list[dict[str, Any]], evidence: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    return {
        "role": profile.title,
        "decisions_owned": profile.decisions_owned,
        "cards": [
            {
                "signal_id": c["signal_id"],
                "card": {k: c[k] for k in ("title", "what", "so_what", "now_what")},
                "evidence": {
                    k: v for k, v in evidence.get(c["signal_id"], {}).items() if k != "source"
                },
            }
            for c in cards
        ],
    }


def to_rewrite(verdicts: dict[str, tuple[str, str]]) -> list[str]:
    """The cards the checker did not pass, in the order it answered."""
    return [sid for sid, (verdict, _why) in verdicts.items() if verdict not in (SEND, UNCHECKED)]


def rewrite_block(cards: list[dict[str, Any]], verdicts: dict[str, tuple[str, str]]) -> str:
    lines = [
        "# Corrections",
        "A second reader checked your cards. Write again ONLY the cards listed here, one per "
        "signal, fixing the problem named. Keep every rule above. If a card cannot be made true "
        "from the evidence, leave it out.",
    ]
    for c in cards:
        verdict, why = verdicts[c["signal_id"]]
        lines.append(
            f"- signal_id {c['signal_id']} ({verdict}): {why}\n"
            f"  your card: {c['title']} | {c['what']} | {c['so_what']} | {c['now_what']}"
        )
    return "\n".join(lines)


def settle(
    original: list[dict[str, Any]],
    rewritten: list[dict[str, Any]],
    first: dict[str, tuple[str, str]],
    second: dict[str, tuple[str, str]],
    strict: bool = False,
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], str]]]:
    """(cards to keep, cards dropped with why). A passed card stays as written. A rewritten one
    stays unless the checker still blocks it, or, when `strict`, still does not pass it. A card
    the writer would not write again is dropped."""
    again = {c["signal_id"]: c for c in rewritten}
    keep: list[dict[str, Any]] = []
    dropped: list[tuple[dict[str, Any], str]] = []
    for card in original:
        sid = card["signal_id"]
        verdict, why = first.get(sid, (SEND, ""))
        if verdict == SEND:
            keep.append(card)
            continue
        if verdict == UNCHECKED:  # no card reaches an owner unread
            dropped.append((card, f"not checked: {why}"))
            continue
        new = again.get(sid)
        if new is None:
            dropped.append((card, f"checker: {why}"))
            continue
        verdict2, why2 = second.get(sid, (SEND, ""))
        if verdict2 == BLOCK or (strict and verdict2 != SEND):
            dropped.append((new, f"checker, after a rewrite: {why2}"))
        else:
            keep.append(new)
    return keep, dropped
