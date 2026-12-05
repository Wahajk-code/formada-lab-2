"""Semantic views as a data source (discovery and mapping).

Some customers keep their business model in a Snowflake semantic view: named dimensions and
metrics over base tables the reading role may not see. A role can still query the view with
`SELECT ... FROM SEMANTIC_VIEW(db.schema.view DIMENSIONS t.d METRICS t.m)`, which is one
read-only SELECT, so a mapping can use it as its source.

Pure: builds the metadata SELECTs, summarises what they return for the agents, and checks that
a mapping only names things the view really has.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
QUALIFIED_VIEW = re.compile(
    r"\bsemantic_view\s*\(\s*([A-Za-z_][\w$]*)\.([A-Za-z_][\w$]*)\.([A-Za-z_][\w$]*)",
    re.IGNORECASE,
)
REF = re.compile(r"\b([A-Za-z_][\w$]*)\.([A-Za-z_][\w$]*)\b")
KEYWORDS = {"dimensions", "metrics", "facts", "where"}

MAX_DIMS_PER_TABLE = 90  # tables that carry metrics (the facts)
MAX_DIMS_LOOKUP = 60  # lookup tables, names only: a hidden field gets guessed and refused
# Fields that identify, name or date a record come first, so a cap never hides a key.
LIKELY_KEY = re.compile(
    r"(^|_)(ID|NAME|NUMBER|SKU|CODE|DATE|STATUS|TYPE|CHANNEL|ETA|LINE|QUANTITY|COST|RATE)($|_)"
)
MAX_TABLES_PER_VIEW = 40


def check_ident(name: str) -> str:
    if not IDENT.match(name):
        raise ValueError(f"unsafe identifier {name!r}")
    return name


def _from(db: str, view: str) -> str:
    return f"{check_ident(db)}.information_schema.{view}"


def views_sql(database: str) -> str:
    return (
        f"select catalog as view_catalog, schema as view_schema, name as view_name, comment "
        f"from {_from(database, 'semantic_views')} order by 2, 3"
    )


def tables_sql(database: str) -> str:
    return (
        "select semantic_view_schema as view_schema, semantic_view_name as view_name, "
        "name as table_name, base_table_schema, base_table_name, comment "
        f"from {_from(database, 'semantic_tables')} order by 1, 2, 3"
    )


def dimensions_sql(database: str) -> str:
    return (
        "select semantic_view_schema as view_schema, semantic_view_name as view_name, "
        "table_name, name, data_type, comment "
        f"from {_from(database, 'semantic_dimensions')} order by 1, 2, 3, 4"
    )


def metrics_sql(database: str) -> str:
    return (
        "select semantic_view_schema as view_schema, semantic_view_name as view_name, "
        "table_name, name, data_type, expression, comment "
        f"from {_from(database, 'semantic_metrics')} order by 1, 2, 3, 4"
    )


def relationships_sql(database: str) -> str:
    return (
        "select semantic_view_schema as view_schema, semantic_view_name as view_name, "
        "table_name, foreign_keys, ref_table_name, ref_keys "
        f"from {_from(database, 'semantic_relationships')} order by 1, 2, 3"
    )


def summarize(
    views: Sequence[Mapping[str, Any]],
    tables: Sequence[Mapping[str, Any]],
    dimensions: Sequence[Mapping[str, Any]],
    metrics: Sequence[Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Each view as a compact, name-only description: tables, dimensions, metrics, links.

    The agents get names, types, comments and metric formulas, never data values. Tables that
    carry metrics come first (they are the fact tables) and long dimension lists are capped.
    """

    def key(r: Mapping[str, Any]) -> tuple[str, str]:
        return str(r["view_schema"]).upper(), str(r["view_name"]).upper()

    out: list[dict[str, Any]] = []
    for v in views:
        vk = key(v)
        per: dict[str, dict[str, Any]] = {}
        for t in tables:
            if key(t) == vk:
                per[str(t["table_name"]).upper()] = {
                    "table": str(t["table_name"]).upper(),
                    "base_table": f"{t.get('base_table_schema')}.{t.get('base_table_name')}",
                    "comment": (t.get("comment") or "")[:160],
                    "dimensions": [],
                    "metrics": [],
                }
        for d in dimensions:
            if key(d) == vk and str(d["table_name"]).upper() in per:
                per[str(d["table_name"]).upper()]["dimensions"].append(
                    {"name": str(d["name"]).upper(), "type": d.get("data_type"),
                     "comment": (d.get("comment") or "")[:100]}
                )  # fmt: skip
        for m in metrics:
            if key(m) == vk and str(m["table_name"]).upper() in per:
                per[str(m["table_name"]).upper()]["metrics"].append(
                    {"name": str(m["name"]).upper(), "type": m.get("data_type"),
                     "expression": (m.get("expression") or "")[:160],
                     "comment": (m.get("comment") or "")[:100]}
                )  # fmt: skip
        shown = sorted(
            (t for t in per.values() if t["dimensions"] or t["metrics"]),
            key=lambda t: (-len(t["metrics"]), t["table"]),
        )
        for t in shown:
            t["dimension_count"] = len(t["dimensions"])
            fact = bool(t["metrics"])
            ranked = sorted(
                t["dimensions"], key=lambda d: (not LIKELY_KEY.search(d["name"]), d["name"])
            )
            t["dimensions"] = [
                d if fact else {"name": d["name"], "type": d["type"]}  # lookups: no comments
                for d in ranked[: MAX_DIMS_PER_TABLE if fact else MAX_DIMS_LOOKUP]
            ]
        links = [
            f"{r['table_name']} ({r['foreign_keys']}) -> {r['ref_table_name']} ({r['ref_keys']})"
            for r in relationships
            if key(r) == vk
        ]
        out.append(
            {
                "view": f"{vk[0]}.{vk[1]}",
                "comment": (v.get("comment") or "")[:300],
                "tables": shown[:MAX_TABLES_PER_VIEW],
                "tables_not_shown": max(0, len(shown) - MAX_TABLES_PER_VIEW),
                "relationships": links[:80],
                "how_to_query": (
                    "select <dimension or metric> as <field>, ... from semantic_view("
                    f"{v['view_catalog']}.{vk[0]}.{vk[1]} dimensions TABLE.DIM, ... "
                    "metrics TABLE.METRIC, ...)"
                ),
            }
        )
    return out


