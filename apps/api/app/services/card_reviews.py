"""Our reviewer's verdicts on trial cards, and the lessons each workspace takes from them
(ADR 0052; the rules are in domain/card_review).

Staff work through the console on the service connection, one workspace at a time. A verdict is
stored with a copy of the card, so the review stays readable (and usable for training) after the
card itself expires or is written again.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.db import tenant_tx
from app.core.errors import Invalid, NotFound
from app.core.logging import get_logger
from app.domain import card_review as cr
from app.domain import feedback as fb_rules
from app.models import AuditLog, CardReview, FeedbackRule, InsightCard, Metric, RoleNode, Run
from app.repositories import org as org_repo

log = get_logger(__name__)


def _reviewed(r: CardReview) -> cr.Reviewed:
    return cr.Reviewed(
        role_node_id=r.role_node_id,
        metric_key=r.metric_key,
        signal_kind=r.signal_kind,
        verdict=r.verdict,
        reasons=tuple(r.reasons or ()),
        note=r.note,
        title=str((r.card or {}).get("title", "")),
        at=r.updated_at or r.created_at,
        run_id=r.run_id,
    )


async def review_card(
    actor: str,
    tenant_id: uuid.UUID,
    card_id: uuid.UUID,
    verdict: str,
    reasons: list[str] | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Store (or replace) the reviewer's verdict on one card. Not relevant and cannot act also
    propose a rule for Rule review, as trial ratings always did."""
    reasons = list(dict.fromkeys(reasons or []))
    if error := cr.check_review(verdict, reasons, note):
        raise Invalid(error)
    note = (note or "").strip() or None
    async with tenant_tx("service", tenant_id) as s:
        card = await s.get(InsightCard, card_id)
        if card is None:
            raise NotFound("card")
        ev = card.evidence or {}
        values = {
            "tenant_id": tenant_id,
            "card_id": card.id,
            "run_id": card.run_id,
            "role_node_id": card.role_node_id,
            "metric_key": str(ev.get("metric_key") or "")[:80] or None,
            "signal_kind": str(ev.get("signal_kind") or "")[:20] or None,
            "entity": str(ev.get("entity") or "")[:200] or None,
            "fingerprint": card.fingerprint,
            "verdict": verdict,
            "reasons": reasons,
            "note": note,
            "card": cr.card_copy(card),
            "reviewer": actor,
        }
        stmt = insert(CardReview).values(**values)
        await s.execute(
            stmt.on_conflict_do_update(
                index_elements=["card_id"],
                set_={
                    **{k: stmt.excluded[k] for k in ("verdict", "reasons", "note", "card")},
                    "reviewer": actor,
                    "updated_at": datetime.now(UTC),
                },
            )
        )
        rule_id = await _propose_rule(s, tenant_id, card, verdict, reasons, note)
        s.add(
            AuditLog(
                tenant_id=tenant_id, actor=actor, action=f"trial.review.{verdict}",
                object_type="insight_card", object_id=str(card.id),
                detail={"reasons": reasons, "note": (note or "")[:500],
                        "rule_id": str(rule_id) if rule_id else None},
            )
        )  # fmt: skip
    log.info("trial.reviewed", card=str(card_id), verdict=verdict, reasons=reasons)
    message = {
        "actionable": "Noted as actionable.",
        "rewrite": "Noted: right finding, needs rewording. Rewrite it here, or the writer learns.",
        "not_relevant": "Noted as not relevant. The same finding will not come back for a while.",
        "impossible": "Noted as something this role cannot act on.",
        "wrong": "Noted as wrong. A wrong number is usually a mapping or data problem: check it.",
    }[verdict]
    if rule_id:
        message += " A rule is proposed: accept it in Rule review."
    return {
        "status": "ok",
        "verdict": verdict,
        "rule_id": str(rule_id) if rule_id else None,
        "message": message,
    }


async def _propose_rule(
    s: Any,
    tenant_id: uuid.UUID,
    card: InsightCard,
    verdict: str,
    reasons: list[str],
    note: str | None,
) -> uuid.UUID | None:
    """The rule a verdict proposes (domain/feedback.trial_rating_rule), or None. A not relevant
    that only says the owner already knows, or that it is a data problem, proposes nothing."""
    if verdict == "not_relevant" and reasons and set(reasons) <= {"already_known", "data_problem"}:
        return None
    key = (card.evidence or {}).get("metric_key")
    metric_id = await s.scalar(select(Metric.id).where(Metric.key == key)) if key else None
    role = await s.get(RoleNode, card.role_node_id)
    existing = [
        fb_rules.ExistingRule(
            r.role_node_id, r.rule_type, r.metric_id, r.fingerprint, r.status,
            frozenset(r.source_feedback_ids or []),
        )
        for r in await s.scalars(select(FeedbackRule))
    ]  # fmt: skip
    why = "; ".join([*(cr.REASONS[c] for c in reasons), *([note] if note else [])])
    proposal = fb_rules.trial_rating_rule(
        cr.RATING_OF[verdict],
        why,
        role_node_id=card.role_node_id,
        role_title=role.title if role else "this role",
        metric_id=metric_id,
        metric_name=str((card.evidence or {}).get("metric", "")),
        fingerprint=card.fingerprint,
        existing=existing,
    )
    if proposal is None:
        return None
    rule = FeedbackRule(
        tenant_id=tenant_id, role_node_id=proposal.role_node_id, rule_type=proposal.rule_type,
        metric_id=proposal.metric_id, fingerprint=proposal.fingerprint, text=proposal.text[:500],
        source_feedback_ids=[], status="proposed",
    )  # fmt: skip
    s.add(rule)
    await s.flush()
    return rule.id


