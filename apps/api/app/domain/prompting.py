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
