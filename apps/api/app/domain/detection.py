"""Deterministic signal detection on weekly metric series (spec: Pipeline step 2).

Per entity: week-over-week change, z-score of the recent level against the trailing window
(13 weeks before it), and threshold breach. Trend kinds only fire on adverse moves (a cost going
up, a revenue going down); a threshold breach fires on its own. Signals below the materiality
floor are dropped. One signal per entity: the strongest kind wins.

The z-score tests the mean of the last `recent_weeks` observations against the trailing window,
with the standard error, and needs most recent points to exceed baseline + 1 sd (ADR 0014). This
catches sustained drift that a single-point z-score misses once the drift enters its own window,
and ignores one-off spikes such as a single late container.
"""

import math
from dataclasses import dataclass, field, replace
from datetime import date
from statistics import median
from typing import Any

from app.domain import data_breaks
from app.domain.card_trust import PERCENT_UNITS
from app.domain.config import RulesConfig

KIND_RANK = {"threshold": 3, "zscore": 2, "wow_change": 1}


@dataclass(frozen=True)
class Point:
    period_start: date
    value: float
    n: int | None = None


@dataclass(frozen=True)
class MetricInfo:
    key: str
    name: str
    unit: str
    higher_is_better: bool
    unit_value: float
    currency: str
    threshold: float | None = None
    # True when one item can fairly be set against the others (a rate, not a size): an empty-shelf
    # rate yes, a stock value no. Set from the measure's library entry, never by customer.
    peers_comparable: bool = False
    # True when a value is what is still open of the orders placed that week (not yet received):
    # it falls as orders arrive, so newer weeks always show more and are never compared with older
    # ones. Old value still open is the problem. Set from the library entry, never by customer.
    open_by_order_week: bool = False
    unpriced: bool = False  # a count with no honest money value (backordered lines)
    persist_weeks: int = 0  # a move must hold this many latest weeks (cover after a delivery)
    stuck_balance: bool = False  # a balance that should clear (quarantine, on hold)
    rolling_weeks: int = 0  # each value is a trailing window of this many weeks (28-day sums)


@dataclass
class SignalDraft:
    metric_key: str
    kind: str
    entity: str
    direction: str
    value: float
    baseline: float
    zscore: float | None
    change_pct: float | None
    est_impact: float
    impact_unit: str
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return f"{self.metric_key}:{self.entity}:{self.direction}"


COUNT_UNITS = frozenset({"lines", "orders", "units", "items", "count"})


def _mean_std(values: list[float]) -> tuple[float, float]:
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1) if len(values) > 1 else 0.0
    return mean, math.sqrt(var)


def week_over_week(current: float, previous: float) -> float | None:
    if previous == 0:
        return None
    return (current - previous) / abs(previous) * 100


def zscore(current: float, trailing: list[float]) -> float | None:
    if len(trailing) < 2:
        return None
    mean, std = _mean_std(trailing)
    if std == 0:
        return None
    return (current - mean) / std


def is_adverse(delta: float, higher_is_better: bool) -> bool:
    return delta < 0 if higher_is_better else delta > 0


def breaches(value: float, threshold: float | None, higher_is_better: bool) -> bool:
    if threshold is None:
        return False
    return value < threshold if higher_is_better else value > threshold


MANAGER_LEVELS = frozenset({"mid", "executive"})  # roles with others below them


def too_small_for(level: str | None, value: float, total: float, rules: RulesConfig) -> bool:
    """A manager or executive is told about an item only when it is a real part of the whole
    (one store's stock out of the company's); smaller items are for the roles below."""
    if level not in MANAGER_LEVELS or total <= 0 or rules.altitude_min_share_pct <= 0:
        return False
    return abs(value) / total * 100 < rules.altitude_min_share_pct


def floor_for(level: str | None, rules: RulesConfig) -> float:
    """The smallest impact worth a card for a role of this level: the floor, times a multiple for
    managers and executives (their time is for bigger problems; the people below see the rest)."""
    multiple = {"executive": rules.executive_impact_multiple, "mid": rules.manager_impact_multiple}
    return rules.min_signal_impact * multiple.get(str(level), 1.0)


