# ruff: noqa: E501  (the plain-words messages are product copy)
"""Warehouse checks the chat may run: a short, fixed list of read-only questions.

The chat cannot write SQL. It picks one of these checks, code validates every name against what the
scan found, and code builds the one SELECT. Each answers a question the scan raised and could not
settle on its own:

- unmatched_items: which items sold recently have no row in the stock table, and how much of the
  sales volume they carry.
- top_values: the most common values of one field of a fact (for example what the channels are),
  by volume.

Results hold at most 20 values (item codes, channel names): the same kind of identifiers the scan
already shows. They never hold customer rows. Pure: no I/O.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domain import semantic

LIMIT = 20
KINDS = {
    "unmatched": "unmatched_items",
    "unmatched_items": "unmatched_items",
    "values": "top_values",
    "top_values": "top_values",
}
HELP = (
    "/check unmatched (which sold items have no stock row), or /check values TABLE.FIELD "
    "(the most common values of a field)"
)


@dataclass(frozen=True)
class Fact:
    view: str
    table: str
    measured: Mapping[str, Any]
    dims: Sequence[str]
    items: Sequence[str]
    types: Mapping[str, Any]


@dataclass(frozen=True)
class Plan:
    kind: str
    title: str
    sql: str
    scope: str  # what it looked at, in words


def facts_of(profile: Mapping[str, Any]) -> list[Fact]:
    """Every fact table of the customer's views that code measured (dates and a main measure)."""
    out: list[Fact] = []
    for v in profile.get("semantic_views", []):
        for t in v.get("tables", []):
            m = t.get("measured")
            if m and m.get("last_date") and m.get("measure") and m.get("date_field"):
                out.append(
                    Fact(
                        str(v["view"]), str(t["table"]), m,
                        [str(d["name"]) for d in t.get("dimensions", [])],
                        semantic.item_dims(t),
                        {str(d["name"]): d.get("type") for d in t.get("dimensions", [])},
                    )
                )  # fmt: skip
    return out


def _named(facts: Sequence[Fact], name: str | None) -> Fact | None:
    if not name:
        return None
    short = name.split(".")[-1].upper()
    return next((f for f in facts if f.table.upper() == short), None)


def _since(f: Fact) -> str:
    return semantic._since(f.measured)


def _codes(database: str, f: Fact, dim: str) -> str:
    return semantic.view_codes_sql(
        database, f.view, f.table, dim, str(f.measured["date_field"]),
        str(f.measured["measure"]), _since(f),
    )  # fmt: skip


def _weights(database: str, f: Fact, dim: str) -> str:
    return semantic.view_weights_sql(
        database, f.view, f.table, dim, str(f.measured["date_field"]),
        str(f.measured["measure"]), _since(f),
    )  # fmt: skip


