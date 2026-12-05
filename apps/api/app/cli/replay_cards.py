"""Write the cards of a saved run again, with today's rules and prompts. Changes nothing.

python -m app.cli.replay_cards <tenant id> <run id> [--out file.md]

Detection, the writer and the second reader run exactly as in a run, on the run's saved
snapshots. Open cards are ignored, so every finding gets its card. Real AI calls: they cost money.
"""

import argparse
import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from app.core.db import tenant_tx
from app.domain import card_check, card_rubric
from app.domain.filtering import HELD
from app.domain.llm import call_cost
from app.integrations.llm import get_llm
from app.models import RoleNode, Tenant
from app.repositories import agents as agent_repo
from app.repositories import org as org_repo
from app.repositories import pipeline as repo
from app.schemas.llm import CardDraft, CardScores
from app.services import card_reviews, onboarding_context
from app.services import pipeline as pl
from app.services.llm_settings import effective_choice


@dataclass
class Draft:
    """A finding shaped like a stored signal, never stored."""

    id: uuid.UUID
    kind: str
    entity: str
    direction: str
    fingerprint: str
    est_impact: float
    evidence: dict[str, Any]


def _brief(ev: dict[str, Any]) -> str:
    """The numbers a grader needs to check a card, on one line."""
    series = " ".join(f"{p['value']:.4g}" for p in (ev.get("series") or [])[-10:])
    money = ev.get("money") or {}
    parts = [
        f"kind {ev.get('signal_kind')}",
        f"last weeks [{series}]",
        f"usual {ev.get('baseline_mean')} over {ev.get('baseline_weeks')} wk",
        f"recent {ev.get('recent_mean')}",
        f"peers {ev.get('peers')}" if ev.get("peers") else "",
        f"last_year {ev.get('last_year')}" if ev.get("last_year") else "",
        f"money gap {money.get('gap')} x rate {money.get('rate_per_unit_of_gap')} x "
        f"{money.get('times_at_stake')} ({money.get('what_the_rate_means', '')[:80]})"
        if money
        else "",
        f"notes {ev.get('data_notes')}" if ev.get("data_notes") else "",
    ]
    return "; ".join(p for p in parts if p)