def detect_entity(
    metric: MetricInfo,
    entity: str,
    series: list[Point],
    exposure: float,
    drivers: dict[str, Any],
    rules: RulesConfig,
    since: date | None = None,
) -> SignalDraft | None:
    """`since` is the first week after a change in the data: nothing older is compared."""
    points, changed = _clean(series, since, rules)
    needed = (
        rules.recent_weeks + rules.break_min_baseline_points
        if changed
        else rules.min_weeks_of_history
    )
    if len(points) < max(needed, 2):
        return None
    current, previous = points[-1], points[-2]
    recent = points[-rules.recent_weeks :]
    level_start = recent[0].period_start.toordinal()
    window_start = level_start - 7 * rules.trailing_weeks
    trailing = [p.value for p in points if window_start <= p.period_start.toordinal() < level_start]
    if len(trailing) < (rules.break_min_baseline_points if changed else rules.min_baseline_points):
        return None
    baseline, std = _mean_std(trailing)
    if rules.usual_is_median:
        baseline = median(trailing)
    recent_mean = sum(p.value for p in recent) / len(recent)
    delta = recent_mean - baseline
    adverse = is_adverse(delta, metric.higher_is_better)

    # Level shift: z of the recent mean (standard error), confirmed by most recent points.
    level_z = delta / (std / math.sqrt(len(recent))) if std > 0 else None
    sign = 1 if delta > 0 else -1
    exceeding = sum(1 for p in recent if sign * (p.value - baseline) > std)
    point_z = zscore(current.value, trailing)
    wow = week_over_week(current.value, previous.value)

    kinds: list[str] = []
    # Every kind needs news that is bad. The z-score and week-over-week kinds need an adverse
    # move, and week-over-week also a level move of at least 1 sd (filters cadence noise).
    # A limit set from peers (a percentile) is crossed every week by the same few items. That is
    # their normal, not news. A breach counts when the item newly crossed the limit, or when it has
    # clearly got worse than its own usual level. One that has improved but is still past the limit
    # raises nothing: a card must never tell an owner to fix what is getting better (ADR 0041).
    over_now = breaches(current.value, metric.threshold, metric.higher_is_better)
    usual_over = breaches(baseline, metric.threshold, metric.higher_is_better)
    worse_pct = abs(delta) / abs(baseline) * 100 if baseline else (100.0 if delta else 0.0)
    # ... and the worsening must be beyond the item's normal swing, not one noisy week
    beyond_noise = level_z is not None and abs(level_z) >= rules.wow_min_level_z
    # ... and the latest week must still be worse than usual: one that is recovering is not news
    still_worse = is_adverse(current.value - baseline, metric.higher_is_better)
    standing_ok = adverse and worse_pct >= rules.threshold_move_pct and beyond_noise and still_worse
    if over_now and (not usual_over or standing_ok or rules.threshold_move_pct <= 0):
        kinds.append("threshold")
    if (
        adverse
        and level_z is not None
        and abs(level_z) > rules.zscore_threshold
        and exceeding >= rules.recent_exceed_min
    ):
        kinds.append("zscore")
    if (
        adverse
        and metric.rolling_weeks <= 1  # windows that overlap make a weekly jump meaningless
        and wow is not None
        and abs(wow) >= rules.wow_change_threshold_pct
        and is_adverse(current.value - previous.value, metric.higher_is_better)
        and level_z is not None
        and abs(level_z) >= rules.wow_min_level_z
    ):
        kinds.append("wow_change")
    # whatever the kind, an item whose latest week is back at or better than usual has recovered:
    # no card tells an owner to fix what has already come back
    if not kinds or not still_worse:
        return None
    # an item that has come well back from its worst of the last weeks, and is still coming back,
    # is recovering: not news
    if rules.easing_weeks > 1 and len(points) >= rules.easing_weeks:
        gaps = [abs(p.value - baseline) for p in points[-rules.easing_weeks :]]
        worst = max(gaps)
        if (
            worst > 0
            and gaps[-1] < gaps[-2]
            and gaps[-1] <= worst * (1 - rules.easing_back_pct / 100)
        ):
            return None
    # a measure that jumps on one delivery (cover) is news only when the move has held for weeks:
    # every one of them on the bad side of usual (a run-down that builds week by week counts), and
    # the latest one beyond the item's normal swing
    held = points[-metric.persist_weeks :] if metric.persist_weeks else []
    if metric.persist_weeks and (
        len(points) < metric.persist_weeks
        or not all(is_adverse(p.value - baseline, metric.higher_is_better) for p in held)
        or abs(held[-1].value - baseline) <= std
    ):
        return None
    kind = max(kinds, key=KIND_RANK.__getitem__)

    # A season that comes every year is not news: with last year's same weeks to hand, the recent
    # level must also be clearly worse than they were (ADR 0043).
    last_year = _year_ago(points, recent) if rules.yoy_excess_min_pct > 0 else None
    yoy_pct = None
    if last_year:
        yoy_pct = (recent_mean - last_year) / abs(last_year) * 100
        if (-yoy_pct if metric.higher_is_better else yoy_pct) < rules.yoy_excess_min_pct:
            return None

    # Size of the problem: excess over the threshold for a breach, else the move vs baseline.
    # A breach is sized on the recent level when that is past the limit too, so one extreme week
    # does not set the money; a fresh one-week breach is sized on that week.
    gap = delta
    if kind == "threshold" and metric.threshold and not usual_over:
        gap = current.value - metric.threshold
        if breaches(recent_mean, metric.threshold, metric.higher_is_better):
            gap = min(gap, recent_mean - metric.threshold, key=abs)
    # an item that was already past the limit is news only for how much worse it got, so its money
    # is the move against its own usual level, never the whole distance to a limit it never met
    impact = round(abs(gap) * metric.unit_value * max(exposure, 1.0), 2)
    if impact < rules.min_signal_impact:
        return None
    evidence = {
        "metric": metric.name,
        "metric_key": metric.key,
        "signal_kind": kind,
        "unit": metric.unit,
        # Which direction is good, so the card writer never has to guess it from the name.
        "better_when": "higher" if metric.higher_is_better else "lower",
        "entity": entity,
        "current_week": current.period_start.isoformat(),
        "current_value": round(current.value, 2),
        "previous_value": round(previous.value, 2),
        "recent_mean": round(recent_mean, 2),
        "recent_weeks": len(recent),
        "baseline_mean": round(baseline, 2),
        "baseline_weeks": len(trailing),
        "change_vs_baseline": round(delta, 2),
        "change_vs_baseline_pct": round(delta / baseline * 100, 1) if baseline else None,
        "excess_over_threshold": round(gap, 2) if kind == "threshold" and not usual_over else None,
        "breach": ("below" if metric.higher_is_better else "above")
        if kind == "threshold"
        else None,
        "week_over_week_pct": round(wow, 1) if wow is not None else None,
        "zscore": round(level_z, 2) if level_z is not None else None,
        "point_zscore": round(point_z, 2) if point_z is not None else None,
        "threshold": metric.threshold,
        "estimated_impact": impact,
        "impact_unit": metric.currency,
        "exposure": exposure,  # frozen into an initiative when the card is actioned
        "series": [{"week": p.period_start.isoformat(), "value": p.value} for p in points[-14:]],
        "drivers": drivers,
    }
    if last_year:
        evidence["last_year"] = {
            "same_weeks_mean": round(last_year, 2),
            "change_pct": round(yoy_pct, 1) if yoy_pct is not None else None,
        }
    if changed and since is not None:
        evidence["data_change"] = {"date": since.isoformat(), "weeks_since": len(points)}
    return SignalDraft(
        metric_key=metric.key,
        kind=kind,
        entity=entity,
        direction="up" if gap > 0 else "down",
        value=recent_mean,
        baseline=baseline,
        zscore=level_z,
        change_pct=wow,
        est_impact=impact,
        impact_unit=metric.currency,
        evidence=evidence,
    )


