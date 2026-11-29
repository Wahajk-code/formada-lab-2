"""Run one of the chat's warehouse checks (domain/probes.py) and keep what it found.

The team asks in the chat ("/check unmatched"); code picks the one read-only SELECT from a fixed
list, runs it on the customer's warehouse through the same guarded connection Discovery uses, and
stores the answer on the Discovery proposal. The chat then knows it (the next question can quote
it), and a rerun keeps it. Nothing here asks the AI.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from app.core.db import tenant_tx
from app.core.errors import Conflict, Invalid
from app.core.logging import get_logger
from app.domain import probes
from app.models import OnboardingStep
from app.services import onboarding as svc

log = get_logger(__name__)
KEEP = 20  # checks kept on a proposal


async def run(
    actor: str, tenant_id: uuid.UUID, step_id: uuid.UUID, kind: str, args: dict[str, Any]
) -> dict[str, Any]:
    if svc.lab():
        raise Conflict(
            "this workspace replays saved data and never queries the warehouse: no new check here"
        )
    async with tenant_tx("service", tenant_id) as s:
        row = await s.get(OnboardingStep, step_id)
    if row is None or row.step != "discovery" or not row.output:
        raise Conflict("run Discovery first: a check needs the scan it was raised on")
    profile = (row.input or {}).get("profile") or {}
    conn = await svc._connection(tenant_id)
    try:
        wanted = probes.plan(conn.database, profile, kind, args)
    except ValueError as exc:
        raise Invalid(str(exc)) from exc
    rows = await svc._q(
        svc._warehouse(), conn, wanted.sql, f"probe:{wanted.kind}", 25, timeout_s=300
    )
    found = probes.result(wanted, rows)
    found.update({"by": actor, "at": datetime.now(UTC).isoformat()})
    async with tenant_tx("service", tenant_id) as s:
        row = await s.get(OnboardingStep, step_id)
        assert row is not None
        kept = [*(row.checks or {}).get("probes", []), found][-KEEP:]
        row.checks = {**(row.checks or {}), "probes": kept}
    log.info("onboarding.probe", kind=wanted.kind, rows=len(rows), actor=actor)
    return {**found, "text": probes.as_text(found)}