async def replay(
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    writer: str | None,
    reader: str | None,
    judge: str | None = None,
    check: bool = True,
    as_of: date | None = None,
) -> str:
    out: list[str] = [f"# Replayed cards, run {run_id}", ""]
    async with tenant_tx("service", tenant_id) as s:
        tenant = await s.get(Tenant, tenant_id)
        assert tenant is not None
        rules = await org_repo.rules(s)
        nodes = await org_repo.nodes(s)
        choice = await effective_choice(s)
        checker = await agent_repo.active(s, pl.CHECKER)
    assert checker is not None
    w_provider, _, w_model = (writer or f"{choice.provider}/{choice.model}").partition("/")
    r_provider, _, r_model = (reader or f"{w_provider}/{w_model}").partition("/")
    llm, reading = get_llm(w_provider, w_model), get_llm(r_provider, r_model)
    all_scores: list[dict[str, Any]] = []
    judge_tokens = [0, 0]
    j_provider, _, j_model = (judge or "").partition("/")
    judge_llm = get_llm(j_provider, j_model) if judge else None
    judge_prompt = ""
    if judge:
        async with tenant_tx("service", tenant_id) as s:
            judge_agent = await agent_repo.active(s, "card_judge")
        assert judge_agent is not None, "run the seed: the card_judge agent is not loaded"
        judge_prompt = judge_agent[1].body
    totals = {"kept": 0, "dropped": 0, "refused": 0, "signals": 0, "held": 0, "passed": 0}
    spent = {"writer_in": 0, "writer_out": 0, "reader_in": 0, "reader_out": 0}
    for role_id in sorted(nodes, key=str):
        async with tenant_tx("service", tenant_id) as s:
            if not await repo.role_metrics(s, role_id):
                continue
            title = (await s.get(RoleNode, role_id)).title  # type: ignore[union-attr]
            decisions, _snaps = await pl.detect_role(
                s, tenant, run_id, role_id, rules, fresh=True, as_of=as_of
            )
            chosen = [d.signal for d in decisions if d.status == "selected"]
            held = [d.signal for d in decisions if d.reason == HELD]
            totals["held"] += len(held)
            out += [f"- held for the team ({title}): {h.fingerprint}" for h in held]
            if not chosen:
                continue
            learned = await onboarding_context.load(s)
            keys = {m.key: m for _rm, m in await repo.role_metrics(s, role_id)}
            signals = []
            for sig in chosen:
                caveats = onboarding_context.caveats(learned, keys[sig.metric_key].sql_template_key)
                evidence = {
                    **sig.evidence,
                    **pl._trust(sig.evidence, rules),
                    **({"data_caveats": caveats} if caveats else {}),
                }
                draft = Draft(
                    uuid.uuid4(), sig.kind, sig.entity, sig.direction, sig.fingerprint,
                    sig.est_impact, evidence,
                )  # fmt: skip
                signals.append((draft, sig.metric_key))
            prompt, _agent, profile, _examples = await pl.assemble_prompt(s, role_id, signals)
        prompt_signals = [pl._prompt_signal(d, k) for d, k in signals]  # type: ignore[arg-type]
        written = await llm.generate(prompt, prompt_signals, profile)
        spent["writer_in"] += written.input_tokens
        spent["writer_out"] += written.output_tokens
        totals["signals"] += len(signals)
        out.append(f"## {title}  ({len(signals)} findings)")
        if written.batch is None:
            out.append(f"writer failed: {written.error}")
            continue
        evidence_of = {str(d.id): d.evidence for d, _k in signals}
        async with tenant_tx("service", tenant_id) as s:
            lessons = await card_reviews.lessons_text(
                s, role_id, {k for _d, k in signals}, rules, for_checker=True
            )
        checker_body = checker[1].body + (f"\n\n{lessons}" if lessons else "")
        if check:
            review = await pl.review_cards(
                llm, checker_body, prompt, prompt_signals, profile,
                [c.model_dump() for c in written.batch.cards], evidence_of, reading,
                bool(rules.card_check_strict),
            )  # fmt: skip
        else:  # what the writer wrote, with only the number check after it
            review = pl.Review(
                [c.model_dump() for c in written.batch.cards], [], (0, 0), (0, 0), {}, {}
            )
        spent["writer_in"] += review.rewrite_tokens[0]
        spent["writer_out"] += review.rewrite_tokens[1]
        spent["reader_in"] += review.check_tokens[0]
        spent["reader_out"] += review.check_tokens[1]
        async with tenant_tx("service", tenant_id) as s:
            ctx = await pl.validation_context(
                s,
                role_id,
                profile,
                {str(d.id): d for d, _k in signals},  # type: ignore[misc]
                frozenset(),
            )
        drafts = [CardDraft.model_validate(c) for c in review.kept]
        shown: list[dict[str, Any]] = []
        lines_of: dict[str, int] = {}
        for card, reasons in pl.check_drafts(drafts, ctx):
            d, key = next((x for x in signals if str(x[0].id) == card.signal_id), (None, ""))
            if d is None or reasons:
                totals["refused"] += 1
                out.append(f"- REFUSED by the number check: {card.title} ({'; '.join(reasons)})")
                continue
            totals["kept"] += 1
            shown.append(card.model_dump())
            verdict = review.first.get(card.signal_id, ("send", ""))
            after = review.second.get(card.signal_id)
            final = after or verdict
            totals["passed"] += final[0] == "send"
            out += [
                "",
                f"**{card.title}**  [{key} | {d.entity} | impact {d.est_impact:,.0f}]",
                f"- What: {card.what}",
                f"- So what: {card.so_what}",
                f"- Now what: {card.now_what}",
                f"- evidence: {_brief(d.evidence)}",
                f"- checker: {verdict[0]} {verdict[1]}",
                *([f"- after rewrite: {after[0]} {after[1]}"] if after else []),
            ]
            lines_of[card.signal_id] = len(out)
        if judge_llm is not None and shown:
            body = card_check.payload(profile, shown, evidence_of)
            graded = await judge_llm.structured(
                judge_prompt,
                json.dumps(body, ensure_ascii=False, default=str),
                CardScores,
                fake=CardScores(results=[]),
                effort="medium",
            )
            judge_tokens[0] += graded.input_tokens
            judge_tokens[1] += graded.output_tokens
            for r in graded.parsed.results if graded.parsed else []:
                sc = r.model_dump()
                all_scores.append(sc)
                marks = " ".join(f"{d[:4]} {sc[d]}" for d in card_rubric.DIMENSIONS)
                out.insert(
                    lines_of.get(r.signal_id, len(out)),
                    f"- judge: {marks} | would send: {r.would_send} | {r.why}",
                )
        for card_d, why in review.dropped:
            totals["dropped"] += 1
            out.append(f"- DROPPED: {card_d['title']} ({why})")
        quiet = len(signals) - len(written.batch.cards)
        if quiet > 0:
            out.append(f"- the writer wrote nothing for {quiet} finding(s)")
        out.append("")
    cost = (call_cost(w_model, spent["writer_in"], spent["writer_out"]) or 0.0) + (
        call_cost(r_model, spent["reader_in"], spent["reader_out"]) or 0.0
    )
    out.append(
        f"TOTAL: {totals['signals']} findings, {totals['held']} held for the team, "
        f"{totals['kept']} cards kept ({totals['passed']} passed by the checker), "
        f"{totals['dropped']} dropped, {totals['refused']} refused by the number check. "
        f"Writer {w_model}, checker {r_model}, about ${cost:.3f}."
    )
    if judge:
        out.append("")
        out.append(f"JUDGE {judge}: {json.dumps(card_rubric.summarize(all_scores))}")
        out.append(f"judge tokens {judge_tokens[0]:,} in / {judge_tokens[1]:,} out")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tenant", type=uuid.UUID)
    ap.add_argument("run", type=uuid.UUID)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--writer", help="provider/model")
    ap.add_argument("--checker", help="provider/model")
    ap.add_argument(
        "--judge", help="provider/model that grades the cards (another family is fairer)"
    )
    ap.add_argument("--no-check", action="store_true", help="skip the second reader")
    ap.add_argument(
        "--as-of", type=date.fromisoformat, help="cut the saved series back to this week"
    )
    args = ap.parse_args()
    report = asyncio.run(
        replay(
            args.tenant,
            args.run,
            args.writer,
            args.checker,
            args.judge,
            not args.no_check,
            args.as_of,
        )
    )
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
