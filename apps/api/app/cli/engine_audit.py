"""Would a sharp analyst flag things the engine does not? (docs/card-quality.md)

python -m app.cli.engine_audit <tenant id> <run id> [--model anthropic/claude-sonnet-5-5]

For every role, an AI analyst reads the same weekly numbers the engine read and nominates what it
would tell the owner this week. Code then says, for each nomination, whether the engine found it
and, if not, which rule stayed silent. Nothing is written. It costs a few tens of cents of AI per
workspace and no warehouse time. Run it after onboarding and when a rule changes: the nominations
the engine missed are its blind spots, found on the customer's own data.
"""

import argparse
import asyncio
import uuid
from dataclasses import replace
from typing import Any, Literal

from pydantic import BaseModel

from app.core.db import tenant_tx
from app.domain import card_facts, data_breaks
from app.domain.detection import MetricInfo, detect_entity
from app.domain.llm import call_cost
from app.integrations.llm import get_llm
from app.models import RoleNode, Tenant
from app.repositories import org as org_repo
from app.repositories import pipeline as repo
from app.services import onboarding_context
from app.services import pipeline as pl

SHOW = 30  # items shown per measure: the largest by recent value


class Nomination(BaseModel):
    metric_key: str
    entity: str
    observation: str
    why_it_matters: str
    kind: Literal[
        "new_problem", "sustained_drift", "diverges_from_peers", "one_off_spike", "data_issue"
    ]
    importance: int  # 1 to 5


class Nominations(BaseModel):
    items: list[Nomination]


SYSTEM = (
    "You are a senior analyst who reads a company's weekly numbers for ONE role and tells its "
    "owner what to look at this week. You are given each measure as a table: one row per item, "
    "the last weeks oldest to newest. Nominate up to 6 things worth the owner's time, most "
    "important first. "
    "Rules: use only the numbers given; copy metric_key and entity exactly as shown; say what you "
    "see in one sentence with the numbers; say why it matters to THIS role; skip anything that is "
    "normal variation, seasonal for everyone, or that the owner cannot act on. If a data change is "
    "listed, do not compare across it. Return an empty list if nothing deserves attention."
)


def _table(
    key: str, name: str, unit: str, better: str, definition: str, series: dict[str, Any]
) -> str:
    items = sorted(series, key=lambda e: -abs(series[e][-1].value))[:SHOW]
    rows = []
    last: list[Any] = []
    for entity in items:
        last = sorted(series[entity], key=lambda p: p.period_start)[-14:]
        rows.append(f"{entity} | " + " ".join(f"{p.value:.4g}" for p in last))
    span = f"weeks ending {last[0].period_start}..{last[-1].period_start}" if last else ""
    return (
        f"### {key}: {name} ({unit}; {better} is better). {definition}\n"
        f"{span}, {len(series)} items, showing the {len(items)} largest\n" + "\n".join(rows)
    )


