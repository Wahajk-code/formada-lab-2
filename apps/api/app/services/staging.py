"""Read each big shape once (ADR 0040).

A shape's own mapping query runs once; Snowflake keeps its stored result (inside the customer's
account, 24 hours) and everything that would read the shape reads that result instead. Templates
and checks render against the swapped mapping exactly as before, so they need no change.

The id of each stored result is remembered per exact SQL and connection, so the next onboarding
step (mapping checks, dry runs, trial) reads it again instead of paying for the big read again.
A scheduled run never takes a remembered one: it reads fresh.

Anything that goes wrong leaves that shape on its direct mapping: staging only ever makes things
faster, never different.
"""

import asyncio
import time
import uuid
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.core.db import tenant_tx
from app.core.logging import get_logger
from app.domain import staging
from app.domain.templates import Mapping
from app.integrations.warehouse import ConnectionConfig, StagingWarehouse, WarehouseClient
from app.repositories import pipeline as repo

log = get_logger(__name__)


class StageStore(Protocol):
    """Where the ids of stored results are remembered."""

    async def find(self, shape: str, source_key: str) -> str | None: ...

    async def save(
        self, shape: str, source_key: str, query_id: str, rows: int, expires_at: datetime
    ) -> None: ...


class DbStageStore:
    def __init__(self, tenant_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id

    async def find(self, shape: str, source_key: str) -> str | None:
        async with tenant_tx("service", self.tenant_id) as s:
            return await repo.stored_result(s, shape, source_key, datetime.now(UTC))

    async def save(
        self, shape: str, source_key: str, query_id: str, rows: int, expires_at: datetime
    ) -> None:
        async with tenant_tx("service", self.tenant_id) as s:
            await repo.save_stored_result(
                s, self.tenant_id, shape, source_key, query_id, rows, expires_at
            )


def _sqls(template: Any) -> list[str]:
    """Every SQL text of a template: its main query and its driver queries."""
    return [template.sql, *(str(spec["sql"]) for spec in template.drivers.values())]


async def _rows_of(warehouse: Any, conn: ConnectionConfig, query_id: str, tag: str) -> int:
    """Prove the stored result can be read back before anything depends on it."""
    check = await warehouse.query(
        conn,
        f"select count(*) as n from table(result_scan('{query_id}'))",
        {},
        tag,
        120,
        1,
    )
    return int(check.rows[0]["n"]) if check.rows else 0


async def stage_source(
    warehouse: WarehouseClient,
    conn: ConnectionConfig,
    shape: str,
    source: str,
    rules: Any,
    tag: str,
    store: StageStore | None = None,
    reuse: bool = False,
) -> dict[str, Any] | None:
    """One shape behind a stored result: a remembered one when `reuse` allows it, else a new read.
    None when the shape must be read directly (not stageable, switched off, or the read failed)."""
    if (
        not rules.stage_sources
        or shape not in staging.STAGE_SHAPES
        or not staging.is_select(source)
        or not isinstance(warehouse, StagingWarehouse)
    ):
        return None
    started = time.perf_counter()
    text = source.strip().rstrip(";")
    # Without a store there is nothing to remember, so no key is needed.
    key = ""
    if store is not None:
        key = staging.source_key(text, conn.account, conn.user, conn.role, conn.database)
    if store is not None and reuse and rules.stage_reuse_hours > 0:
        try:
            known = await store.find(shape, key)
            if known:
                rows = await _rows_of(warehouse, conn, known, f"{tag}:stage_check:{shape}")
                if rows > 0:
                    seconds = round(time.perf_counter() - started, 1)
                    log.info("stage.reused", shape=shape, query_id=known, rows=rows)
                    return _staged(shape, known, rows, seconds, reused=True)
        except Exception as exc:  # gone or refused: read it again
            log.info("stage.reuse_failed", shape=shape, error=str(exc)[:300])
    try:
        query_id = await warehouse.stage(
            conn, text, f"{tag}:stage:{shape}", rules.stage_timeout_seconds
        )
        rows = await _rows_of(warehouse, conn, query_id, f"{tag}:stage_check:{shape}")
        if rows <= 0:
            raise RuntimeError("the stored result is empty")
    except Exception as exc:  # the shape stays on its direct mapping
        log.warning("stage.failed", shape=shape, error=str(exc)[:300])
        return None
    seconds = round(time.perf_counter() - started, 1)
    log.info("stage.ready", shape=shape, query_id=query_id, rows=rows, seconds=seconds)
    if store is not None and rules.stage_reuse_hours > 0:
        try:
            until = datetime.now(UTC) + timedelta(hours=rules.stage_reuse_hours)
            await store.save(shape, key, query_id, rows, until)
        except Exception as exc:  # not remembering it only costs a later read
            log.warning("stage.not_remembered", shape=shape, error=str(exc)[:300])
    return _staged(shape, query_id, rows, seconds, reused=False)


def _staged(shape: str, query_id: str, rows: int, seconds: float, reused: bool) -> dict[str, Any]:
    return {
        "shape": shape,
        "query_id": query_id,
        "rows": rows,
        "seconds": seconds,
        "reused": reused,
        "sql": staging.result_scan_source(query_id),
    }


async def stage_maps(
    warehouse: WarehouseClient,
    conn: ConnectionConfig,
    maps: dict[str, Mapping],
    templates: Iterable[Any],
    rules: Any,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    store: StageStore | None = None,
    reuse: bool = False,
    also_read: Iterable[str] = (),
) -> tuple[dict[str, Mapping], list[dict[str, Any]]]:
    """(mappings to read through, what was staged). Unchanged mappings when nothing is staged.
    `also_read` names shapes something besides the templates reads once (the health look)."""
    if not isinstance(warehouse, StagingWarehouse):
        return maps, []
    reads: Counter[str] = Counter(also_read)
    for template in templates:
        reads.update(staging.count_reads(_sqls(template), template.aliases))
    shapes = staging.shapes_to_stage(
        reads, {k: v.source for k, v in maps.items()}, bool(rules.stage_sources)
    )
    if not shapes:
        return maps, []
    tag = f"formada:{tenant_id}:{run_id}"
    gate = asyncio.Semaphore(max(1, rules.run_parallel_queries))

    async def one(shape: str) -> dict[str, Any] | None:
        async with gate:
            return await stage_source(
                warehouse, conn, shape, maps[shape].source, rules, tag, store, reuse
            )

    found = [r for r in await asyncio.gather(*(one(s) for s in shapes)) if r is not None]
    if not found:
        return maps, []
    through = dict(maps)
    for r in found:
        through[r["shape"]] = Mapping(r.pop("sql"), maps[r["shape"]].columns)
    return through, found