def _year_ago(points: list[Point], recent: list[Point]) -> float | None:
    """The mean of the same weeks a year earlier, or None when the history does not reach back."""
    found = []
    for r in recent:
        target = r.period_start.toordinal() - 364
        near = [p.value for p in points if abs(p.period_start.toordinal() - target) <= 3]
        if near:
            found.append(sum(near) / len(near))
    return sum(found) / len(found) if len(found) >= max(1, len(recent) - 1) else None


def _clean(series: list[Point], since: date | None, rules: RulesConfig) -> tuple[list[Point], bool]:
    """The points that may be compared, and whether a data change cut some the window would use."""
    points = sorted(series, key=lambda p: p.period_start)
    if since is None or not points:
        return points, False
    window = rules.trailing_weeks + rules.recent_weeks
    cut = any(p.period_start < since for p in points[-window:])
    return [p for p in points if p.period_start >= since], cut


def _move_pct(series: list[Point], rules: RulesConfig, since: date | None = None) -> float | None:
    """How far the recent level is from the trailing level, in percent (None when unknowable)."""
    points, changed = _clean(series, since, rules)
    needed = (
        rules.recent_weeks + rules.break_min_baseline_points
        if changed
        else rules.min_weeks_of_history
    )
    if len(points) < needed:
        return None
    recent = points[-rules.recent_weeks :]
    start = recent[0].period_start.toordinal()
    trailing = [
        p.value
        for p in points
        if start - 7 * rules.trailing_weeks <= p.period_start.toordinal() < start
    ]
    if len(trailing) < (rules.break_min_baseline_points if changed else rules.min_baseline_points):
        return None
    base = sum(trailing) / len(trailing)
    if base == 0:
        return None
    return (sum(p.value for p in recent) / len(recent) - base) / abs(base) * 100


