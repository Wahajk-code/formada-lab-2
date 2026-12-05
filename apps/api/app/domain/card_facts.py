"""The facts a card writer needs to say a number truthfully (ADR 0042). Pure.

Without them the writer guesses: it called a 28-day total "last week", and gave a money amount
without saying what kind of money it is.
"""

import re
from collections.abc import Mapping
from typing import Any

_CAP = re.compile(r"(^|_)cap(_|$)")


def value_cap(schema: Mapping[str, Any], params: Mapping[str, Any]) -> float | None:
    """The most a measure can show, when its template clips values (cover_cap_weeks). A value at the
    cap is "at least this", not a measurement, and must not become a card."""
    merged = {k: v.get("default") for k, v in schema.items() if isinstance(v, Mapping)}
    merged.update(params)
    for key, value in merged.items():
        if _CAP.search(key) and not key.startswith("row") and isinstance(value, int | float):
            return float(value)
    return None


def definition(description: str) -> str:
    """What one value of a measure counts, from its template: the driver note is not for readers."""
    return " ".join(description.split("Driver:")[0].split())


PERIODS = {"week": "for one week", "quarter": "for one quarter"}


def money(
    evidence: dict[str, Any],
    unit_value: float,
    basis: str | None,
    currency: str,
    period: str | None = None,
    carry_quarter: float | None = None,
) -> dict[str, Any] | None:
    """How the card's amount was worked out, in the same numbers the code used. `carry_quarter`
    (the share of stock value a quarter of holding costs) gives the extra stock behind a holding
    cost, which is the number an owner acts on."""
    if evidence.get("unpriced"):
        return None  # a count with no honest money value: the card gives no amount
    gap = evidence.get("excess_over_threshold")
    against = "the limit we set"
    peers = evidence.get("peers") or {}
    if gap is None and evidence.get("signal_kind") == "outlier" and "typical_item_level" in peers:
        # a standing outlier is measured against the typical item, not against its own history
        gap = float(peers["this_item_level"]) - float(peers["typical_item_level"])
        against = "the typical item"
    least = (evidence.get("order_driven") or {}).get("smallest_latest_move")
    if gap is None and least is not None:
        # one big order must not size the money: the latest order closest to usual does
        gap, against = least, "its usual level, from the latest order closest to it"
    aged = evidence.get("open_too_long") or evidence.get("held_too_long") or {}
    if "amount" in aged:  # a stuck balance: the amount is the money, like an open order
        aged = {**aged, "late_value": aged["amount"]}
    if gap is None and "late_value" in aged:
        gap = aged["late_value"]
        against = (
            "nothing held that long"
            if evidence.get("held_too_long")
            else "nothing still open from orders that old"
        )
    gap_from = None
    if gap is None:
        gap, against = evidence.get("change_vs_baseline"), "its usual level"
        if gap is not None and evidence.get("recent_mean") is not None:
            gap_from = (
                f"the average of the last {evidence.get('recent_weeks')} weeks "
                f"({evidence.get('recent_mean')}) against the usual "
                f"({evidence.get('baseline_mean')})"
            )
    if gap is None:
        return None
    out = {
        "estimated_impact": evidence.get("estimated_impact"),
        "currency": currency,
        "gap": abs(round(float(gap), 2)),
        "gap_is_against": against,
        **({"gap_is_from": gap_from} if gap_from else {}),
        "rate_per_unit_of_gap": unit_value,
        "times_at_stake": evidence.get("exposure"),
    }
    if "late_value" in aged:
        # the amount still open is itself the money: not a loss, not a cost, no rate
        out["kind"] = "balance"
        out["rate_per_unit_of_gap"] = 1.0
        out["what_the_rate_means"] = (
            "the amount itself (still open, or held), counted exactly. It is not a loss and not "
            "a holding cost"
        )
    elif basis:
        out["what_the_rate_means"] = basis
    if period in PERIODS and "late_value" not in aged:  # an open amount is a balance, not a flow
        out["covers"] = PERIODS[period]
    impact = evidence.get("estimated_impact")
    holding = period == "quarter" and "late_value" not in aged
    if holding and carry_quarter and isinstance(impact, int | float) and impact > 0:
        out["extra_stock_value"] = round(impact / carry_quarter, -2)
    return out


def facts(
    evidence: dict[str, Any],
    description: str | None,
    unit_value: float,
    basis: str | None,
    currency: str,
    cap: float | None = None,
    period: str | None = None,
    carry_quarter: float | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if cap is not None:
        out["value_cap"] = cap
    if description:
        out["measure_definition"] = definition(description)
    if how := money(evidence, unit_value, basis, currency, period, carry_quarter):
        out["money"] = how
    return out
