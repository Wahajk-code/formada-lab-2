"""Signal filtering and ranking per role (spec: Pipeline step 3)."""

from dataclasses import dataclass

from app.domain import card_trust
from app.domain.config import RulesConfig
from app.domain.detection import SignalDraft

# The reason on a signal held back from its owner: our team checks the number at the source.
HELD = "hard to believe: check the data first"


@dataclass(frozen=True)
class RoleFeedbackState:
    suppressed_fingerprints: frozenset[str]  # Not relevant in the window, or forbid rules
    downweighted_metrics: frozenset[str]  # metric keys with an active downweight rule
    open_fingerprints: frozenset[str]  # already an open card for this role


@dataclass(frozen=True)
class Decision:
    signal: SignalDraft
    status: str  # selected | suppressed | dropped
    reason: str | None
    score: float


def select_signals(
    signals: list[SignalDraft],
    weights: dict[str, float],
    state: RoleFeedbackState,
    rules: RulesConfig,
) -> list[Decision]:
    """Suppress, score (impact x weight x downweight), keep the top N; report every decision."""
    decisions: list[Decision] = []
    candidates: list[Decision] = []
    for s in signals:
        weight = weights.get(s.metric_key, 1.0)
        if s.metric_key in state.downweighted_metrics:
            weight *= rules.downweight_factor
        if card_trust.doubtful(s.evidence, rules):
            weight *= rules.note_score_factor  # a likely data problem must not rank first
        score = s.est_impact * weight
        if s.fingerprint in state.suppressed_fingerprints:
            decisions.append(Decision(s, "suppressed", "feedback suppression", score))
        elif s.fingerprint in state.open_fingerprints:
            decisions.append(Decision(s, "suppressed", "open card exists", score))
        elif rules.hold_doubtful and card_trust.doubtful(s.evidence, rules):
            decisions.append(Decision(s, "suppressed", HELD, score))
        else:
            candidates.append(Decision(s, "selected", None, score))
    # equal money (findings with no money value score 0) is broken by the size of the move
    candidates.sort(
        key=lambda d: (d.score, abs(d.signal.change_pct or 0), abs(d.signal.zscore or 0)),
        reverse=True,
    )
    candidates, grouped = _one_card_per_problem(candidates, rules)
    decisions += grouped
    keep = rules.top_signals_per_role
    # Room for every measure first: a small but real problem (backorders at three stores) must
    # not lose to big stock numbers just because money ranks it lower.
    chosen: list[Decision] = []
    per_metric: dict[str, int] = {}
    for d in candidates:
        n = per_metric.get(d.signal.metric_key, 0)
        if n < rules.min_signals_per_metric and len(chosen) < keep:
            chosen.append(d)
            per_metric[d.signal.metric_key] = n + 1
    taken = {id(d) for d in chosen}
    for d in candidates:
        key = d.signal.metric_key
        if id(d) in taken or len(chosen) >= keep:
            continue
        if per_metric.get(key, 0) >= rules.max_signals_per_metric:
            continue  # one measure must not fill the whole list
        chosen.append(d)
        per_metric[key] = per_metric.get(key, 0) + 1
    chosen.sort(key=lambda d: d.score, reverse=True)
    kept = {id(d) for d in chosen}
    decisions += chosen
    decisions += [
        Decision(d.signal, "dropped", "below top N", d.score)
        for d in candidates
        if id(d) not in kept
    ]
    return decisions


def _one_card_per_problem(
    candidates: list[Decision], rules: RulesConfig
) -> tuple[list[Decision], list[Decision]]:
    """Several items of one measure going the same wrong way are one thing to look into. The
    biggest leads and carries the others in its evidence; they raise no card of their own.
    Returns (the candidates that stand, the ones told in another card)."""
    if rules.group_same_problem_min <= 0:
        return candidates, []
    groups: dict[tuple[str, str], list[Decision]] = {}
    for d in candidates:  # already best first
        groups.setdefault((d.signal.metric_key, d.signal.direction), []).append(d)
    folded: list[Decision] = []
    for members in groups.values():
        if len(members) < rules.group_same_problem_min:
            continue
        lead, rest = members[0], members[1:]
        lead.signal.evidence["also"] = [
            {
                "entity": d.signal.entity,
                "recent_mean": round(d.signal.value, 2),
                "usual": round(d.signal.baseline, 2),
                "estimated_impact": d.signal.est_impact,
            }
            for d in rest[:5]
        ]
        lead.signal.evidence["items_with_this_problem"] = len(members)
        folded += [
            Decision(d.signal, "suppressed", f"told in one card with {lead.signal.entity}", d.score)
            for d in rest
        ]
    taken = {id(d.signal) for d in folded}
    return [d for d in candidates if id(d.signal) not in taken], folded


OWNER_CANNOT_ACT = "owner cannot act on it"


def told_below(decisions: list[Decision], covered: dict[str, str]) -> list[Decision]:
    """A manager's finding on an item that a role below already has a card for is the same story:
    the manager sees that card in the roll-up, so the copy is set aside (it would be read twice).
    `covered`: entity -> the title of the role below that has it."""
    out = []
    for d in decisions:
        below = covered.get(d.signal.entity)
        if d.status == "selected" and below:
            out.append(Decision(d.signal, "suppressed", f"told to {below} below", d.score))
        else:
            out.append(d)
    return out