def view_refs(sql: str) -> list[tuple[str, str, str]]:
    """The semantic views a SELECT reads, as (database, schema, name) in upper case."""
    return [tuple(p.upper() for p in m.groups()) for m in QUALIFIED_VIEW.finditer(sql)]  # type: ignore[misc]


def _inner(sql: str) -> list[str]:
    """The text inside each semantic_view( ... ), found by counting parentheses."""
    out: list[str] = []
    for m in re.finditer(r"\bsemantic_view\s*\(", sql, re.IGNORECASE):
        depth, i = 1, m.end()
        while i < len(sql) and depth:
            depth += {"(": 1, ")": -1}.get(sql[i], 0)
            i += 1
        out.append(sql[m.end() : i - 1])
    return out


def strip_views(sql: str) -> str:
    """The SQL without its semantic_view( ... ) calls, so table checks do not read them."""
    for inner in _inner(sql):
        sql = sql.replace(inner, " ")
    return sql


def check_source(
    archetype: str, sql: str, database: str, known: Iterable[Mapping[str, Any]]
) -> list[str]:
    """Errors for a mapping source that reads a semantic view; empty when it is sound.

    Every named view must exist in the database, and every TABLE.NAME after DIMENSIONS,
    METRICS or FACTS must be a table of that view and a dimension or metric it defines.
    """
    errors: list[str] = []
    views = {str(v["view"]).upper(): v for v in known}
    for db, schema, name in view_refs(sql):
        v = views.get(f"{schema}.{name}")
        if db != database.upper():
            errors.append(f"{archetype}: {db}.{schema}.{name} is outside {database}")
        elif v is None:
            errors.append(f"{archetype}: semantic view {schema}.{name} is not in the warehouse")
    if errors:
        return errors
    for inner in _inner(sql):
        head = QUALIFIED_VIEW.match("semantic_view(" + inner)
        if head is None:
            continue
        v = views[f"{head.group(2)}.{head.group(3)}".upper()]
        names: dict[str, set[str]] = {
            t["table"]: {d["name"] for d in t["dimensions"]} | {m["name"] for m in t["metrics"]}
            for t in v["tables"]
        }
        body = inner[head.end() - len("semantic_view(") :]
        for table, col in REF.findall(body):
            if table.lower() in KEYWORDS:
                continue
            t, c = table.upper(), col.upper()
            if t not in names:
                errors.append(f"{archetype}: {t} is not a table of {v['view']}")
            elif c not in names[t] and v["tables"] and not _capped(v, t):
                errors.append(f"{archetype}: {t}.{c} is not a dimension or metric of {v['view']}")
    return errors


