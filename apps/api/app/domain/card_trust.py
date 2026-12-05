"""Notes on how far a card's number can be trusted, worked out by code from its own evidence.

A card is only as good as the data under it. Some numbers cannot be real: a delivery time of 275
days, a unit cost four times its usual level overnight, a trend built on three weeks. Those are more
often a data problem (a planned date read as an actual one, a price per case read as per item)
than a business problem. The note goes on the card, so the owner checks the source before acting,
and into the card writer's prompt, so the action it suggests starts with that check.

A note is a code with values, so the app can show it in the owner's language; `format_note` gives
the English sentence the card writer reads. Pure. The limits come from RulesConfig
(note_days_over, note_jump_ratio, note_min_history_weeks).
"""

from typing import Any

from app.domain.config import RulesConfig

PERCENT_UNITS = ("percentage points", "pp", "%", "percent")
SMALL_SHARE = 5.0  # a share this small swings by large ratios without meaning anything
# notes that tell the writer how to read the number, without making it hard to believe
NOT_DOUBT = frozenset({"history", "capped_usual"})

SENTENCES = {
    "days": (
        "{metric} of {value} days is hard to believe. Check that the dates behind it are actual "
        "dates, not planned ones."
    ),
    "weeks": (
        "{metric} of {value} weeks is hard to believe: it means stock that almost never sells. "
        "Check the source, and whether the item is still sold."
    ),
    "percent": "{metric} of {value} is above 100%, which cannot be right. Check the source.",
    "jump_up": (
        "{metric} is {ratio} times its usual level. A change this big is often a data problem "
        "(per case read as per item, rows loaded twice). Confirm it at the source first."
    ),
    "jump_down": (
        "{metric} is about 1/{ratio} of its usual level. A change this big is often a data problem "
        "(per case read as per item, rows loaded twice). Confirm it at the source first."
    ),
    "capped_usual": (
        "{metric} was usually at {value}, the most this measure can show, so its usual level is "
        "not a measurement and the size of the move is unknown. Judge the current level on its own."
    ),
    "open_out_of_scale": (
        "{metric}: {value} is still open from one order week, {ratio} times what this supplier "
        "or account usually has open for an order week ({usual_from}). That is more likely a "
        "line nobody closed, or a data error, than a late delivery. "
        "Check the order lines at the source first."
    ),
    "stopped": (
        "{metric} is at zero after a normal level. An item that stops at once has more often "
        "stopped reporting (a closed channel or location, a mapping change) than collapsed. "
        "Check at the source first."
    ),
    "history": "Based on only {weeks} weeks of history, so 'usual' is not well established.",
    "capped": (
        "{metric} is at {value}, the most this measure can show. The real figure is higher, so it "
        "is not a measurement. Confirm it at the source first."
    ),
}


def format_note(code: str, values: dict[str, Any]) -> str:
    """The English sentence for one note."""
    return SENTENCES[code].format(**values)


def note_codes(evidence: dict[str, Any], rules: RulesConfig) -> list[dict[str, Any]]:
    """What looks off about this number, as [{"code": ..., "values": {...}}]. Empty when nothing."""
    found: list[dict[str, Any]] = []
    metric = str(evidence.get("metric") or "This measure")
    unit = str(evidence.get("unit") or "").lower()
    current = evidence.get("current_value")
    usual = evidence.get("baseline_mean")
    weeks = evidence.get("baseline_weeks")

    if unit == "days" and isinstance(current, int | float) and current > rules.note_days_over:
        found.append({"code": "days", "values": {"metric": metric, "value": f"{current:g}"}})
    if unit == "weeks" and isinstance(current, int | float) and current > rules.note_weeks_over:
        found.append({"code": "weeks", "values": {"metric": metric, "value": f"{current:g}"}})
    if unit in PERCENT_UNITS and isinstance(current, int | float) and abs(current) > 100:
        found.append({"code": "percent", "values": {"metric": metric, "value": f"{current:g}"}})
    cap = evidence.get("value_cap")
    usual_capped = isinstance(cap, int | float) and isinstance(usual, int | float) and usual >= cap
    if usual_capped:
        # a jump from the cap is the cap's doing, not a unit error: say that instead
        found.append({"code": "capped_usual", "values": {"metric": metric, "value": f"{cap:g}"}})
    elif (
        isinstance(current, int | float)
        and isinstance(usual, int | float)
        and usual > 0
        and current > 0
        and not (unit in PERCENT_UNITS and usual < SMALL_SHARE)
    ):
        ratio = current / usual
        prev = evidence.get("previous_value")
        # a unit error shows overnight: a move that built up over weeks (a sell-through) is real
        overnight = (
            not isinstance(prev, int | float)
            or prev <= 0
            or not (1 / rules.note_jump_ratio < current / prev < rules.note_jump_ratio)
        )
        if not overnight:
            pass
        elif ratio >= rules.note_jump_ratio:
            found.append({"code": "jump_up", "values": {"metric": metric, "ratio": f"{ratio:.0f}"}})
        elif ratio <= 1 / rules.note_jump_ratio and not evidence.get("zero_is_real"):
            # (a stock cover that falls towards zero is running out, not a unit error)
            found.append(
                {"code": "jump_down", "values": {"metric": metric, "ratio": f"{1 / ratio:.0f}"}}
            )
    if isinstance(cap, int | float) and isinstance(current, int | float) and current >= cap:
        found.append({"code": "capped", "values": {"metric": metric, "value": f"{current:g}"}})
    aged = evidence.get("open_too_long") or {}
    scale = aged.get("biggest_late_week_x_usual")
    if isinstance(scale, int | float) and scale >= rules.open_scale_x:
        biggest = max(
            (w.get("open_value", 0) for w in aged.get("late_by_order_week") or []), default=None
        )
        found.append(
            {
                "code": "open_out_of_scale",
                "values": {
                    "metric": metric,
                    "value": f"{biggest:,.0f}"
                    if isinstance(biggest, int | float)
                    else "a large amount",
                    "ratio": f"{scale:.0f}",
                    "usual_from": aged.get("usual_is_from") or "its own order weeks",
                },
            }
        )
    if (
        isinstance(current, int | float)
        and current == 0
        and isinstance(usual, int | float)
        and usual > 0
        and unit not in PERCENT_UNITS
        and not evidence.get("zero_is_real")  # stock cover at zero is a stock-out, not a stop
    ):  # an item at zero after a normal level has more often stopped reporting than collapsed
        found.append({"code": "stopped", "values": {"metric": metric}})
    if isinstance(weeks, int | float) and weeks < rules.note_min_history_weeks:
        found.append({"code": "history", "values": {"weeks": f"{weeks:g}"}})
    return found


def doubtful(evidence: dict[str, Any], rules: RulesConfig) -> bool:
    """True when the number itself is hard to believe (not merely based on a short history)."""
    return any(n["code"] not in NOT_DOUBT for n in note_codes(evidence, rules))


def data_notes(evidence: dict[str, Any], rules: RulesConfig) -> list[str]:
    """Plain English sentences saying why this number should be confirmed at the source."""
    return [format_note(n["code"], n["values"]) for n in note_codes(evidence, rules)]