def _density(points: list[Point]) -> float:
    """Share of the weeks between an item's first and last value that have one."""
    if len(points) < 2:
        return 1.0
    ordered = sorted(p.period_start for p in points)
    return len(points) / ((ordered[-1] - ordered[0]).days // 7 + 1)


def detect_event_entity(
    metric: MetricInfo,
    entity: str,
    series: list[Point],
    exposure: float,
    drivers: dict[str, Any],
    rules: RulesConfig,
    latest_week: date,
) -> SignalDraft | None:
    """An item that has a value only in some weeks (a supplier's orders, an account's reorders).
    Calendar weeks mean nothing for it, so its latest few values are set against the few before
    them. It has to be recent news, and the move has to be clearly bad and clearly larger than the
    spread of the earlier values."""
    points = sorted(series, key=lambda p: p.period_start)
    if len(points) < rules.event_min_observations:
        return None
    if (latest_week - points[-1].period_start).days > 7 * rules.event_fresh_weeks:
        return None
    recent = points[-rules.event_recent_obs :]
    earlier = points[-(rules.event_recent_obs + rules.event_baseline_obs) : -rules.event_recent_obs]
    if len(earlier) < 3:
        return None
    usual = median(p.value for p in earlier)
    # Mostly nothing before is no usual level: a move from nothing to something is not a change.
    if usual == 0:
        return None
    # the spread is the median distance from usual (scaled to a standard deviation), so the first
    # bad value of a move that started a few orders ago does not widen it and hide the move
    std = 1.4826 * median(abs(p.value - usual) for p in earlier)
    recent_mean = sum(p.value for p in recent) / len(recent)
    delta = recent_mean - usual
    if not is_adverse(delta, metric.higher_is_better):
        return None
    # One big order is not a new level: every latest value must clear the bar on its own, and the
    # money is sized on the one closest to usual.
    moves = [p.value - usual for p in recent]
    if not all(is_adverse(m, metric.higher_is_better) for m in moves):
        return None
    least = min(abs(m) for m in moves)
    move_pct = least / abs(usual) * 100
    # The move is judged against the item's own spread (z). The fixed bar under it only keeps a
    # flat item from raising a tiny move. A share in percent moves in points: 99% to 91% is a big
    # drop that is only 8% of 99, so a percent measure's bar is in points, and so is its floor.
    percent = metric.unit.lower() in PERCENT_UNITS
    floor = 1.0 if percent else 0.05 * abs(usual)
    z = least / max(std, floor, 1e-9)
    big_enough = least >= rules.event_move_points if percent else move_pct >= rules.event_move_pct
    if not big_enough or z < rules.zscore_threshold:
        return None
    impact = round(least * metric.unit_value * max(exposure, 1.0), 2)
    if impact < rules.min_signal_impact:
        return None
    current, previous = points[-1], points[-2]
    first_earlier = earlier[0].period_start
    evidence = {
        "metric": metric.name,
        "metric_key": metric.key,
        "signal_kind": "event_shift",
        "unit": metric.unit,
        "better_when": "higher" if metric.higher_is_better else "lower",
        "entity": entity,
        "current_week": current.period_start.isoformat(),
        "current_value": round(current.value, 2),
        "previous_value": round(previous.value, 2),
        "recent_mean": round(recent_mean, 2),
        "recent_weeks": len(recent),
        "baseline_mean": round(usual, 2),
        "baseline_weeks": (earlier[-1].period_start - first_earlier).days // 7 + 1,
        "change_vs_baseline": round(delta, 2),
        "change_vs_baseline_pct": round(delta / usual * 100, 1) if usual else None,
        "excess_over_threshold": None,
        "breach": None,
        "week_over_week_pct": None,
        "zscore": round(z, 2),
        "point_zscore": None,
        "threshold": metric.threshold,
        "estimated_impact": impact,
        "impact_unit": metric.currency,
        "exposure": exposure,
        "series": [{"week": p.period_start.isoformat(), "value": p.value} for p in points[-14:]],
        "drivers": drivers,
        "order_driven": {
            "values_seen": len(points),
            "latest_values_compared": len(recent),
            "earlier_values_used": len(earlier),
            "last_seen": current.period_start.isoformat(),
            # the money is sized on this: the latest value closest to usual, against usual
            "smallest_latest_move": round(least, 2),
        },
    }
    return SignalDraft(
        metric_key=metric.key,
        kind="event_shift",
        entity=entity,
        direction="up" if delta > 0 else "down",
        value=recent_mean,
        baseline=usual,
        zscore=z,
        change_pct=None,
        est_impact=impact,
        impact_unit=metric.currency,
        evidence=evidence,
    )


def standing_outliers(
    metric: MetricInfo,
    series_by_entity: dict[str, list[Point]],
    drivers_by_entity: dict[str, dict[str, Any]],
    exposure_by_entity: dict[str, float],
    rules: RulesConfig,
    since: date | None,
    skip: set[str],
) -> list[SignalDraft]:
    """Items much worse than their peers, week after week. They have not changed against their own
    history, so no change rule fires, yet they are the biggest gap in the network. Only for
    measures where items can be set against each other (a rate, not a size)."""
    if not metric.peers_comparable or rules.outlier_z <= 0:
        return []
    by_week: dict[date, dict[str, float]] = {}
    for entity, pts in series_by_entity.items():
        for p in pts:
            if since is None or p.period_start >= since:
                by_week.setdefault(p.period_start, {})[entity] = p.value
    weeks = sorted(w for w, v in by_week.items() if len(v) >= rules.common_move_min_items)
    if len(weeks) < rules.recent_weeks + 2:
        return []
    recent_weeks = weeks[-rules.recent_weeks :]
    history = weeks[-rules.trailing_weeks - rules.recent_weeks : -rules.recent_weeks] or weeks[:-1]
    worse = 1.0 if not metric.higher_is_better else -1.0

    def level(entity: str) -> float | None:
        values = [by_week[w][entity] for w in recent_weeks if entity in by_week[w]]
        return sum(values) / len(values) if len(values) >= max(1, len(recent_weeks) - 1) else None

    levels = {e: x for e in series_by_entity if (x := level(e)) is not None}
    if len(levels) < rules.common_move_min_items:
        return []
    typical = median(levels.values())
    mad = median(abs(x - typical) for x in levels.values())
    _, sd = _mean_std(list(levels.values()))
    scale = max(1.4826 * mad, 0.5 * sd, 1e-9)
    found: list[SignalDraft] = []
    for entity, x in levels.items():
        gap = worse * (x - typical)
        if entity in skip or gap <= 0 or gap / scale < rules.outlier_z:
            continue
        if (
            typical > 0
            and (x / typical if worse > 0 else typical / max(x, 1e-9)) < rules.outlier_min_ratio
        ):
            continue
        seen = [w for w in history + recent_weeks if entity in by_week[w]]
        past = sum(
            1 for w in seen if worse * (by_week[w][entity] - median(by_week[w].values())) > 0
        )
        if (
            len(seen) < rules.min_baseline_points
            or past / len(seen) * 100 < rules.outlier_persist_pct
        ):
            continue
        impact = round(gap * metric.unit_value * max(exposure_by_entity.get(entity, 1.0), 1.0), 2)
        if impact < rules.min_signal_impact:
            continue
        pts = sorted(series_by_entity[entity], key=lambda p: p.period_start)
        clean = [p for p in pts if since is None or p.period_start >= since]
        before = clean[-rules.trailing_weeks - 1 : -1]
        own_usual = sum(p.value for p in before) / max(len(before), 1)
        current, previous = pts[-1], pts[-2] if len(pts) > 1 else pts[-1]
        evidence = {
            "metric": metric.name,
            "metric_key": metric.key,
            "signal_kind": "outlier",
            "unit": metric.unit,
            "better_when": "higher" if metric.higher_is_better else "lower",
            "entity": entity,
            "current_week": current.period_start.isoformat(),
            "current_value": round(current.value, 2),
            "previous_value": round(previous.value, 2),
            "recent_mean": round(x, 2),
            "recent_weeks": len(recent_weeks),
            "baseline_mean": round(own_usual, 2),
            "baseline_weeks": len(seen),
            "change_vs_baseline": round(x - own_usual, 2),
            "change_vs_baseline_pct": round((x - own_usual) / own_usual * 100, 1)
            if own_usual
            else None,
            "excess_over_threshold": None,
            "breach": None,
            "week_over_week_pct": None,
            "zscore": round(gap / scale, 2),
            "point_zscore": None,
            "threshold": metric.threshold,
            "estimated_impact": impact,
            "impact_unit": metric.currency,
            "exposure": exposure_by_entity.get(entity, 1.0),
            "series": [{"week": p.period_start.isoformat(), "value": p.value} for p in pts[-14:]],
            "drivers": drivers_by_entity.get(entity, {}),
            "peers": {
                "typical_item_level": round(typical, 2),
                "this_item_level": round(x, 2),
                "items_compared": len(levels),
                "weeks_worse_than_typical_pct": round(past / len(seen) * 100),
            },
        }
        found.append(
            SignalDraft(
                metric_key=metric.key,
                kind="outlier",
                entity=entity,
                direction="up" if x > typical else "down",
                value=x,
                baseline=typical,
                zscore=gap / scale,
                change_pct=None,
                est_impact=impact,
                impact_unit=metric.currency,
                evidence=evidence,
            )
        )
    return found


def late_open(
    metric: MetricInfo,
    entity: str,
    series: list[Point],
    exposure: float,
    drivers: dict[str, Any],
    rules: RulesConfig,
    latest_week: date,
    peer_usual: float | None = None,
) -> SignalDraft | None:
    """Value still open from orders placed long ago (a measure of open value per order week). It is
    not a change against a usual level: it is late, or a line nobody closed."""
    cutoff = latest_week.toordinal() - 7 * rules.open_age_weeks
    points = sorted(series, key=lambda p: p.period_start)
    old = [p for p in points if p.period_start.toordinal() <= cutoff and p.value > 0]
    if not old:
        return None
    late = sum(p.value for p in old)
    # the money is the amount still open: it is not a loss, so no rate is applied to it
    impact = round(late, 2)
    if impact < rules.min_signal_impact:
        return None
    newer = sum(p.value for p in points if p.period_start.toordinal() > cutoff)
    current = points[-1]
    # what one order week of this supplier or account usually holds open: a late order is of that
    # size; an old week far above it is more likely a line nobody closed than a late delivery
    positive = [p.value for p in points if p.value > 0]
    usual_week = median(positive) if len(positive) >= 4 else None
    usual_from = "its own order weeks"
    if usual_week is None and peer_usual:  # too few of its own: the typical supplier's
        usual_week, usual_from = peer_usual, "the typical supplier or account"
    biggest = max(old, key=lambda p: p.value)
    scale_x = round(biggest.value / usual_week, 1) if usual_week else None
    evidence = {
        "metric": metric.name,
        "metric_key": metric.key,
        "signal_kind": "late_open",
        "unit": metric.unit,
        "better_when": "higher" if metric.higher_is_better else "lower",
        "entity": entity,
        "current_week": latest_week.isoformat(),
        "current_value": round(late, 2),
        "previous_value": None,
        "recent_mean": None,
        "recent_weeks": None,
        "baseline_mean": None,
        "baseline_weeks": None,
        "change_vs_baseline": None,
        "change_vs_baseline_pct": None,
        "excess_over_threshold": None,
        "breach": None,
        "week_over_week_pct": None,
        "zscore": None,
        "point_zscore": None,
        "threshold": metric.threshold,
        "estimated_impact": impact,
        "impact_unit": metric.currency,
        "exposure": exposure,
        "series": [{"week": p.period_start.isoformat(), "value": p.value} for p in points[-14:]],
        "drivers": drivers,
        "open_too_long": {
            "late_value": round(late, 2),
            "order_weeks_older_than": rules.open_age_weeks,
            "late_order_weeks": len(old),
            "oldest_order_week": old[0].period_start.isoformat(),
            "newest_late_order_week": old[-1].period_start.isoformat(),
            # every late order week, oldest first, with its age: the count and the sum match the
            # headline, so neither the writer nor the second reader works from a partial list
            "late_by_order_week": [
                {
                    "order_week": p.period_start.isoformat(),
                    "age_weeks": (latest_week - p.period_start).days // 7,
                    "open_value": round(p.value, 2),
                }
                for p in old
            ],
            "open_from_newer_orders": round(newer, 2),
            "usual_open_per_order_week": round(usual_week, 2) if usual_week else None,
            "biggest_late_week_x_usual": scale_x,
            "usual_is_from": usual_from if usual_week else None,
            "latest_order_week": current.period_start.isoformat(),
        },
    }
    return SignalDraft(
        metric_key=metric.key,
        kind="late_open",
        entity=entity,
        direction="up" if metric.higher_is_better is False else "down",
        value=late,
        baseline=0.0,
        zscore=None,
        change_pct=None,
        est_impact=impact,
        impact_unit=metric.currency,
        evidence=evidence,
    )


def stuck_balances(
    metric: MetricInfo,
    series_by_entity: dict[str, list[Point]],
    drivers_by_entity: dict[str, dict[str, Any]],
    rules: RulesConfig,
) -> list[SignalDraft]:
    """A balance that should clear (stock in quarantine or on hold) and has stayed for months. It
    is not a change against a usual level, so no change rule tells it well: the size and the age
    are the news. Only items that are a real part of the measure's total."""
    if not metric.stuck_balance or rules.stuck_weeks <= 0:
        return []
    latest = {
        e: max(pts, key=lambda p: p.period_start) for e, pts in series_by_entity.items() if pts
    }
    total = sum(abs(p.value) for p in latest.values())
    found: list[SignalDraft] = []
    for entity, pts in series_by_entity.items():
        points = sorted(pts, key=lambda p: p.period_start)
        current = points[-1]
        if total <= 0 or current.value <= 0 or current.value / total * 100 < rules.stuck_share_pct:
            continue
        held = 0
        for p in reversed(points):
            if p.value < current.value * 0.5:
                break
            held += 1
        if held < rules.stuck_weeks:
            continue
        impact = round(current.value, 2)  # the balance itself, in money: kind balance
        if impact < rules.min_signal_impact:
            continue
        first = points[0]
        start = points[-held]
        evidence = {
            "metric": metric.name,
            "metric_key": metric.key,
            "signal_kind": "stuck",
            "unit": metric.unit,
            "better_when": "higher" if metric.higher_is_better else "lower",
            "entity": entity,
            "current_week": current.period_start.isoformat(),
            "current_value": round(current.value, 2),
            "previous_value": None,
            "recent_mean": None,
            "recent_weeks": None,
            "baseline_mean": None,
            "baseline_weeks": None,
            "change_vs_baseline": None,
            "change_vs_baseline_pct": None,
            "excess_over_threshold": None,
            "breach": None,
            "week_over_week_pct": None,
            "zscore": None,
            "point_zscore": None,
            "threshold": metric.threshold,
            "estimated_impact": impact,
            "impact_unit": metric.currency,
            "exposure": 1.0,
            "series": [
                {"week": p.period_start.isoformat(), "value": p.value} for p in points[-14:]
            ],
            "drivers": drivers_by_entity.get(entity, {}),
            "held_too_long": {
                "amount": round(current.value, 2),
                "weeks_held": held,
                "held_since_week": start.period_start.isoformat(),
                "level_at_start_of_history": round(first.value, 2),
                "start_of_history": first.period_start.isoformat(),
                "share_of_all_pct": round(current.value / total * 100, 1),
            },
        }
        found.append(
            SignalDraft(
                metric_key=metric.key,
                kind="stuck",
                entity=entity,
                direction="up" if not metric.higher_is_better else "down",
                value=current.value,
                baseline=0.0,
                zscore=None,
                change_pct=None,
                est_impact=impact,
                impact_unit=metric.currency,
                evidence=evidence,
            )
        )
    return found


def kept_breaks(
    plain: dict[str, list[tuple[date, float]]],
    breaks: tuple[date, ...] | list[date],
    rules: RulesConfig,
) -> tuple[list[date], dict[date, float]]:
    """(the recorded data changes that still cut the history, the ones that left the typical item's
    level the same, with its after/before ratio). Shared with the related measures."""
    cut, same = [], {}
    for day in breaks:
        ratio = data_breaks.level_unchanged(
            plain, day, rules.break_level_weeks, rules.break_level_same_pct,
            rules.common_move_min_items,
        )  # fmt: skip
        if ratio is None:
            cut.append(day)
        else:
            same[day] = ratio
    return cut, same


def share_past_limit(
    series_by_entity: dict[str, list[Point]], threshold: float, higher_is_better: bool
) -> tuple[float, int]:
    """(the share of items whose usual level, the median of their last 13 weeks, is past the
    limit; how many items were judged). A limit most items are always past is not a limit."""
    usual = [
        median(p.value for p in sorted(pts, key=lambda p: p.period_start)[-13:])
        for pts in series_by_entity.values()
        if pts
    ]
    if not usual:
        return 0.0, 0
    past = sum(1 for u in usual if breaches(u, threshold, higher_is_better))
    return past / len(usual), len(usual)


def detect(
    metric: MetricInfo,
    series_by_entity: dict[str, list[Point]],
    drivers_by_entity: dict[str, dict[str, Any]],
    exposure_by_entity: dict[str, float],
    rules: RulesConfig,
    breaks: tuple[date, ...] | list[date] = (),
) -> list[SignalDraft]:
    """A measure with no honest money value (a count of lines) is judged by its own significance
    rules alone: its signals carry no money (0) and get their place through the room every measure
    has in the list (min_signals_per_metric), never through an amount that is not real."""
    if not metric.unpriced:
        return _detect(
            metric, series_by_entity, drivers_by_entity, exposure_by_entity, rules, breaks
        )
    found = _detect(
        metric, series_by_entity, drivers_by_entity, exposure_by_entity,
        replace(rules, min_signal_impact=0.0), breaks,
    )  # fmt: skip
    counted = metric.unit.lower() in COUNT_UNITS  # a bar in whole units means nothing for weeks
    found = [
        s
        for s in found
        if (not counted or abs(s.value - s.baseline) >= rules.count_min_delta)
        # with no money to weigh it, a finding must stand on a full usual level
        and (s.evidence.get("baseline_weeks") or rules.min_baseline_points)
        >= rules.min_baseline_points
    ]
    for s in found:
        s.est_impact = 0.0
        s.evidence["estimated_impact"] = None
        s.evidence["unpriced"] = True
    return found


def _detect(
    metric: MetricInfo,
    series_by_entity: dict[str, list[Point]],
    drivers_by_entity: dict[str, dict[str, Any]],
    exposure_by_entity: dict[str, float],
    rules: RulesConfig,
    breaks: tuple[date, ...] | list[date] = (),
) -> list[SignalDraft]:
    """`breaks` are the dates the data behind this metric changed (domain/data_breaks). One that
    left the typical item's level the same changed how rows are kept, not the numbers: the weeks
    before it still count, and the evidence says so."""
    plain = {e: [(p.period_start, p.value) for p in pts] for e, pts in series_by_entity.items()}
    latest = max((d for pts in plain.values() for d, _v in pts), default=None)
    if metric.open_by_order_week:
        if latest is None:
            return []
        late = []
        everyone = [p.value for pts in series_by_entity.values() for p in pts if p.value > 0]
        peer_usual = median(everyone) if len(everyone) >= rules.common_move_min_items else None
        for e, pts in series_by_entity.items():
            exposure = exposure_by_entity.get(e, 1.0)
            if s := late_open(
                metric, e, pts, exposure, drivers_by_entity.get(e, {}), rules, latest, peer_usual
            ):
                late.append(s)
        return sorted(late, key=lambda s: s.est_impact, reverse=True)
    # A limit most items are usually past (set from a guess, not their levels) would raise a breach
    # for nearly everyone every week: it is set aside, and every signal says so for the team.
    ignored = None
    if metric.threshold is not None and rules.limit_normal_pct > 0:
        share, judged = share_past_limit(
            series_by_entity, metric.threshold, metric.higher_is_better
        )
        if judged >= rules.common_move_min_items and share * 100 >= rules.limit_normal_pct:
            ignored = {"limit": metric.threshold, "items_usually_past_it_pct": round(share * 100)}
            metric = replace(metric, threshold=None)
    cut, same = kept_breaks(plain, breaks, rules)
    jumps = data_breaks.network_breaks(plain, rules.break_jump_ratio, rules.common_move_min_items)
    since = data_breaks.first_clean_week([*cut, *jumps], latest) if latest else None
    found = []
    for entity, series in series_by_entity.items():
        if latest and len(series) >= 2 and _density(series) * 100 < rules.sparse_density_pct:
            signal = detect_event_entity(
                metric,
                entity,
                series,
                exposure_by_entity.get(entity, 1.0),
                drivers_by_entity.get(entity, {}),
                rules,
                latest,
            )
            if signal:
                found.append(signal)
            continue
        signal = detect_entity(
            metric,
            entity,
            series,
            exposure_by_entity.get(entity, 1.0),
            drivers_by_entity.get(entity, {}),
            rules,
            since,
        )
        if signal:
            found.append(signal)
    found = _outliers_of_common_move(found, series_by_entity, rules, since)
    found = _against_peers(found, series_by_entity, metric.higher_is_better, rules, since)
    stuck = stuck_balances(metric, series_by_entity, drivers_by_entity, rules)
    held = {s.entity for s in stuck}
    found = [s for s in found if s.entity not in held] + stuck  # the age is the story, not a step
    found += standing_outliers(
        metric,
        series_by_entity,
        drivers_by_entity,
        exposure_by_entity,
        rules,
        since,
        {s.entity for s in found},
    )
    spanned = [d for d in same if since is None or d >= since]
    for sig in found:
        first = min((date.fromisoformat(p["week"]) for p in sig.evidence["series"]), default=None)
        day = max((d for d in spanned if first is not None and first < d), default=None)
        if day is not None and "data_change" not in sig.evidence:
            sig.evidence["data_change_checked"] = {
                "date": day.isoformat(),
                "typical_item_after_vs_before": round(same[day], 2),
                "meaning": "rows were recorded differently from this date, but the typical "
                "item's level did not change across it, so the weeks before it are a fair usual",
            }
        if ignored:
            sig.evidence["limit_set_aside"] = ignored
    return sorted(found, key=lambda s: s.est_impact, reverse=True)


def _outliers_of_common_move(
    found: list[SignalDraft],
    series_by_entity: dict[str, list[Point]],
    rules: RulesConfig,
    since: date | None = None,
) -> list[SignalDraft]:
    """When many of a metric's items move together (a season, a stock reload) that is one event for
    the network. Keep the items that moved much more than the typical one, and say so."""
    n = len(series_by_entity)
    if n < rules.common_move_min_items or len(found) / n * 100 < rules.common_move_pct:
        return found
    moves = [m for s in series_by_entity.values() if (m := _move_pct(s, rules, since)) is not None]
    if not moves:
        return found
    typical = sorted(abs(m) for m in moves)[len(moves) // 2]
    kept = []
    for sig in found:
        move = _move_pct(series_by_entity[sig.entity], rules, since)
        if move is not None and abs(move) >= typical * rules.common_move_outlier_x:
            sig.evidence["common_move"] = {
                "items_moving_pct": round(len(found) / n * 100),
                "typical_move_pct": round(typical, 1),
            }
            kept.append(sig)
    return kept


def _against_peers(
    found: list[SignalDraft],
    series_by_entity: dict[str, list[Point]],
    higher_is_better: bool,
    rules: RulesConfig,
    since: date | None,
) -> list[SignalDraft]:
    """Judge each item against what the others did the same weeks. When the typical item moved the
    same bad way (a season, a promotion), an item is news only if it did clearly worse. The typical
    move is told to the card writer either way, when it is a real one. Items that fell to nothing
    do not count towards it."""
    moves = [
        m
        for s in series_by_entity.values()
        if (m := _move_pct(s, rules, since)) is not None and m > -100
    ]
    if len(moves) < rules.common_move_min_items:
        return found
    typical = sorted(moves)[len(moves) // 2]
    # A typical move exists only when most items moved the same way. Orders that come in lumps
    # (wholesale accounts) move every which way: there is no typical item to compare with.
    agreeing = sum(1 for m in moves if (m > 0) == (typical > 0)) / len(moves)
    if agreeing < rules.peer_agreement_min_pct / 100:
        return found
    worse = -1.0 if higher_is_better else 1.0
    kept = []
    for sig in found:
        own = _move_pct(series_by_entity[sig.entity], rules, since)
        if own is not None:
            shared = worse * typical > 0
            if (
                shared
                and rules.peer_excess_min_pct > 0
                and worse * own - worse * typical < rules.peer_excess_min_pct
            ):
                continue
            sig.evidence["peers"] = {
                "this_item_change_pct": round(own),
                "typical_item_change_pct": round(typical),
                "items_compared": len(moves),
            }
        kept.append(sig)
    return kept
