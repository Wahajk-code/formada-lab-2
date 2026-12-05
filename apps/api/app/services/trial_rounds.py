"""Trial rounds: more cards for our reviewer while a workspace is in its trial (ADR 0052).

A round is a run of type `trial`. Instead of reading the warehouse, its first step copies the saved
numbers of the latest full run and cuts them back to an earlier week (`run.as_of`), as that week's
run would have seen them. Detection, the writer, the second reader and the number check then run as
in any run. Findings the reviewer already judged are not raised again, so each round brings new
ones. No warehouse credits; the AI calls cost what a weekly run's do.
"""

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select, update

from app.core.db import tenant_tx
from app.core.logging import get_logger
from app.models import MetricSnapshot, Run
from app.repositories import org as org_repo
from app.services.runs import step

log = get_logger(__name__)
SOURCE_TYPES = ("weekly", "manual")


def next_week(period_end: date, used: set[date], weeks_back: int) -> date | None:
    """The newest earlier week not written yet: period_end minus 1, 2, ... weeks."""
    for k in range(1, weeks_back + 1):
        week = period_end - timedelta(weeks=k)
        if week not in used:
            return week
    return None


async def prepare(tenant_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any]:
    """The first step of a trial round: pick the week and copy the saved numbers."""
    async with step(tenant_id, run_id, None, "trial_prepare") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            rules = await org_repo.rules(s)
            source = await s.scalar(
                select(Run)
                .where(
                    Run.type.in_(SOURCE_TYPES),
                    Run.status.in_(("succeeded", "partial")),
                    Run.id.in_(select(MetricSnapshot.run_id)),
                )
                .order_by(Run.started_at.desc())
                .limit(1)
            )
            if source is None:
                outcome.update(status="skipped", reason="no full run to take the numbers from")
                return outcome
            used = set(
                (
                    await s.scalars(
                        select(Run.as_of).where(
                            Run.type == "trial",
                            Run.id != run_id,
                            Run.as_of.is_not(None),
                            Run.status != "failed",
                        )
                    )
                ).all()
            )
            week = next_week(source.period_end, {d for d in used if d}, rules.trial_weeks_back)
            if week is None:
                outcome.update(
                    status="skipped",
                    reason=f"every one of the last {rules.trial_weeks_back} weeks has had its "
                    "round: start a fresh run for new numbers",
                )
                return outcome
            snaps = (
                await s.scalars(select(MetricSnapshot).where(MetricSnapshot.run_id == source.id))
            ).all()
            for snap in snaps:
                s.add(
                    MetricSnapshot(
                        tenant_id=tenant_id,
                        run_id=run_id,
                        metric_id=snap.metric_id,
                        period_end=week,
                        value=snap.value,
                        series=snap.series,
                        breakdown=snap.breakdown,
                        sql_text=snap.sql_text,
                        row_count=snap.row_count,
                        query_seconds=0,
                    )
                )
            await s.execute(update(Run).where(Run.id == run_id).values(as_of=week, period_end=week))
        log.info("trial.round", week=week.isoformat(), source=str(source.id), metrics=len(snaps))
        outcome.update(week=week.isoformat(), source_run=str(source.id), snapshots=len(snaps))
    return outcome