def _capped(view: Mapping[str, Any], table: str) -> bool:
    """True when the profile cut this table's dimension list, so an unseen name may still exist."""
    for t in view["tables"]:
        if t["table"] == table:
            return bool(t["dimension_count"] > len(t["dimensions"]))
    return False


# ---------------------------------------------------------------------------------------------
# Measuring a view's fact tables (read-only aggregates through SEMANTIC_VIEW)
# ---------------------------------------------------------------------------------------------

DATE_PREFERRED = re.compile(r"(TRANSACTION|SNAPSHOT|ORDER|SALE|INVOICE|CREATED)", re.IGNORECASE)
KEY_PREFERRED = re.compile(
    r"(^|_)(SKU|ITEM|ID|NAME|NUMBER|CODE|LOCATION|VENDOR|CHANNEL)($|_)", re.I
)
ITEM_LIKE = re.compile(r"^(SKU|ITEM|ITEMID|ITEM_ID|ITEM_NUMBER)$", re.IGNORECASE)
KEY_DIMS_MEASURED = 6
OVERLAP_PROBES = 4


def _is_date(dim: Mapping[str, Any]) -> bool:
    kind = str(dim.get("type") or "").upper()
    return "DATE" in kind or "TIMESTAMP" in kind


def pick_date_dim(table: Mapping[str, Any]) -> str | None:
    """The date field that most likely dates a fact (a transaction or snapshot date)."""
    dates = [str(d["name"]) for d in table["dimensions"] if _is_date(d)]
    preferred = [n for n in dates if DATE_PREFERRED.search(n)]
    pool = preferred or sorted(dates)
    return pool[0] if pool else None


def pick_measure(table: Mapping[str, Any]) -> str | None:
    names = [str(m["name"]) for m in table["metrics"]]
    pool = [n for n in names if "QUANTITY" in n.upper()] or names
    return pool[0] if pool else None


def pick_key_dims(table: Mapping[str, Any], date_dim: str | None) -> list[str]:
    """Up to a few identifying fields to count as filled (item, location, vendor, ids, names)."""
    names = [
        str(d["name"]) for d in table["dimensions"] if not _is_date(d) and d["name"] != date_dim
    ]
    return [n for n in names if KEY_PREFERRED.search(n)][:KEY_DIMS_MEASURED]


def item_dims(table: Mapping[str, Any]) -> list[str]:
    names = [str(d["name"]) for d in table["dimensions"] if ITEM_LIKE.match(str(d["name"]))]
    return sorted(names, key=lambda n: (n.upper() != "SKU", n))


def _ref(table: str, name: str) -> str:
    return f"{check_ident(table)}.{check_ident(name)}"


def view_from(database: str, view: str) -> str:
    schema, _, name = view.partition(".")
    return f"{check_ident(database)}.{check_ident(schema)}.{check_ident(name)}"


def range_sql(database: str, view: str, table: str, date_dim: str, measure: str) -> str:
    """First and last date of a fact and how many distinct dates it has."""
    d = _ref(table, date_dim)
    m = _ref(table, measure)
    return (
        "select min(d) as first_date, max(d) as last_date, count(distinct d) as dates from "
        f"(select {check_ident(date_dim)} as d from semantic_view({view_from(database, view)} "
        f"dimensions {d} metrics {m}))"
    )


def fill_sql(
    database: str, view: str, table: str, date_dim: str, dims: Sequence[str], measure: str,
    since: str,
) -> str:  # fmt: skip
    """Over the recent window: rows (one per combination of the fields) and how many have each
    field filled."""
    check_ident(date_dim)
    cols = ", ".join(f"{check_ident(n)} as k{i}" for i, n in enumerate(dims))
    counts = ", ".join(f"count(k{i}) as f{i}" for i in range(len(dims)))
    fields = ", ".join(_ref(table, n) for n in dims)
    return (
        f"select count(*) as n{', ' + counts if dims else ''} from (select {cols or '1 as k0'} "
        f"from semantic_view({view_from(database, view)} dimensions "
        f"{_ref(table, date_dim)}{', ' + fields if dims else ''} "
        f"metrics {_ref(table, measure)} "
        f"where {_ref(table, date_dim)} >= '{_iso_date(since)}'))"
    )


