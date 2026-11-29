"""The team's conversation with the engineering assistant, kept on the server.

The browser still shows the chat instantly from its own copy, but the record lives here: shared by
everyone on the team, there after a refresh or a cleared browser, and kept after going live. "Clear"
and going live only archive a conversation (it is hidden, not deleted). A message is stored as the
browser sent it (role, text, what was attached, the answer's checks), validated for shape and size.
"""

import json
import uuid
from typing import Any

from sqlalchemy import select, update

from app.core.db import tenant_tx
from app.core.errors import Invalid
from app.core.logging import get_logger
from app.models import OnboardingChatTurn

log = get_logger(__name__)
SHOWN = 200  # the newest messages the page loads
MAX_PER_CALL = 30
MAX_TEXT = 20_000
MAX_TURN_BYTES = 40_000


def _clean(turn: dict[str, Any]) -> dict[str, Any]:
    if turn.get("role") not in ("user", "assistant") or not isinstance(turn.get("text"), str):
        raise Invalid("a message needs a role and text")
    if len(turn["text"]) > MAX_TEXT:
        raise Invalid(f"keep a message under {MAX_TEXT} characters")
    kept: dict[str, Any] = {
        k: turn[k]
        for k in ("role", "text", "at", "intent", "cards", "attached", "scope", "check")
        if k in turn
    }
    if len(json.dumps(kept, ensure_ascii=False, default=str)) > MAX_TURN_BYTES:
        raise Invalid("that message is too large to keep")
    return kept


async def list_turns(tenant_id: uuid.UUID) -> dict[str, Any]:
    async with tenant_tx("service", tenant_id) as s:
        rows = (
            await s.scalars(
                select(OnboardingChatTurn)
                .where(~OnboardingChatTurn.archived)
                .order_by(OnboardingChatTurn.seq.desc())
                .limit(SHOWN)
            )
        ).all()
    return {"turns": [r.turn for r in reversed(rows)]}


async def append(actor: str, tenant_id: uuid.UUID, turns: list[dict[str, Any]]) -> dict[str, Any]:
    if len(turns) > MAX_PER_CALL:
        raise Invalid("too many messages at once")
    cleaned = [_clean(t) for t in turns]
    async with tenant_tx("service", tenant_id) as s:
        for t in cleaned:  # in order: the identity column gives them their sequence
            s.add(OnboardingChatTurn(tenant_id=tenant_id, author=actor, turn=t))
            await s.flush()
    return {"saved": len(cleaned)}


async def keep_first(actor: str, tenant_id: uuid.UUID, keep: int) -> dict[str, Any]:
    """The person edited an earlier message: everything after the first `keep` visible messages is
    archived (still on record, no longer shown)."""
    if keep < 0:
        raise Invalid("keep must not be negative")
    async with tenant_tx("service", tenant_id) as s:
        # The window the page shows (the newest SHOWN), so an index means the same message here.
        newest = (
            await s.scalars(
                select(OnboardingChatTurn.id)
                .where(~OnboardingChatTurn.archived)
                .order_by(OnboardingChatTurn.seq.desc())
                .limit(SHOWN)
            )
        ).all()
        drop = list(reversed(newest))[keep:]
        if drop:
            await s.execute(
                update(OnboardingChatTurn)
                .where(OnboardingChatTurn.id.in_(drop))
                .values(archived=True)
            )
    log.info("onboarding.chat_trimmed", archived=len(drop), by=actor)
    return {"archived": len(drop)}


async def archive_all(actor: str, tenant_id: uuid.UUID) -> dict[str, Any]:
    async with tenant_tx("service", tenant_id) as s:
        done = await s.execute(
            update(OnboardingChatTurn).where(~OnboardingChatTurn.archived).values(archived=True)
        )
    return {"archived": int(getattr(done, "rowcount", 0) or 0)}
