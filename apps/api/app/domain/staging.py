"""Read a big shape once per run (ADR 0040). Pure: no I/O.

A metric template reads a customer's shape (sales, wholesale...) through `({{alias}})`. On a
big sales view every such read costs a minute or two of compile plus a full scan, and a run makes
dozens.
Instead the shape's own query runs once; Snowflake keeps its result for 24 hours inside the
customer's account, and every metric reads that stored result with RESULT_SCAN.

These helpers say which shapes are worth that, and build the one SQL fragment that replaces the
mapping. Nothing here talks to a warehouse.
"""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping

# The shapes worth reading once: the two read through the customer's sales view (a minute or two per
# read), and the stock history, which costs about 20 seconds of compile on every query. Purchase
# orders and transfers answer in a few seconds, so they stay as they are.
STAGE_SHAPES: tuple[str, ...] = ("sales_line", "wholesale_order_line", "inventory_snapshot")
MIN_READS = 2  # staging is only worth one more query when two or more would read the shape anyway

_BARE_ALIAS = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")  # {{sl}}, not {{sl.column}}
_QUERY_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def count_reads(sqls: Iterable[str], aliases: Mapping[str, str]) -> Counter[str]:
    """How many times each shape (archetype key) is read by these template SQL texts."""
    reads: Counter[str] = Counter()
    for sql in sqls:
        for alias in _BARE_ALIAS.findall(sql):
            if alias in aliases:
                reads[aliases[alias]] += 1
    return reads


def is_select(source: str) -> bool:
    """A mapping can also be a bare table name; only a SELECT or WITH can be staged."""
    return source.lstrip().lower().startswith(("select", "with"))


def shapes_to_stage(
    reads: Mapping[str, int],
    sources: Mapping[str, str],
    enabled: bool,
    stageable: Iterable[str] = STAGE_SHAPES,
    min_reads: int = MIN_READS,
) -> list[str]:
    """The shapes to read once: stageable, mapped as a SELECT, and read often enough this run."""
    if not enabled:
        return []
    return [
        shape
        for shape in stageable
        if reads.get(shape, 0) >= min_reads and shape in sources and is_select(sources[shape])
    ]


def source_key(source: str, *identity: str) -> str:
    """What a stored result was made from: the exact SQL (layout aside) on one connection. A changed
    mapping, account or user gives another key, so an old result is never used for it."""
    text = " ".join(source.split()).rstrip(";")
    return hashlib.sha256("\x1f".join([text, *identity]).encode()).hexdigest()


def result_scan_source(query_id: str) -> str:
    """The SELECT that reads a stored result: it takes the place of the shape's mapping."""
    if not _QUERY_ID.match(query_id):
        raise ValueError(f"not a query id: {query_id!r}")
    return f"select * from table(result_scan('{query_id}'))"
