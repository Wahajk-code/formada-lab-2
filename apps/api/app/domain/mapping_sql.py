# ruff: noqa: E501  (plain-words text)
"""Small mechanical repairs to a mapping's SQL that never change what it means.

A query over a semantic view lists its dimensions and metrics as TABLE.NAME inside the call, but the
SELECT that reads the call must use the bare NAME: Snowflake refuses `select T.NAME from
semantic_view(... T.NAME ...)` with "invalid identifier". The mapper writes the qualified form now and
then, so one mapping fails its check for a reason that has nothing to do with the customer's data.
Rewriting the select list is safe: the same column, spelled the way the warehouse accepts. A name that
two tables share is left alone, because the bare name would be ambiguous.

Pure: no I/O.
"""

import re
from typing import Any

_CALL = re.compile(r"semantic_view\s*\(", re.IGNORECASE)
_PAIR = re.compile(r"\b([A-Za-z_][\w$]*)\.([A-Za-z_][\w$]*)\b")
_SELECT = re.compile(r"\bselect\b", re.IGNORECASE)


def _call_end(sql: str, open_at: int) -> int:
    """The index of the parenthesis that closes the one opened at `open_at`, or -1."""
    depth = 0
    for i in range(open_at, len(sql)):
        if sql[i] == "(":
            depth += 1
        elif sql[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _listed(call_body: str) -> list[tuple[str, str]]:
    """The TABLE.NAME pairs after `dimensions` and `metrics` (the view's own name is before them)."""
    lowered = call_body.lower()
    starts = [i for i in (lowered.find("dimensions"), lowered.find("metrics")) if i >= 0]
    if not starts:
        return []
    return [(t, n) for t, n in _PAIR.findall(call_body[min(starts) :])]


def _bare(m: re.Match[str], qualified: set[tuple[str, str]]) -> str:
    return m.group(2) if (m.group(1).upper(), m.group(2).upper()) in qualified else m.group(0)


def _replace_pairs(listing: str, qualified: set[tuple[str, str]]) -> str:
    return _PAIR.sub(lambda m: _bare(m, qualified), listing)


def unqualify(sql: str) -> str:
    """The same query with TABLE.NAME in the select list over each semantic_view read as NAME."""
    out = sql
    # Work from the last call to the first so earlier offsets stay valid.
    for match in reversed(list(_CALL.finditer(sql))):
        open_at = match.end() - 1
        close = _call_end(sql, open_at)
        if close < 0:
            continue
        pairs = _listed(sql[open_at + 1 : close])
        counts: dict[str, int] = {}
        for _t, name in pairs:
            counts[name.upper()] = counts.get(name.upper(), 0) + 1
        qualified = {(t.upper(), n.upper()) for t, n in pairs if counts[n.upper()] == 1}
        # The select list is the text from the closest SELECT before the call to the FROM before it.
        head = out[: match.start()]
        selects = list(_SELECT.finditer(head))
        from_at = head.lower().rfind("from")
        if not selects or from_at < 0:
            continue
        start = selects[-1].end()
        if start > from_at:
            continue
        listing = head[start:from_at]
        fixed = _replace_pairs(listing, qualified)
        if fixed != listing:
            out = out[:start] + fixed + out[from_at:]
    return out


def normalise(data: dict[str, Any]) -> dict[str, Any]:
    """A copy of a mapping answer with each shape's SQL spelled the way the warehouse accepts."""
    shapes = []
    for a in data.get("archetypes", []):
        sql = str(a.get("source_sql") or "")
        shapes.append({**a, "source_sql": unqualify(sql)} if sql else a)
    return {**data, "archetypes": shapes}
