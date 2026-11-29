"""Standing notes: decisions the team saved once, which every later run of a step is told about.

The Instructions box of a step is for one run. A standing note is for the whole onboarding (or for
one step): "stock rows before March are carried forward, ignore them" is said once and every rerun,
and every later step that reads the data, follows it. The AI is told them as team notes, and the
chat sees them as the team's decisions. They are internal: the client app never reads them.
"""

import uuid
from typing import Any

from sqlalchemy import select

from app.core.db import tenant_tx
from app.core.errors import Invalid, NotFound
from app.models import OnboardingNote
from app.models.onboarding import STEPS

TEXT_MAX = 1000
MAX_ACTIVE = 30  # more than this and the AI is told a wall of text instead of decisions


def _view(n: OnboardingNote) -> dict[str, Any]:
    return {
        "id": str(n.id),
        "step": n.step,
        "text": n.text,
        "source": n.source,
        "by": n.created_by,
        "at": n.created_at.isoformat() if n.created_at else None,
    }


async def list_notes(tenant_id: uuid.UUID) -> dict[str, Any]:
    async with tenant_tx("service", tenant_id) as s:
        rows = (
            await s.scalars(
                select(OnboardingNote)
                .where(OnboardingNote.active)
                .order_by(OnboardingNote.created_at)
            )
        ).all()
    return {"notes": [_view(n) for n in rows]}


async def add_note(
    actor: str, tenant_id: uuid.UUID, text: str, step: str | None, source: str = "manual"
) -> dict[str, Any]:
    text = " ".join(text.split())
    if len(text) < 5:
        raise Invalid("write the decision in a few words")
    if len(text) > TEXT_MAX:
        raise Invalid(f"keep a note under {TEXT_MAX} characters")
    if step is not None and step not in STEPS:
        raise Invalid("unknown step")
    async with tenant_tx("service", tenant_id) as s:
        active = (await s.scalars(select(OnboardingNote).where(OnboardingNote.active))).all()
        if len(active) >= MAX_ACTIVE:
            raise Invalid(f"there are already {MAX_ACTIVE} saved notes: remove one first")
        if any(n.text.lower() == text.lower() and n.step == step for n in active):
            raise Invalid("that note is already saved")
        row = OnboardingNote(
            tenant_id=tenant_id, step=step, text=text, source=source, created_by=actor
        )
        s.add(row)
        await s.flush()
        saved = _view(row)
    return {"note": saved, **await list_notes(tenant_id)}


async def remove_note(actor: str, tenant_id: uuid.UUID, note_id: uuid.UUID) -> dict[str, Any]:
    async with tenant_tx("service", tenant_id) as s:
        row = await s.get(OnboardingNote, note_id)
        if row is None or not row.active:
            raise NotFound("note")
        row.active = False
    return await list_notes(tenant_id)


async def active_for(tenant_id: uuid.UUID, step: str) -> list[str]:
    """The notes a run of `step` follows: its own and the ones for every step, oldest first."""
    async with tenant_tx("service", tenant_id) as s:
        rows = (
            await s.scalars(
                select(OnboardingNote)
                .where(
                    OnboardingNote.active,
                    (OnboardingNote.step == step) | OnboardingNote.step.is_(None),
                )
                .order_by(OnboardingNote.created_at)
            )
        ).all()
    return [n.text for n in rows]