async def all_reviews(s: Any) -> list[cr.Reviewed]:
    rows = await s.scalars(select(CardReview).order_by(CardReview.updated_at.desc()))
    return [_reviewed(r) for r in rows]


async def lessons_text(
    s: Any, role_id: uuid.UUID, metric_keys: set[str], rules: Any, for_checker: bool = False
) -> str:
    """The reviewer-lessons section for one role's prompt, or "" (none yet, or turned off)."""
    if rules.review_lessons_max <= 0:
        return ""
    since = datetime.now(UTC) - timedelta(days=rules.review_lessons_days)
    picked = cr.lessons(await all_reviews(s), role_id, metric_keys, since, rules.review_lessons_max)
    return cr.lessons_block(picked, for_checker)


async def reviewed_fingerprints(
    s: Any, role_id: uuid.UUID, suppress_days: int, trial: bool
) -> frozenset[str]:
    """Findings the reviewer already judged that should not come back to this role: refused ones
    for the suppression period (cannot act for good), and in a trial round every reviewed one."""
    since = datetime.now(UTC) - timedelta(days=suppress_days)
    rows = (
        await s.execute(
            select(CardReview.fingerprint, CardReview.verdict, CardReview.updated_at).where(
                CardReview.role_node_id == role_id
            )
        )
    ).all()
    return frozenset(
        fp
        for fp, verdict, at in rows
        if trial
        or verdict == "impossible"
        or (verdict in cr.REFUSED and at is not None and at > since)
    )


async def reviews_view(tenant_id: uuid.UUID, run_id: uuid.UUID | None = None) -> dict[str, Any]:
    """The scoreboard against the target, per round, and the reviews themselves (newest first)."""
    async with tenant_tx("service", tenant_id) as s:
        rules = await org_repo.rules(s)
        rows = (await s.scalars(select(CardReview).order_by(CardReview.updated_at.desc()))).all()
        titles = dict((await s.execute(select(RoleNode.id, RoleNode.title))).all())
        runs = (
            await s.execute(
                select(Run.id, Run.type, Run.as_of, Run.period_end, Run.started_at)
                .where(Run.type.in_(("weekly", "manual", "trial")))
                .order_by(Run.started_at.desc())
                .limit(30)
            )
        ).all()
        counts: dict[Any, int] = {}
        for rid in (
            await s.scalars(
                select(InsightCard.run_id).where(InsightCard.run_id.in_([r.id for r in runs]))
            )
        ).all():
            counts[rid] = counts.get(rid, 0) + 1
    reviewed = [_reviewed(r) for r in rows]
    if run_id is not None:
        reviewed = [r for r in reviewed if r.run_id == run_id]
    rounds = []
    for r in runs:
        mine = [x for x in reviewed if x.run_id == r.id]
        if not counts.get(r.id) and not mine:
            continue
        board = cr.scoreboard(mine, rules.trial_target_pct)
        rounds.append(
            {
                "run_id": str(r.id),
                "type": r.type,
                "week": (r.as_of or r.period_end).isoformat(),
                "started_at": r.started_at.isoformat(),
                "cards": counts.get(r.id, 0),
                "reviewed": board["reviewed"],
                "actionable_pct": board["actionable_pct"],
            }
        )
    return {
        "scoreboard": cr.scoreboard(reviewed, rules.trial_target_pct),
        "rounds": rounds,
        "verdicts": cr.VERDICTS,
        "reasons": cr.REASONS,
        "reviews": [
            {
                "card_id": str(r.card_id) if r.card_id else None,
                "run_id": str(r.run_id) if r.run_id else None,
                "role": titles.get(r.role_node_id, "") if r.role_node_id else "",
                "metric_key": r.metric_key,
                "signal_kind": r.signal_kind,
                "entity": r.entity,
                "verdict": r.verdict,
                "reasons": list(r.reasons or []),
                "note": r.note,
                "title": (r.card or {}).get("title"),
                "reviewer": r.reviewer,
                "at": (r.updated_at or r.created_at).isoformat(),
            }
            for r in rows
            if run_id is None or r.run_id == run_id
        ],
    }


async def export_reviews(tenant_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every review with its card copy, for an eval set or a fine-tuning file."""
    async with tenant_tx("service", tenant_id) as s:
        rows = (await s.scalars(select(CardReview).order_by(CardReview.created_at))).all()
    return [
        {
            "verdict": r.verdict,
            "reasons": list(r.reasons or []),
            "note": r.note,
            "metric_key": r.metric_key,
            "signal_kind": r.signal_kind,
            "card": r.card,
            "at": (r.updated_at or r.created_at).isoformat(),
        }
        for r in rows
    ]