def measure_sql(
    database: str, view: str, table: str, date_dim: str, dims: Sequence[str], measure: str
) -> str:
    """`range_sql` and `fill_sql` in one read: first and last date, how many dates, and over the
    last 30 days the rows and how many have each field filled. A big sales fact costs a minute or
    two of compile whatever it asks, so this is half the cost of asking twice."""
    check_ident(date_dim)
    cols = "".join(f", {check_ident(n)} as k{i}" for i, n in enumerate(dims))
    fields = "".join(f", {_ref(table, n)}" for n in dims)
    recent = "t.d >= dateadd('day', -30, m.mx)"
    counts = "".join(
        f", count_if({recent} and t.k{i} is not null) as f{i}" for i in range(len(dims))
    )
    return (
        f"with t as (select {check_ident(date_dim)} as d{cols} "
        f"from semantic_view({view_from(database, view)} dimensions "
        f"{_ref(table, date_dim)}{fields} metrics {_ref(table, measure)})), "
        "m as (select max(d) as mx from t) "
        "select min(t.d) as first_date, max(t.d) as last_date, count(distinct t.d) as dates, "
        f"count_if({recent}) as n{counts} from t cross join m"
    )


def _iso_date(value: str) -> str:
    if not re.match(r"^\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"not a date: {value!r}")
    return value[:10]


def summarize_measure(
    rng: Mapping[str, Any], fill: Mapping[str, Any] | None, dims: Sequence[str]
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "first_date": str(rng.get("first_date"))[:10] if rng.get("first_date") else None,
        "last_date": str(rng.get("last_date"))[:10] if rng.get("last_date") else None,
        "dates": int(rng.get("dates") or 0),
    }
    if fill:
        n = int(fill.get("n") or 0)
        out["recent_rows"] = n
        out["recent_key_fill_pct"] = {
            d: round(100 * int(fill.get(f"f{i}") or 0) / n, 1) if n else 0.0
            for i, d in enumerate(dims)
        }
    return out


# A field whose values are a short list of codes (a channel, a location type, a status).
CATEGORY_NAME = re.compile(
    r"(TYPE|STATUS|CHANNEL|KIND|CATEGORY|CLASS|DEPARTMENT|SOURCE|REGION|STATE|CURRENCY|UOM)$",
    re.IGNORECASE,
)
CATEGORY_LIMIT = 12
# The fields a mapping cannot be written without: their codes are listed before any other.
CATEGORY_FIRST = re.compile(r"CHANNEL|LOCATION_?TYPE", re.IGNORECASE)


def category_picks(
    views: Iterable[Mapping[str, Any]], limit: int = CATEGORY_LIMIT
) -> list[dict[str, str]]:
    """The code-list fields of the customers' views worth listing: each with the table that holds it
    and a measure to read it with (its own table's, else the view's first fact). The mapper cannot
    write a rule for `channel` or `location kind` without seeing the codes the customer uses.

    Channel and location-type fields come first, then fields of the fact tables, so a view with
    many wide lookup tables can never push the sales channel out of the list."""
    picks: list[dict[str, str]] = []
    for v in views:
        tables = [t for t in v.get("tables", []) if t.get("dimensions") is not None]
        facts = [t for t in tables if t.get("metrics")]
        if not facts:
            continue
        for t in tables:
            home = t if t.get("metrics") else facts[0]
            measure = pick_measure(home)
            if measure is None:
                continue
            for d in t["dimensions"]:
                name = str(d["name"])
                if (
                    _family(d.get("type")) == "text"
                    and not _is_date(d)
                    and CATEGORY_NAME.search(name)
                ):
                    picks.append(
                        {
                            "view": str(v["view"]),
                            "table": str(t["table"]),
                            "column": name,
                            "measure_table": str(home["table"]),
                            "measure": measure,
                        }
                    )
    facts_of = {
        (str(v["view"]), str(t["table"]))
        for v in views
        for t in v.get("tables", [])
        if t.get("metrics")
    }
    picks.sort(  # stable: the views' own order is kept within each rank
        key=lambda p: (
            not CATEGORY_FIRST.search(p["column"]),
            (p["view"], p["table"]) not in facts_of,
        )
    )
    return picks[:limit]


def view_category_sql(database: str, pick: Mapping[str, str]) -> str:
    """The codes of one field with how much of the measure each carries, biggest first."""
    column, measure = check_ident(pick["column"]), check_ident(pick["measure"])
    dim = _ref(pick["table"], pick["column"])
    met = _ref(pick["measure_table"], pick["measure"])
    return (
        f"select {column}::varchar as value, {measure} as amount "
        f"from semantic_view({view_from(database, pick['view'])} dimensions {dim} metrics {met}) "
        "order by 2 desc nulls last limit 25"
    )


def pick_time_fact(views: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The fact table whose history says most about the data: a stock-like one first, else the one
    with the most measured dates. Returns the pieces of its time query, or None."""
    best: tuple[int, int, dict[str, Any]] | None = None
    for v in views:
        for t in v.get("tables", []):
            if not t.get("metrics") or not t.get("dimensions"):
                continue
            date_dim, measure = pick_date_dim(t), pick_measure(t)
            items = item_dims(t)
            if not date_dim or not measure or not items:
                continue
            entities = [n for n in pick_key_dims(t, date_dim) if not ITEM_LIKE.match(n)][:2]
            stocklike = (
                1
                if re.search(r"INVENTORY|STOCK|ITEM_?LOCATION", str(t["table"]), re.IGNORECASE)
                else 0
            )
            dates = int((t.get("measured") or {}).get("dates") or 0)
            pick = {
                "view": str(v["view"]),
                "table": str(t["table"]),
                "date": date_dim,
                "item": items[0],
                "entities": entities,
                "measure": measure,
            }
            if best is None or (stocklike, dates) > best[:2]:
                best = (stocklike, dates, pick)
    return best[2] if best else None


def time_profile_sql(database: str, pick: Mapping[str, Any], since: str) -> str:
    """Rows per date of a fact, read through its view: one row is one combination of item, entity
    and date, which is what the view returns. Also how many distinct entities each date has."""
    table = str(pick["table"])
    dims = [pick["date"], pick["item"], *pick["entities"]]
    listed = ", ".join(_ref(table, d) for d in dims)
    inner = ", ".join(
        [f"{check_ident(pick['date'])} as d", f"{check_ident(pick['item'])} as it"]
        + [f"{check_ident(e)} as e{i}" for i, e in enumerate(pick["entities"])]
    )
    counts = "".join(f", count(distinct e{i}) as e_{i}" for i in range(len(pick["entities"])))
    return (
        f"select d, count(*) as n_rows{counts} from (select {inner} from semantic_view("
        f"{view_from(database, str(pick['view']))} dimensions {listed} "
        f"metrics {_ref(table, str(pick['measure']))} "
        f"where {_ref(table, str(pick['date']))} >= '{_iso_date(since)}')) group by d order by d"
    )


def view_codes_sql(
    database: str, view: str, table: str, dim: str, date_dim: str, measure: str, since: str
) -> str:  # fmt: skip
    return (
        f"select distinct upper(trim({check_ident(dim)}::varchar)) as k from "
        f"semantic_view({view_from(database, view)} dimensions "
        f"{_ref(table, dim)}, {_ref(table, date_dim)} "
        f"metrics {_ref(table, measure)} "
        f"where {_ref(table, date_dim)} >= '{_iso_date(since)}') where k is not null"
    )


def view_weights_sql(
    database: str, view: str, table: str, dim: str, date_dim: str, measure: str, since: str
) -> str:  # fmt: skip
    """Each code of a fact in the recent window with how much of its main measure it carries
    (absolute, so returns do not cancel sales out)."""
    return (
        f"select upper(trim({check_ident(dim)}::varchar)) as k, "
        f"sum(abs({check_ident(measure)})) as w from "
        f"semantic_view({view_from(database, view)} dimensions "
        f"{_ref(table, dim)}, {_ref(table, date_dim)} "
        f"metrics {_ref(table, measure)} "
        f"where {_ref(table, date_dim)} >= '{_iso_date(since)}') "
        f"where {check_ident(dim)} is not null group by 1"
    )


def table_codes_sql(database: str, schema_table: str, column: str, date_col: str, days: int) -> str:
    schema, _, name = schema_table.partition(".")
    fq = f"{check_ident(database)}.{check_ident(schema)}.{check_ident(name)}"
    col, dcol = check_ident(column), check_ident(date_col)
    return (
        f"select distinct upper(trim({col}::varchar)) as k from {fq} where {col} is not null "
        f"and {dcol} >= dateadd('day', -{int(days)}, (select max({dcol}) from {fq}))"
    )


STOCK_FACT = re.compile(r"(INVENTORY|STOCK)", re.IGNORECASE)
# Which areas to compare with stock first: what a weeks-of-cover or running-out metric needs.
AREA_ORDER = (re.compile(r"SALE|INVOICE", re.I), re.compile(r"PURCHASE|PO_|_PO", re.I),
              re.compile(r"TRANSFER", re.I))  # fmt: skip


def _family(data_type: Any) -> str:
    t = str(data_type or "").upper()
    if any(k in t for k in ("NUMBER", "INT", "DECIMAL", "NUMERIC", "FLOAT", "DOUBLE", "REAL")):
        return "number"
    return "text"


def _dim_type(table: Mapping[str, Any], name: str) -> Any:
    return next((d.get("type") for d in table["dimensions"] if d["name"] == name), None)


def _since(measured: Mapping[str, Any]) -> str:
    from datetime import date, timedelta

    return (date.fromisoformat(str(measured["last_date"])[:10]) - timedelta(days=30)).isoformat()


def _area_rank(table: str) -> int:
    for i, rx in enumerate(AREA_ORDER):
        if rx.search(table):
            return i
    return len(AREA_ORDER)


def overlap_candidates(
    database: str, views: Sequence[Mapping[str, Any]], time_profile: Mapping[str, Any] | None
) -> list[tuple[str, str, str, str]]:
    """The item-code comparisons worth measuring, best first, as (left, right, sql, table).

    Item codes only mean something when columns of the same kind are compared: a number such as
    ITEM (an internal id) never equals a text SKU. So the left side is chosen to be the same kind
    as the right.

    When a view has its own stock fact, that is the anchor: (1) is the customer's raw stock table
    the same items as the view's stock fact, then (2) does the view's stock fact share its item
    codes with each other area of the views (sales first, then purchasing, then transfers). That
    is what a weeks-of-cover metric needs. Without a view stock fact, the raw table is compared
    with each fact of the views instead."""
    facts = [
        (v["view"], t, t["measured"], semantic_items)
        for v in views
        for t in v["tables"]
        if (m := t.get("measured")) and m.get("last_date") and (semantic_items := item_dims(t))
    ]
    raw_cols: list[Mapping[str, Any]] = []
    if time_profile:
        raw_cols = list(time_profile.get("item_columns") or []) or [
            {"name": c, "family": None}
            for c in time_profile.get("entity_columns", [])
            if ITEM_LIKE.match(c)
        ]

    def raw_codes(family: str) -> tuple[str, str] | None:
        col = next((c["name"] for c in raw_cols if c.get("family") in (family, None)), None)
        if col is None or not time_profile:
            return None
        sql = table_codes_sql(database, time_profile["table"], col, time_profile["date_column"], 30)
        return f"{time_profile['table']}.{col}", sql

    def view_codes(view: str, t: Mapping[str, Any], m: Mapping[str, Any], dim: str) -> str:
        return view_codes_sql(database, view, t["table"], dim, m["date_field"], m["measure"],
                              _since(m))  # fmt: skip

    out: list[tuple[str, str, str, str]] = []
    anchor = next((f for f in facts if STOCK_FACT.search(f[1]["table"])), None)
    if anchor is None:
        for view, t, m, items in facts:
            left = raw_codes(_family(_dim_type(t, items[0])))
            if left:
                right = view_codes(view, t, m, items[0])
                out.append((left[0], f"{view}.{t['table']}.{items[0]}",
                            codes_overlap_sql(left[1], right), t["table"]))  # fmt: skip
        return out

    a_view, a_table, a_measured, a_items = anchor
    a_dim = a_items[0]
    family = _family(_dim_type(a_table, a_dim))
    a_label, a_sql = (
        f"{a_view}.{a_table['table']}.{a_dim}",
        view_codes(a_view, a_table, a_measured, a_dim),
    )
    if left := raw_codes(family):
        out.append((left[0], a_label, codes_overlap_sql(left[1], a_sql), a_table["table"]))
    seen = {a_table["table"]}
    others = [f for f in facts if f[1]["table"] not in seen]
    for view, t, m, items in sorted(others, key=lambda f: _area_rank(f[1]["table"])):
        if t["table"] in seen:  # the same fact appears in more than one view: once is enough
            continue
        seen.add(t["table"])
        dim = next((d for d in items if _family(_dim_type(t, d)) == family), None)
        if dim is None:
            continue
        weights = view_weights_sql(database, view, t["table"], dim, m["date_field"],
                                   m["measure"], _since(m))  # fmt: skip
        out.append((a_label, f"{view}.{t['table']}.{dim}",
                    weighted_overlap_sql(a_sql, weights), t["table"]))  # fmt: skip
    return out


def codes_overlap_sql(left: str, right: str) -> str:
    return (
        f"with a as ({left}), b as ({right}) select (select count(*) from a) as left_codes, "
        "(select count(*) from b) as right_codes, "
        "(select count(*) from a join b using (k)) as shared"
    )


def weighted_overlap_sql(left: str, right_weights: str) -> str:
    """Like `codes_overlap_sql`, and also how much of the right side's measure the shared codes
    carry. `right_weights` returns (k, w)."""
    return (
        f"with a as ({left}), b as ({right_weights}) "
        "select (select count(*) from a) as left_codes, "
        "(select count(*) from b) as right_codes, "
        "(select count(*) from a join b using (k)) as shared, "
        "(select coalesce(sum(w), 0) from b) as weight_total, "
        "(select coalesce(sum(b.w), 0) from b join a using (k)) as weight_shared"
    )


def summarize_overlap(
    left: str, right: str, row: Mapping[str, Any], measure: str | None = None
) -> dict[str, Any]:
    right_n, shared = int(row.get("right_codes") or 0), int(row.get("shared") or 0)
    weighted: dict[str, Any] = {}
    if measure and row.get("weight_total"):
        weighted = {
            "measure": measure,
            "weight_pct": round(
                100 * float(row.get("weight_shared") or 0) / float(row["weight_total"]), 1
            ),
        }
    return {
        **weighted,
        "left": left,
        "right": right,
        "left_codes": int(row.get("left_codes") or 0),
        "right_codes": right_n,
        "shared": shared,
        "pct_of_right": round(100 * shared / right_n, 1) if right_n else 0.0,
    }


# ---------------------------------------------------------------------------------------------
# The view's own graph, written by code (never by the AI): every table and every declared link
# ---------------------------------------------------------------------------------------------

LINK = re.compile(
    r"^(\S+) \(\s*\[?\s*([\s\S]*?)\s*\]?\s*\) -> (\S+) \(\s*\[?\s*([\s\S]*?)\s*\]?\s*\)$"
)


def parse_links(links: Iterable[str]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for raw in links:
        m = LINK.match(raw)
        if m:
            clean = [re.sub(r'["\s]+', " ", g).strip() for g in m.groups()]
            out.append({"from": clean[0], "keys": clean[1], "to": clean[2], "ref_keys": clean[3]})
    return out


def graph(view: Mapping[str, Any]) -> dict[str, Any]:
    """Each fact table with the tables it reaches (and the key), plus tables nothing reaches."""
    links = parse_links(view.get("relationships", []))
    tables = [t["table"] for t in view.get("tables", [])]
    facts = [t["table"] for t in view.get("tables", []) if t.get("metrics")]
    reached = {link["to"] for link in links if link["from"] in facts}
    return {
        "view": view["view"],
        "tables": len(tables),
        "links": len(links),
        "facts": [
            {
                "table": f,
                "reaches": [
                    {"table": ln["to"], "via": ln["keys"]} for ln in links if ln["from"] == f
                ],
            }
            for f in facts
        ],
        "unlinked_tables": sorted(t for t in tables if t not in facts and t not in reached),
    }
