"""Which standard shape each metric template reads (from catalog/metric_library).

The metrics step uses it to put a role's relevant measures first: a buyer's list starts with the
measures on purchase orders, not on wholesale accounts. Read once; the catalog does not change
while the API runs.
"""

from functools import lru_cache
from pathlib import Path

import yaml

from app.core.settings import get_settings


@lru_cache(maxsize=1)
def template_explained_by() -> dict[str, tuple[str, ...]]:
    """Template -> the templates of the measures that can explain its move (stock by sales)."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: dict[str, tuple[str, ...]] = {}
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("explained_by"):
                found.setdefault(str(m["template"]), tuple(str(x) for x in m["explained_by"]))
    return found


@lru_cache(maxsize=1)
def template_money_period() -> dict[str, str]:
    """Template -> what its money covers: one week of margin, or a quarter of holding cost."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: dict[str, str] = {}
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("money_period"):
                found.setdefault(str(m["template"]), str(m["money_period"]))
    return found


@lru_cache(maxsize=1)
def template_peers_comparable() -> frozenset[str]:
    """Templates whose items can fairly be set against each other (a rate, not a size)."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: set[str] = set()
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("peers_comparable"):
                found.add(str(m["template"]))
    return frozenset(found)


@lru_cache(maxsize=1)
def template_open_by_order_week() -> frozenset[str]:
    """Templates whose value is what is still open of each order week (falls as orders arrive)."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: set[str] = set()
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("open_by_order_week"):
                found.add(str(m["template"]))
    return frozenset(found)


@lru_cache(maxsize=1)
def template_acts_through() -> dict[str, list[str]]:
    """Template -> words of the decisions that can act on it (an owner must own one such decision).
    A template with no entry can be owned by any role of its area."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: dict[str, list[str]] = {}
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("acts_through"):
                found.setdefault(str(m["template"]), [str(w).lower() for w in m["acts_through"]])
    return found


@lru_cache(maxsize=1)
def template_shapes() -> dict[str, str]:
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: dict[str, str] = {}
    for f in sorted(root.glob("*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        for m in doc.get("metrics", []):
            if m.get("template"):
                found.setdefault(str(m["template"]), str(doc["archetype"]))
    return found


@lru_cache(maxsize=1)
def template_unpriced() -> frozenset[str]:
    """Templates whose value is a count with no honest money value: judged without money."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: set[str] = set()
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("unpriced"):
                found.add(str(m["template"]))
    return frozenset(found)


@lru_cache(maxsize=1)
def template_persist_weeks() -> dict[str, int]:
    """Template -> how many latest weeks a move must hold (a measure that jumps on a delivery)."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: dict[str, int] = {}
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("persist_weeks"):
                found.setdefault(str(m["template"]), int(m["persist_weeks"]))
    return found


@lru_cache(maxsize=1)
def template_zero_is_real() -> frozenset[str]:
    """Templates where zero is a real reading (a stock-out), not an item that stopped reporting."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: set[str] = set()
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("zero_is_real"):
                found.add(str(m["template"]))
    return frozenset(found)


@lru_cache(maxsize=1)
def template_stuck_balance() -> frozenset[str]:
    """Templates whose value is a balance that should clear (quarantine, on hold)."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: set[str] = set()
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("stuck_balance"):
                found.add(str(m["template"]))
    return frozenset(found)


@lru_cache(maxsize=1)
def template_rolling_weeks() -> dict[str, int]:
    """Template -> the trailing window each value covers, in weeks (a 28-day sum is 4)."""
    root = Path(get_settings().catalog_dir) / "metric_library"
    found: dict[str, int] = {}
    for f in sorted(root.glob("*.yaml")):
        for m in yaml.safe_load(f.read_text(encoding="utf-8")).get("metrics", []):
            if m.get("template") and m.get("rolling_weeks"):
                found.setdefault(str(m["template"]), int(m["rolling_weeks"]))
    return found
