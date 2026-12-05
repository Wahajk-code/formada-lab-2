"""Prompt assembly in the spec's order, stable parts first so the provider can cache the prefix:
system instructions, department playbook, role profile, active feedback rules, then signals."""

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RoleProfile:
    title: str
    department: str | None
    language: str
    decisions_owned: list[str]
    decisions_forbidden: list[str]
    kpi_notes: str | None


@dataclass(frozen=True)
class ActiveRule:
    rule_type: str  # downweight | forbid
    text: str


@dataclass(frozen=True)
class PromptSignal:
    signal_id: str
    metric_key: str
    kind: str
    entity: str
    direction: str
    evidence: dict[str, Any]


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {i}" for i in items) if items else "- (none)"


# Added when a signal carries data_notes: a number code finds hard to believe is checked first.
DATA_NOTES_RULE = (
    "# Signals with data_notes\n"
    "A signal that has data_notes may be a data problem, not a business problem. For that card, "
    "say in the what or so what that the number needs confirming at the source, and make the "
    "first step of now_what that check. Do not recommend a business action as if the number "
    "were certain."
)


# Added when a signal carries data_caveats: limits of the customer's data our team found while
# onboarding them. The numbers on the card still come only from the signal.
CAVEATS_RULE = (
    "# Signals with data_caveats\n"
    "A signal's data_caveats are limits of this customer's data that our team found and decided "
    "about when they were set up. Use one only when it changes how far the reader should trust "
    "THIS card's number, or what they should do first: say it in one short plain clause, where it "
    "matters. Say nothing about a caveat that has no bearing on this card. A caveat is never a new "
    "number to quote: every number on the card still comes from the signal."
)


# Added when a signal carries the facts about its measure (ADR 0042).
FACTS_RULE = (
    "# Reading the evidence (these lines outrank earlier lines)\n"
    "- measure_definition says what one value counts and over which period. Name that period. "
    "A 28-day total is never 'last week'; a value per purchase order is never one order.\n"
    "- better_when says which direction is good. Never present a move in the good direction as "
    "a problem.\n"
    "- baseline_mean is the usual level. data_change means the data was recorded differently "
    "before that date, so the usual covers only the few weeks since. It is NOT a reason to doubt "
    "this week's number: say only that the usual is from the weeks since that date.\n"
    "- data_change_checked means rows were recorded differently from that date, but the typical "
    "item's level did not change across it: the usual level fairly uses the weeks before it. Do "
    "not mention the change.\n"
    "- signal_kind late_open means value is still open from orders placed more than "
    "open_too_long.order_weeks_older_than weeks ago. It is not a change: say how much, from which "
    "order weeks (late_by_order_week; never 'an order' when there are several weeks), keep it "
    "apart from open_from_newer_orders, and say the first step: ask the supplier when it ships, "
    "or close the lines that will never come. The money is the amount still open: say it is "
    "money committed and not yet received, never a loss or a holding cost. A signal with a "
    "data note about an out-of-scale amount is not a late delivery: say so and start with the "
    "check.\n"
    "- signal_kind stuck means an amount (stock in quarantine or on hold) has sat there for "
    "held_too_long.weeks_held weeks. Say how much, since when, and what it was at the start of "
    "the history; the first step is to decide, oldest first, what to release, return or write "
    "off. It is not a change against a usual level.\n"
    "- Say one measure causes or worsens another only when the evidence links them for this "
    "same item (related, explained_by). Otherwise give them side by side, without 'so' or "
    "'because'.\n"
    "- Say 'delay' only when the evidence shows something waiting (backorders, open orders).\n"
    "- money.gap_is_from says which two numbers the money compares. Any 'more than usual' "
    "amount on the card must come from those same two numbers, not from the latest week.\n"
    "- Open orders have no due date in the evidence: never call a supplier late. Say how long "
    "the value has been open (age_weeks) and ask when it will ship.\n"
    "- unpriced means this measure is a count with no money value: give no amount of money on "
    "the card and never invent one. Say how far it is from the typical item and for how long.\n"
    "- money.kind balance means the amount is exact (money still open, counted): say it without "
    "'about' and never call it an estimate.\n"
    "- money.extra_stock_value is the stock above the usual level, in money. Lead with it "
    "(about N CAD more stock than usual), then the holding cost it brings.\n"
    "- Say a number is rising or falling only when the last weeks of series move that way. A step "
    "that then held steady is 'has stayed at', not 'keeps rising'.\n"
    "- A percentage in peers or change_vs_baseline_pct is the change of THIS measure. Never "
    "present it as the change of something else (a share that grew 27% is not items that grew "
    "27%).\n"
    "- limit_set_aside means the alert limit of this measure was not a fair one (most items are "
    "always past it). Never mention that limit or measure anything against it.\n"
    "- last_year says what the same weeks of last year looked like. Say how this year compares "
    "when it changes the meaning (it is worse than the same weeks last year).\n"
    "- order_driven means this item only has a value when it orders. Its numbers compare its "
    "latest orders with the ones before them: say 'latest orders', never 'last week'. Each of the "
    "latest orders moved on its own; the money is sized on the one closest to usual "
    "(order_driven.smallest_latest_move).\n"
    "- signal_kind outlier means this item has been far worse than the typical item (peers) for "
    "weeks. It did not change: say how far it is from the typical item and for how long. Never "
    "say it jumped or fell.\n"
    "- related lists other measures of the same item that moved, with whether each got worse or "
    "better. Use one only if it helps the reader see the cause or the size of the problem.\n"
    "- peers says what the typical other item did over the same weeks. When it moved too, say how "
    "this one compares.\n"
    "- money says how the amount was worked out. Name what kind of money it is in plain words "
    "(margin at risk, cost of holding the stock for a quarter). When money.covers is given, say "
    "it (about 2,190 CAD for a quarter). Never call a holding cost or a margin 'lost sales' or "
    "'revenue'.\n"
    "- also lists other items with the same problem. This one card covers them: say how many and "
    "name up to three.\n"
    "- Mention a data limit only when it changes THIS number."
)