async def audit(tenant_id: uuid.UUID, run_id: uuid.UUID, model: str) -> str:
    provider, _, name = model.partition("/")
    llm = get_llm(provider, name)
    out: list[str] = []
    tokens = [0, 0]
    totals = {"nominated": 0, "found": 0, "missed": 0}
    async with tenant_tx("service", tenant_id) as s:
        tenant = await s.get(Tenant, tenant_id)
        assert tenant is not None
        rules = await org_repo.rules(s)
        nodes = await org_repo.nodes(s)
        learned = await onboarding_context.load(s)
        breaks = data_breaks.declared(((learned or {}).get("profile") or {}).get("time_profile"))
        known = sorted({d.isoformat() for ds in breaks.values() for d in ds})
        for role_id in sorted(nodes, key=str):
            pairs = await repo.role_metrics(s, role_id)
            if not pairs:
                continue
            role = await s.get(RoleNode, role_id)
            assert role is not None
            decisions, _ = await pl.detect_role(s, tenant, run_id, role_id, rules, fresh=True)
            engine = {(d.signal.metric_key, d.signal.entity) for d in decisions}
            tables: list[str] = []
            seen: dict[
                str, tuple[MetricInfo, dict[str, Any], dict[str, float], dict[str, Any]]
            ] = {}
            for rm, m in pairs:
                snap = await repo.snapshot(s, run_id, m.id)
                if snap is None:
                    continue
                series, drivers, exposure = pl.snapshot_inputs(snap)
                tpl = await repo.template(s, m.sql_template_key, m.sql_template_version)
                limit = float(rm.threshold) if rm.threshold is not None else None
                info = MetricInfo(
                    m.key, m.name, m.unit, m.higher_is_better, float(m.unit_value),
                    tenant.currency, limit,
                )  # fmt: skip
                seen[m.key] = (info, drivers, exposure, series)
                tables.append(
                    _table(
                        m.key,
                        m.name,
                        m.unit,
                        "higher" if m.higher_is_better else "lower",
                        card_facts.definition(tpl.description) if tpl else "",
                        series,
                    )
                )
            user = (
                f"Role: {role.title}\nDecisions this role owns: {'; '.join(role.decisions_owned)}\n"
                f"KPIs: {role.kpi_notes}\nKnown data changes (do not compare across): "
                f"{', '.join(known) or 'none'}\n\n" + "\n\n".join(tables)
            )
            answer = await llm.structured(SYSTEM, user, Nominations, effort="medium")
            tokens[0] += answer.input_tokens
            tokens[1] += answer.output_tokens
            if answer.parsed is None:
                out.append(f"\n## {role.title}: the analyst could not answer ({answer.error})")
                continue
            out.append(
                f"\n## {role.title}  (engine found {len(engine)}, "
                f"analyst nominated {len(answer.parsed.items)})"
            )
            for n in answer.parsed.items:
                totals["nominated"] += 1
                hit = (n.metric_key, n.entity) in engine
                totals["found" if hit else "missed"] += 1
                why = ""
                if not hit:
                    info, drivers, exposure, series = seen.get(n.metric_key, (None,) * 4)  # type: ignore[assignment]
                    if info is None or n.entity not in series:
                        why = "not in the data shown"
                    else:
                        loose = replace(
                            rules, min_signal_impact=0.0, peer_excess_min_pct=0.0,
                            yoy_excess_min_pct=0.0, common_move_outlier_x=0.0,
                        )  # fmt: skip
                        sig = detect_entity(
                            info, n.entity, series[n.entity], exposure.get(n.entity, 1.0),
                            drivers.get(n.entity, {}), loose,
                        )  # fmt: skip
                        why = (
                            "no rule fires (no bad move against its usual, or too little history)"
                            if sig is None
                            else f"a {sig.kind} rule fires but a filter removed it "
                            f"(worth {sig.est_impact:,.0f}: money bar, peers or last year)"
                        )
                tag = "ENGINE ALSO" if hit else "MISSED     "
                out.append(
                    f"  [{tag}] {n.metric_key} | {n.entity[:40]} | {n.kind} | importance "
                    f"{n.importance}\n      {n.observation}" + (f"\n      -> {why}" if why else "")
                )
    cost = call_cost(name, tokens[0], tokens[1]) or 0.0
    out.append(
        f"\nTOTAL: {totals['nominated']} nominated, the engine also found {totals['found']}, "
        f"missed {totals['missed']}. {tokens[0]:,} in / {tokens[1]:,} out tokens, "
        f"about ${cost:.3f}."
    )
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tenant", type=uuid.UUID)
    ap.add_argument("run", type=uuid.UUID)
    ap.add_argument("--model", default="anthropic/claude-sonnet-5-5")
    args = ap.parse_args()
    print(asyncio.run(audit(args.tenant, args.run, args.model)))


if __name__ == "__main__":
    main()