def plan(
    database: str, profile: Mapping[str, Any], kind: str, args: Mapping[str, Any] | None = None
) -> Plan:
    """The check to run, or a ValueError that says in plain words why it cannot run."""
    args = args or {}
    key = KINDS.get(str(kind).lower())
    facts = facts_of(profile)
    if key is None:
        raise ValueError(f"I can run: {HELP}")
    if not facts:
        raise ValueError(
            "the scan measured no fact table of the customer's views, so there is nothing to check"
        )
    if key == "unmatched_items":
        anchor = _named(facts, args.get("anchor")) or next(
            (f for f in facts if semantic.STOCK_FACT.search(f.table) and f.items), None
        )
        if anchor is None:
            raise ValueError("no stock fact with an item field was found in the views")
        others = [f for f in facts if f.table != anchor.table and f.items]
        other = _named(others, args.get("other")) or next(
            iter(sorted(others, key=lambda f: semantic._area_rank(f.table))), None
        )
        if other is None:
            raise ValueError("no other fact with an item field was found to compare with stock")
        a_dim = anchor.items[0]
        fam = semantic._family(anchor.types.get(a_dim))
        o_dim = next(
            (d for d in other.items if semantic._family(other.types.get(d)) == fam),
            None,
        )
        if o_dim is None:
            raise ValueError(
                f"{other.table} has no item field of the same kind as {anchor.table}.{a_dim}"
            )
        sql = (
            f"with a as ({_codes(database, anchor, a_dim)}), b as ({_weights(database, other, o_dim)}) "
            "select b.k as item, b.w as weight, count(*) over () as unmatched_items, "
            "sum(b.w) over () as unmatched_weight, "
            "(select coalesce(sum(w), 0) from b) as total_weight, "
            "(select count(*) from b) as total_items "
            f"from b where not exists (select 1 from a where a.k = b.k) order by b.w desc limit {LIMIT}"
        )
        return Plan(
            "unmatched_items",
            f"Items in {other.table} with no row in {anchor.table}",
            sql,
            f"{other.table}.{o_dim} against {anchor.table}.{a_dim}, last 30 days, by {other.measured['measure']}",
        )
    # top_values
    ref = str(args.get("field") or args.get("fact") or "")
    table, _, field = ref.rpartition(".")
    fact = _named(facts, table or str(args.get("fact") or ""))
    field = field or str(args.get("field") or "")
    if fact is None:
        raise ValueError(
            "name the fact and its field, for example /check values SALES_PLACED.CHANNEL_TYPE"
        )
    dim = next((d for d in fact.dims if d.upper() == field.upper()), None)
    if dim is None:
        raise ValueError(
            f"{fact.table} has no field {field or '(none given)'}; its fields include {', '.join(fact.dims[:8])}"
        )
    if not re.fullmatch(r"[A-Za-z0-9_$]+", dim):
        raise ValueError("that field name cannot be used in a check")
    inner = _weights(database, fact, dim)
    sql = (
        "select k as value, w as weight, count(*) over () as distinct_values, "
        "sum(w) over () as total_weight from "
        f"({inner}) order by w desc limit {LIMIT}"
    )
    return Plan(
        "top_values",
        f"Most common values of {fact.table}.{dim}",
        sql,
        f"{fact.table}.{dim}, last 30 days, by {fact.measured['measure']}",
    )


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def result(p: Plan, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What the check found, as numbers and a plain sentence."""
    if not rows:
        none = "Every item is in stock." if p.kind == "unmatched_items" else "No values found."
        return {"kind": p.kind, "title": p.title, "scope": p.scope, "headline": none, "rows": []}
    first = rows[0]
    total = _num(first.get("total_weight"))
    shown = [
        {
            "value": str(r.get("item") if p.kind == "unmatched_items" else r.get("value")),
            "weight": round(_num(r.get("weight")), 2),
            "share_pct": round(100 * _num(r.get("weight")) / total, 1) if total else None,
        }
        for r in rows
    ]
    if p.kind == "unmatched_items":
        missing = _num(first.get("unmatched_weight"))
        headline = (
            f"{int(_num(first.get('unmatched_items'))):,} of {int(_num(first.get('total_items'))):,} "
            f"items have no stock row; together they carry {round(100 * missing / total, 1) if total else 0}% "
            f"of the volume. The biggest {len(shown)} are listed."
        )
    else:
        headline = (
            f"{int(_num(first.get('distinct_values'))):,} different values; "
            f"the top {len(shown)} carry {round(sum(float(s['share_pct'] or 0) for s in shown), 1)}% of the volume."
        )
    return {"kind": p.kind, "title": p.title, "scope": p.scope, "headline": headline, "rows": shown}


def as_text(res: Mapping[str, Any], limit: int = 12) -> str:
    """The result for a chat message."""
    lines = [f"{res['title']}", f"({res['scope']})", "", str(res["headline"])]
    for r in list(res["rows"])[:limit]:
        share = f" · {r['share_pct']}%" if r.get("share_pct") is not None else ""
        lines.append(f"- {r['value']}: {r['weight']:,.0f}{share}")
    return "\n".join(lines)