def build_prompt(
    system: str,
    playbook: str,
    profile: RoleProfile,
    rules: list[ActiveRule],
    signals: list[PromptSignal],
    team_context: list[str] | None = None,
) -> Prompt:
    role_section = (
        f"# Role profile\n"
        f"Role: {profile.title}"
        + (f" ({profile.department})" if profile.department else "")
        + f"\nLanguage: {profile.language}\n"
        f"Decisions this role owns:\n{_bullets(profile.decisions_owned)}\n"
        f"Decisions this role cannot make:\n{_bullets(profile.decisions_forbidden)}\n"
        f"KPIs: {profile.kpi_notes or '-'}"
    )
    rules_section = "# Active feedback rules\n" + _bullets(
        [f"[{r.rule_type}] {r.text}" for r in rules]
    )
    signals_section = "# Signals for this run\n" + json.dumps(
        [s.__dict__ for s in signals], ensure_ascii=False, indent=1, default=str
    )
    parts = [
        f"# Department playbook\n{playbook.strip()}",
        role_section,
        rules_section,
    ]
    if team_context:  # decisions our team saved while onboarding this customer
        parts.append("# What our team knows about this customer's data\n" + _bullets(team_context))
    parts.append(signals_section)
    if any(s.evidence.get("measure_definition") for s in signals):
        parts.append(FACTS_RULE)
    if any(s.evidence.get("data_caveats") for s in signals):
        parts.append(CAVEATS_RULE)
    if any(s.evidence.get("data_notes") for s in signals):
        parts.append(DATA_NOTES_RULE)
    return Prompt(system=system.strip(), user="\n\n".join(parts))


REWRITE_LIMIT = 500


def rewrite_block(card: dict[str, str], instruction: str) -> str:
    """What is added to the prompt when the team asks for one card to be written again. The numbers
    come from the signal and never change; only the wording, the angle and the action may."""
    current = "\n".join(f"{k}: {card[k]}" for k in ("title", "what", "so_what", "now_what"))
    return (
        "# Rewrite request\n"
        "Write exactly ONE card, for the one signal above, replacing the card below. "
        "The team asks for this change:\n"
        f"{instruction.strip()}\n\n"
        "Keep every figure exactly as the signal gives it, and keep every rule above. "
        "Only the wording, the angle and the action may change.\n\n"
        f"Current card:\n{current}"
    )
