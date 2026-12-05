"""The weekly pipeline behind /internal/*. Phase A (warehouse) runs once per tenant; phase B
(detect -> prompt -> llm -> ingest) runs per role node and never touches the warehouse."""

import asyncio
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, update

from app.core.db import tenant_tx
from app.core.logging import get_logger
from app.core.settings import get_settings
from app.domain import agents as agent_rules
from app.domain import card_check, card_facts, card_trust, data_breaks, flows
from app.domain import org as org_rules
from app.domain import runs as run_rules
from app.domain.card_context import Related, explained_by_demand, related_measures
from app.domain.card_validation import (
    CardCandidate,
    ValidationContext,
    fit_title,
    group_numbers,
    validate,
)
from app.domain.cards import Ranked, plan_storage, score
from app.domain.detection import (
    MetricInfo,
    Point,
    detect,
    floor_for,
    kept_breaks,
    too_small_for,
)
from app.domain.filtering import OWNER_CANNOT_ACT, Decision, select_signals, told_below
from app.domain.llm import validate_choice
from app.domain.onboarding import owner_cannot_act
from app.domain.outcomes import clamp_window
from app.domain.prompting import ActiveRule, Prompt, PromptSignal, RoleProfile, build_prompt
from app.domain.templates import TemplateError, check_contract, render
from app.integrations.llm import get_llm, parse_raw, prompt_payload
from app.integrations.snowflake import SnowflakeWarehouse
from app.integrations.warehouse import WarehouseClient
from app.models import (
    Agent,
    CardRejection,
    InsightCard,
    LlmCallLog,
    MetricSnapshot,
    Outcome,
    RoleArchetype,
    RoleClosure,
    RoleMetric,
    RoleNode,
    RoleSummary,
    Run,
    Signal,
    Tenant,
)
from app.repositories import agents as agent_repo
from app.repositories import cards as card_repo
from app.repositories import org as org_repo
from app.repositories import pipeline as repo
from app.repositories import runs as run_repo
from app.schemas.llm import CardChecks
from app.services import card_reviews, mapping_health, onboarding_context, onboarding_notes
from app.services import staging as staging_service
from app.services.llm_settings import Choice, effective_choice
from app.services.metric_shapes import (
    template_acts_through,
    template_explained_by,
    template_money_period,
    template_open_by_order_week,
    template_peers_comparable,
    template_persist_weeks,
    template_rolling_weeks,
    template_stuck_balance,
    template_unpriced,
    template_zero_is_real,
)
from app.services.runs import step

log = get_logger(__name__)
CHECKER = "card_checker"


def _dec(value: float | None, places: int) -> Decimal | None:
    return None if value is None else Decimal(str(round(value, places)))


async def _query_template(
    warehouse: WarehouseClient,
    conn: Any,
    tpl: Any,
    maps: dict[str, Any],
    params: dict[str, Any],
    tag: str,
    rules: Any,
) -> tuple[str, Any, dict[str, Any], float]:
    """Render and run a template's main query and its drivers. Returns sql, result, drivers, s."""
    main_sql = render(tpl.sql, tpl.aliases, maps)
    check_contract(main_sql)
    timeout, cap = rules.query_timeout_seconds, rules.query_row_cap
    # The templates end in `limit %(row_cap)s`. Asking the SQL for one row more than we keep is
    # what lets the warehouse call say "there was more": with the same number in both places a
    # full answer and a cut-off one look alike, and a cut-off list passed as complete (ADR 0045).
    params = {**params, "row_cap": cap + 1}
    result = await warehouse.query(conn, main_sql, params, tag, timeout, cap)
    seconds, drivers = result.seconds, {}
    wanted = []
    for name, spec in tpl.drivers.items():
        top_items = spec.get("kind") == "top_items"
        if top_items and rules.top_items_per_problem <= 0:
            continue  # the workspace sends totals only
        driver_sql = render(spec["sql"], tpl.aliases, maps)
        check_contract(driver_sql)
        driver_params = {**params, "top_n": rules.top_items_per_problem} if top_items else params
        wanted.append((name, spec, top_items, driver_sql, driver_params))
    # A metric's breakdowns do not depend on each other: they are read together.
    answers = await asyncio.gather(
        *(
            warehouse.query(conn, sql, p, f"{tag}:{name}", timeout, cap)
            for name, _spec, _top, sql, p in wanted
        )
    )
    for (name, spec, top_items, _sql, _p), d in zip(wanted, answers, strict=True):
        seconds += d.seconds
        by_entity: dict[str, Any] = {}
        for r in d.rows:
            row = {k: v for k, v in r.items() if k != "entity"}
            if top_items:  # several rows per entity: the items behind it, biggest first
                by_entity.setdefault(str(r["entity"]), []).append(row)
            else:
                by_entity[str(r["entity"])] = row
        drivers[name] = {"exposure": spec.get("exposure"), "kind": spec.get("kind"),
                         "by_entity": by_entity}  # fmt: skip
    return main_sql, result, drivers, seconds


# ---------------------------------------------------------------------------------------------
# Phase A: warehouse
# ---------------------------------------------------------------------------------------------


async def _mapping_health(
    warehouse: WarehouseClient, conn: Any, tenant_id: uuid.UUID, maps: dict[str, Any], rules: Any
) -> dict[str, Any]:
    """The health look must never stop a run: any error here is recorded as `unknown`."""
    try:
        return await mapping_health.check(warehouse, conn, tenant_id, maps, rules)
    except Exception as exc:
        log.warning("mapping.health_failed", error=str(exc)[:300])
        return {"status": "unknown", "archetypes": [], "error": str(exc)[:300]}


def without_partial_last(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A cut-off answer is ordered by entity then week, so only the last entity can be half read.
    Leave it out: a series with missing weeks would look like a change."""
    if not rows:
        return rows
    last = rows[-1]["entity"]
    return [r for r in rows if r["entity"] != last]


def entity_label(value: Any) -> str:
    """What a card calls an entity. Sales with no store (or a PO with no supplier) are a group of
    their own, not a store called "None"."""
    text = "" if value is None else str(value).strip()
    return text if text and text.lower() not in ("none", "null") else "Not recorded"


async def run_metrics(
    tenant_id: uuid.UUID, run_id: uuid.UUID, warehouse: WarehouseClient | None = None
) -> dict[str, Any]:
    warehouse = warehouse or SnowflakeWarehouse()
    async with step(tenant_id, run_id, None, "metrics_run") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            run = await s.get(Run, run_id)
            assert run is not None
            conn = await repo.connection(s)
            maps = await repo.mappings(s)
            rules = await org_repo.rules(s)
            metrics = await repo.metrics_for_run(s, daily_only=run.type == "daily_check")
            templates = {
                m.id: await repo.template(s, m.sql_template_key, m.sql_template_version)
                for m in metrics
            }
        if conn is None:
            outcome.update(status="skipped", reason="no warehouse connection")
            return outcome
        if not metrics:
            outcome.update(status="skipped", reason="no metrics attached to roles")
            return outcome

        # Each big sales shape is read once; the metrics, drivers and the health look then read the
        # stored result (ADR 0040). A shape that cannot be staged keeps its direct mapping.
        direct_maps = maps
        # A run started by hand (the onboarding trial) may reuse a read an earlier step made; a
        # scheduled run always reads fresh.
        maps, staged = await staging_service.stage_maps(
            warehouse, conn, maps, [t for t in templates.values() if t is not None],
            rules, tenant_id, run_id,
            store=staging_service.DbStageStore(tenant_id),
            reuse=run.n8n_execution_id != flows.SCHEDULED,
            also_read=[] if run.type == "daily_check" else list(maps),  # the health look
        )  # fmt: skip
        if staged:
            outcome.update(staged=staged)
            stage_seconds = sum(r["seconds"] for r in staged)
            async with tenant_tx("service", tenant_id) as s:
                await s.execute(
                    update(Run)
                    .where(Run.id == run_id)
                    .values(query_seconds=Run.query_seconds + stage_seconds)
                )

        # The health look only reports, so it runs beside the metrics rather than ahead of them.
        # The daily check stays light: health is a weekly look.
        health_look = (
            asyncio.create_task(_mapping_health(warehouse, conn, tenant_id, maps, rules))
            if run.type != "daily_check"
            else None
        )

        done, failed, truncated, seconds = 0, [], [], 0.0
        gate = asyncio.Semaphore(max(1, rules.run_parallel_queries))
        # A retry carries on where the last try stopped: a metric stored already is not read again.
        async with tenant_tx("service", tenant_id) as s:
            stored = set(
                (
                    await s.scalars(
                        select(MetricSnapshot.metric_id).where(MetricSnapshot.run_id == run_id)
                    )
                ).all()
            )

        async def read_one(metric: Any) -> tuple[Any, float | None, str | None, bool]:
            """Query one metric and store its snapshot: (metric, seconds, error, truncated)."""
            if metric.id in stored:
                return metric, 0.0, None, False
            async with gate:
                return await _read_metric(metric)

        async def _read_metric(metric: Any) -> tuple[Any, float | None, str | None, bool]:
            tpl = templates[metric.id]
            tag = f"formada:{tenant_id}:{run_id}:{metric.key}"
            try:
                if tpl is None:
                    raise TemplateError(
                        f"template {metric.sql_template_key} v{metric.sql_template_version} missing"
                    )
                params = {
                    **{k: v.get("default") for k, v in tpl.params_schema.items()},
                    **metric.params,
                    "period_end": run.period_end,
                    "row_cap": rules.query_row_cap,
                }
                try:
                    main_sql, result, drivers, q_seconds = await _query_template(
                        warehouse, conn, tpl, maps, params, tag, rules
                    )
                except Exception as first:
                    if not staged:
                        raise
                    # The stored result may have expired or been refused: read the shape directly.
                    log.warning("stage.fallback", metric=metric.key, error=str(first)[:200])
                    main_sql, result, drivers, q_seconds = await _query_template(
                        warehouse, conn, tpl, direct_maps, params, tag, rules
                    )
            except Exception as exc:  # one metric failing must not stop the others
                log.warning("metric.failed", metric=metric.key, error=str(exc)[:300])
                return metric, None, str(exc)[:500], False

            rows = result.rows
            if result.truncated:  # entities beyond the cap are missing, and the last one is partial
                log.warning("metric.truncated", metric=metric.key, row_cap=rules.query_row_cap)
                rows = without_partial_last(rows)
            series: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in rows:
                series[entity_label(r["entity"])].append(
                    {"week": r["period_start"], "value": r["value"], "n": r.get("n")}
                )
            latest = [pts[-1]["value"] for pts in series.values() if pts]
            async with tenant_tx("service", tenant_id) as s:
                s.add(
                    MetricSnapshot(
                        tenant_id=tenant_id,
                        run_id=run_id,
                        metric_id=metric.id,
                        period_end=run.period_end,
                        value=_dec(sum(latest) / len(latest), 4) if latest else None,
                        series=series,
                        breakdown=drivers,
                        sql_text=main_sql,
                        row_count=len(rows),
                        query_seconds=_dec(q_seconds, 3),
                    )
                )
                await s.execute(
                    update(Run)
                    .where(Run.id == run_id)
                    .values(query_seconds=Run.query_seconds + q_seconds)
                )
            return metric, q_seconds, None, bool(result.truncated)

        # The metrics do not depend on each other, so a few are read at the same time.
        for metric, q_seconds, error, was_truncated in await asyncio.gather(
            *(read_one(m) for m in metrics)
        ):
            if error is not None:
                failed.append({"metric": metric.key, "error": error})
                continue
            if was_truncated:
                truncated.append(metric.key)
            done += 1
            seconds += q_seconds or 0.0

        if health_look is not None:
            health = await health_look
            outcome.update(mapping_health=health)
            if health["status"] != "ok":
                log.warning("mapping.health", status=health["status"], archetypes=[
                    {"archetype": a["archetype"], "status": a["status"], "issues": a["issues"]}
                    for a in health.get("archetypes", []) if a["status"] != "ok"
                ])  # fmt: skip

        if not done:
            raise RuntimeError(f"all {len(failed)} metrics failed: {failed}")
        outcome.update(
            snapshots=done, failed=failed, truncated=truncated, query_seconds=round(seconds, 3)
        )
    return outcome


async def daily_plan(tenant_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any]:
    """WF2, after the daily metrics: which roles run the role pipeline today (ADR 0019).
    Each planned role gets a daily_plan step, so finish can tell a role that never ran."""
    async with step(tenant_id, run_id, None, "daily_plan") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            roles = (
                await s.scalars(
                    select(RoleNode).where(RoleNode.id.in_(select(RoleMetric.role_node_id)))
                )
            ).all()
            candidates = []
            for role in roles:
                checks = []
                for rm, metric in await repo.role_metrics(s, role.id):
                    if not rm.daily_check:
                        continue
                    snap = await repo.snapshot(s, run_id, metric.id)
                    if snap is None:
                        continue
                    checks.append(
                        run_rules.DailyCheck(
                            metric_key=metric.key,
                            threshold=float(rm.threshold) if rm.threshold is not None else None,
                            higher_is_better=metric.higher_is_better,
                            latest={
                                e: float(pts[-1]["value"]) for e, pts in snap.series.items() if pts
                            },
                        )
                    )
                candidates.append(run_rules.DailyRole(role.id, role.title, role.cadence, checks))
            plan = run_rules.daily_plan(candidates)
            for planned, reason in plan:
                await run_repo.start_step(s, tenant_id, run_id, planned.role_node_id, "daily_plan")
                await run_repo.finish_step(
                    s, run_id, planned.role_node_id, "daily_plan", "ok", {"reason": reason}
                )
        outcome.update(
            status="ok" if plan else "skipped",
            role_nodes=[
                {"id": str(r.role_node_id), "title": r.title, "reason": why} for r, why in plan
            ],
        )
        if not plan:
            outcome["reason"] = "no breach and no daily-cadence role"
    return outcome


# ---------------------------------------------------------------------------------------------
# Phase B: per role node
# ---------------------------------------------------------------------------------------------


def snapshot_inputs(
    snap: Any, as_of: date | None = None
) -> tuple[dict[str, list[Point]], dict[str, dict[str, Any]], dict[str, float]]:
    """What detection reads from a metric snapshot: the weekly series per entity, the driver
    breakdowns per entity, and how much each entity has at stake (its exposure).

    `as_of` (the replay tool) cuts the series back to an earlier week, as that week's run would
    have seen it. The breakdowns are of the latest week, so such a view keeps only the exposure
    (how much is at stake) and leaves the rest out, or a card would quote two different weeks."""
    series = {
        entity: [
            Point(date.fromisoformat(p["week"][:10]), float(p["value"]), p.get("n"))
            for p in pts
            if p.get("value") is not None  # a week with no value (zero denominator) is no reading
            and (as_of is None or date.fromisoformat(p["week"][:10]) <= as_of)
        ]
        for entity, pts in snap.series.items()
    }
    series = {e: pts for e, pts in series.items() if pts}
    drivers_by_entity: dict[str, dict[str, Any]] = defaultdict(dict)
    exposure: dict[str, float] = {}
    for name, d in snap.breakdown.items():
        for entity, values in d["by_entity"].items():
            if as_of is None:
                drivers_by_entity[entity][name] = values
            if isinstance(values, dict) and d.get("exposure") and d["exposure"] in values:
                exposure[entity] = float(values[d["exposure"]] or 0)
    return series, drivers_by_entity, exposure


async def role_level(s: Any, role_id: uuid.UUID) -> str | None:
    """executive | mid | ... from the role's archetype."""
    role = await s.get(RoleNode, role_id)
    archetype = (
        await s.scalar(select(RoleArchetype).where(RoleArchetype.key == role.role_archetype_key))
        if role is not None
        else None
    )
    level = ((archetype.definition if archetype else None) or {}).get("level")
    return str(level) if level else None


async def role_floor(s: Any, role_id: uuid.UUID, rules: Any) -> float:
    """The smallest problem, in money, worth a card for this role (more for managers)."""
    return floor_for(await role_level(s, role_id), rules)


async def why_quiet(
    s: Any, tenant: Tenant, run_id: uuid.UUID, role_id: uuid.UUID, rules: Any
) -> str:
    """Why a role got no signal, in plain words: nothing moved, or findings too small."""
    floor = await role_floor(s, role_id, rules)
    found, _ = await detect_role(s, tenant, run_id, role_id, replace(rules, min_signal_impact=0.0))
    if not found:
        return "nothing crossed an alert level or moved against its usual level"
    best = max(d.signal.est_impact for d in found)
    return (
        f"{len(found)} finding(s), all below this role's money bar of {floor:,.0f} "
        f"(the largest is worth {best:,.0f})"
    )


async def detect_role(
    s: Any,
    tenant: Tenant,
    run_id: uuid.UUID,
    role_id: uuid.UUID,
    rules: Any,
    patch: dict[uuid.UUID, dict[str, Any]] | None = None,
    fresh: bool = False,
    as_of: date | None = None,
    with_below: bool = True,
) -> tuple[list[Any], dict[int, tuple[uuid.UUID, uuid.UUID, str]]]:
    """Detection and filtering for one role on a run's snapshots, with no writes. The console's
    preview passes `patch` (role_metric id -> weight/threshold) to try numbers before saving.
    `with_below`: also run the roles below, so a manager is not told what they already are."""
    patch = patch or {}
    base_rules = rules
    role = await s.get(RoleNode, role_id)
    owned = list(role.decisions_owned) if role is not None else []
    acts = template_acts_through()
    misplaced: list[tuple[Any, str]] = []
    level = await role_level(s, role_id)
    rules = replace(rules, min_signal_impact=await role_floor(s, role_id, rules))
    pairs = await repo.role_metrics(s, role_id)
    state = await repo.feedback_state(s, role_id, rules.not_relevant_suppress_days)
    run = await s.get(Run, run_id)
    trial = run is not None and run.type == "trial"
    if as_of is None and run is not None:
        as_of = run.as_of  # a trial round reads an earlier week of the saved numbers
    if reviewed := await card_reviews.reviewed_fingerprints(
        s, role_id, rules.not_relevant_suppress_days, trial
    ):  # what our reviewer already judged does not come back (ADR 0052)
        state = replace(state, suppressed_fingerprints=state.suppressed_fingerprints | reviewed)
    if fresh:  # the replay tool: as if no card were open, so every finding is written
        state = replace(state, open_fingerprints=frozenset())
    drafts, snapshot_of = [], {}
    weights: dict[str, float] = {}
    # What the team knows about the data: when it changed, and what each money rate means.
    learned = await onboarding_context.load(s)
    breaks = data_breaks.declared(((learned or {}).get("profile") or {}).get("time_profile"))
    bases = await repo.unit_value_bases(s)
    comparable = template_peers_comparable()
    open_weekly = template_open_by_order_week()
    periods = template_money_period()
    explainers = template_explained_by()
    zero_real = template_zero_is_real()
    explained: list[tuple[Any, dict[str, Any]]] = []
    for rm, metric in pairs:
        change = patch.get(rm.id, {})
        threshold = change.get("threshold", rm.threshold)
        weights[metric.key] = float(change.get("weight", rm.weight))
        snap = await repo.snapshot(s, run_id, metric.id)
        if snap is None:
            continue
        info = MetricInfo(
            key=metric.key,
            name=metric.name,
            unit=metric.unit,
            higher_is_better=metric.higher_is_better,
            unit_value=float(metric.unit_value),
            currency=tenant.currency,
            threshold=float(threshold) if threshold is not None else None,
            peers_comparable=metric.sql_template_key in comparable,
            open_by_order_week=metric.sql_template_key in open_weekly,
            unpriced=metric.sql_template_key in template_unpriced(),
            persist_weeks=template_persist_weeks().get(metric.sql_template_key, 0),
            stuck_balance=metric.sql_template_key in template_stuck_balance(),
            rolling_weeks=template_rolling_weeks().get(metric.sql_template_key, 0),
        )
        series, drivers_by_entity, exposure = snapshot_inputs(snap, as_of)
        tpl = await repo.template(s, metric.sql_template_key, metric.sql_template_version)
        changed_on = sorted(
            {d for shape in (tpl.aliases.values() if tpl else []) for d in breaks.get(shape, [])}
        )
        words = acts.get(metric.sql_template_key, [])
        cannot = owner_cannot_act(words, owned)
        # the whole of a size measure (every item's latest value), for the executive's floor
        whole = (
            0.0
            if info.peers_comparable
            else sum(abs(max(pts, key=lambda p: p.period_start).value) for pts in series.values())
        )
        for draft in detect(info, series, drivers_by_entity, exposure, rules, changed_on):
            draft.evidence.update(
                card_facts.facts(
                    draft.evidence,
                    tpl.description if tpl else None,
                    info.unit_value,
                    bases.get(metric.key),
                    info.currency,
                    card_facts.value_cap(tpl.params_schema, metric.params) if tpl else None,
                    periods.get(metric.sql_template_key),
                    rules.carrying_cost_pct_per_year / 400,
                )
            )
            snapshot_of[id(draft)] = (metric.id, snap.id, snap.sql_text)
            if metric.sql_template_key in zero_real:
                draft.evidence["zero_is_real"] = True  # at zero it ran out; it did not stop
            cap = draft.evidence.get("value_cap")
            usual = draft.evidence.get("baseline_mean")
            if isinstance(cap, int | float) and isinstance(usual, int | float) and usual >= cap:
                # the usual level is the cap, not a measurement: the size of the move is unknown
                draft.est_impact = 0.0
                draft.evidence["estimated_impact"] = None
                draft.evidence["unpriced"] = True
                draft.evidence.pop("money", None)
            if cannot:  # a role owning no decision about it would get a card it cannot act on
                misplaced.append(
                    (draft, f"{OWNER_CANNOT_ACT} (needs one about {', '.join(words)})")
                )
                continue
            if whole and too_small_for(level, draft.value, whole, rules):
                misplaced.append((draft, "too small for this role: for the roles below"))
                continue
            drafts.append(draft)
    if drafts and rules.related_max > 0:
        others = []
        for m, snap in await repo.run_snapshots(s, run_id):
            their_series, _d, _e = snapshot_inputs(snap, as_of)
            tpl = await repo.template(s, m.sql_template_key, m.sql_template_version)
            their_breaks = sorted(
                {
                    d
                    for shape in (tpl.aliases.values() if tpl else [])
                    for d in breaks.get(shape, [])
                }
            )
            # the same data changes detection set aside (the level held) are set aside here
            cut, _same = kept_breaks(
                {e: [(p.period_start, p.value) for p in pts] for e, pts in their_series.items()},
                their_breaks,
                rules,
            )
            clean = data_breaks.first_clean_week(cut, as_of or date.today()) if cut else None
            others.append(
                Related(
                    m.key,
                    m.name,
                    m.unit,
                    m.higher_is_better,
                    their_series,
                    clean,
                    m.sql_template_key,
                )
            )
        template_of = {m.key: m.sql_template_key for _rm, m in pairs}
        kept = []
        for draft in drafts:
            every = related_measures(draft.entity, others, draft.metric_key, rules, limit=99)
            why = explained_by_demand(
                draft.evidence.get("change_vs_baseline_pct"),
                every,
                explainers.get(template_of.get(draft.metric_key, ""), ()),
            )
            if why is not None:  # stock up because sales rose more: demand, not a pile-up
                explained.append((draft, why))
                continue
            if shown := every[: rules.related_max]:
                draft.evidence["related"] = shown
            kept.append(draft)
        drafts = kept
    decisions = select_signals(drafts, weights, state, rules)
    for draft, why in explained:
        reason = f"explained by {why['measure']} up {why['change_pct']}%"
        decisions.append(Decision(draft, "suppressed", reason, 0.0))
    decisions += [Decision(draft, "suppressed", why, 0.0) for draft, why in misplaced]
    if with_below and any(d.status == "selected" for d in decisions):
        below = (
            await s.scalars(
                select(RoleClosure.descendant_id).where(
                    RoleClosure.ancestor_id == role_id, RoleClosure.depth > 0
                )
            )
        ).all()
        covered: dict[str, str] = {}
        for child in below:
            theirs, _ = await detect_role(
                s, tenant, run_id, child, base_rules, fresh=fresh, as_of=as_of, with_below=False
            )
            child_role = await s.get(RoleNode, child)
            for d in theirs:
                if d.status == "selected" and child_role is not None:
                    covered.setdefault(d.signal.entity, child_role.title)
        decisions = told_below(decisions, covered)
    return decisions, snapshot_of


async def detect_signals(
    tenant_id: uuid.UUID, run_id: uuid.UUID, role_id: uuid.UUID
) -> dict[str, Any]:
    async with step(tenant_id, run_id, role_id, "signals_detect") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            tenant = await s.get(Tenant, tenant_id)
            assert tenant is not None
            rules = await org_repo.rules(s)
            pairs = await repo.role_metrics(s, role_id)
            if not pairs:
                outcome.update(status="skipped", reason="role has no metrics")
                return outcome
            await s.execute(
                delete(Signal).where(Signal.run_id == run_id, Signal.role_node_id == role_id)
            )
            decisions, snapshot_of = await detect_role(s, tenant, run_id, role_id, rules)
            # What onboarding learned about the data behind each metric (approved Discovery only).
            learned = await onboarding_context.load(s)
            caveats = {
                m.key: onboarding_context.caveats(learned, m.sql_template_key) for _rm, m in pairs
            }
            drafts = [d.signal for d in decisions]
            for d in decisions:
                metric_id, snapshot_id, sql_text = snapshot_of[id(d.signal)]
                sig = d.signal
                s.add(
                    Signal(
                        tenant_id=tenant_id,
                        run_id=run_id,
                        role_node_id=role_id,
                        metric_id=metric_id,
                        snapshot_id=snapshot_id,
                        kind=sig.kind,
                        entity=sig.entity,
                        direction=sig.direction,
                        fingerprint=sig.fingerprint,
                        value=_dec(sig.value, 4),
                        baseline=_dec(sig.baseline, 4),
                        zscore=_dec(sig.zscore, 3),
                        change_pct=_dec(sig.change_pct, 3),
                        est_impact=_dec(sig.est_impact, 2),
                        impact_unit=sig.impact_unit,
                        score=_dec(d.score, 4),
                        evidence={
                            **sig.evidence,
                            **_trust(sig.evidence, rules),
                            **({"data_caveats": c} if (c := caveats.get(sig.metric_key)) else {}),
                            "source": {"snapshot_id": str(snapshot_id), "sql": sql_text},
                        },
                        status=d.status,
                        status_reason=d.reason,
                    )
                )
        selected = sum(1 for d in decisions if d.status == "selected")
        outcome.update(
            status="ok" if selected else "skipped",
            detected=len(drafts),
            selected=selected,
            suppressed=sum(1 for d in decisions if d.status == "suppressed"),
        )
        if not decisions:
            outcome["reason"] = await why_quiet(s, tenant, run_id, role_id, rules)
    return outcome


async def _profile(s: Any, role_id: uuid.UUID) -> tuple[RoleProfile, str | None]:
    found = await repo.role_with_department(s, role_id)
    assert found is not None
    role, dept = found
    profile = RoleProfile(
        title=role.title,
        department=dept.name if dept else None,
        language=get_settings().card_language or role.language,
        decisions_owned=list(role.decisions_owned),
        decisions_forbidden=list(role.decisions_forbidden),
        kpi_notes=role.kpi_notes,
    )
    if dept is not None:
        return profile, dept.playbook
    # A role outside the department boxes (the CEO) uses its archetype's playbook.
    playbook = await s.scalar(
        select(RoleArchetype.playbook).where(RoleArchetype.key == role.role_archetype_key)
    )
    return profile, playbook


def _trust(evidence: dict[str, Any], rules: Any) -> dict[str, Any]:
    """The notes (English, for the card writer) and their codes (for the app to translate) when
    the number should be confirmed at the source, else nothing."""
    codes = card_trust.note_codes(evidence, rules)
    if not codes:
        return {}
    return {
        "data_notes": [card_trust.format_note(n["code"], n["values"]) for n in codes],
        "data_note_codes": codes,
    }


def _prompt_signal(sig: Signal, metric_key: str) -> PromptSignal:
    evidence = {k: v for k, v in sig.evidence.items() if k != "source"}  # SQL is not for the LLM
    return PromptSignal(str(sig.id), metric_key, sig.kind, sig.entity, sig.direction, evidence)


async def assemble_prompt(
    s: Any, role_id: uuid.UUID, signals: Any
) -> tuple[Prompt, Any, RoleProfile, int]:
    """The writer's request for one role: (prompt, its agent, the role profile, examples shown).
    `signals` are (signal, metric key) pairs. Shared by the run and the replay tool."""
    tenant_id = await s.scalar(select(RoleNode.tenant_id).where(RoleNode.id == role_id))
    profile, playbook = await _profile(s, role_id)
    # The role's card-writer agent supplies the instructions (ADR 0022); without one,
    # the catalog's shared system prompt.
    agent = await agent_repo.active(s, f"card_writer_{playbook}") if playbook else None
    system = agent[1].body if agent else await repo.prompt_body(s, "system")
    prompt = build_prompt(
        system=system,
        playbook=await repo.prompt_body(s, f"playbook_{playbook}") if playbook else "",
        profile=profile,
        rules=[ActiveRule(r.rule_type, r.text) for r in await repo.active_rules(s, role_id)],
        signals=[_prompt_signal(sig, key) for sig, key in signals],
        team_context=await onboarding_notes.active_for(tenant_id, "cards"),
    )
    examples = 0
    rules = await org_repo.rules(s)
    if agent and agent[0].use_examples and rules.agent_examples_max:
        owned = org_rules.owned_nodes(await org_repo.nodes(s), role_id) | {role_id}
        since = datetime.now(UTC) - timedelta(days=rules.agent_examples_days)
        positive, negative = agent_rules.select_examples(
            await agent_repo.past_cards(s, list(owned), since),
            {key for _sig, key in signals},
            since,
            rules.agent_examples_max,
        )
        examples = len(positive) + len(negative)
        prompt = Prompt(prompt.system, prompt.user + agent_rules.examples_block(positive, negative))
    lessons = await card_reviews.lessons_text(s, role_id, {key for _sig, key in signals}, rules)
    if lessons:  # our reviewer's verdicts on this customer's earlier cards (ADR 0052)
        prompt = Prompt(prompt.system, f"{prompt.user}\n\n{lessons}")
    return prompt, agent, profile, examples


async def build_role_prompt(
    tenant_id: uuid.UUID, run_id: uuid.UUID, role_id: uuid.UUID
) -> dict[str, Any]:
    async with step(tenant_id, run_id, role_id, "prompt_build") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            signals = await repo.selected_signals(s, run_id, role_id)
            if not signals:
                outcome.update(status="skipped", reason="no selected signals")
                return outcome
            prompt, agent, _profile_used, examples = await assemble_prompt(s, role_id, signals)
            s.add(
                LlmCallLog(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    role_node_id=role_id,
                    provider="pending",
                    model="pending",
                    prompt=prompt_payload(prompt),
                    status="built",
                    agent_key=agent[0].key if agent else None,
                    agent_version=agent[1].version if agent else None,
                )
            )
        outcome.update(
            signals=len(signals),
            prompt_chars=len(prompt.system) + len(prompt.user),
            agent=f"{agent[0].key} v{agent[1].version}" if agent else None,
            examples=examples,
        )
    return outcome


async def generate_cards(
    tenant_id: uuid.UUID, run_id: uuid.UUID, role_id: uuid.UUID
) -> dict[str, Any]:
    async with step(tenant_id, run_id, role_id, "llm_generate") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            call = await repo.latest_call(s, run_id, role_id)
            if call is None:
                outcome.update(status="skipped", reason="no prompt built")
                return outcome
            signals = await repo.selected_signals(s, run_id, role_id)
            profile, _ = await _profile(s, role_id)
            call_id, payload = call.id, call.prompt
            choice = await effective_choice(s)
            agent = await s.get(Agent, call.agent_key) if call.agent_key else None
            if agent and agent.model_override:  # set by the internal team for this agent only
                provider, _, model = agent.model_override.partition("/")
                if not validate_choice(provider, model):
                    choice = Choice(provider, model, "agent")
        result = await get_llm(choice.provider, choice.model).generate(
            Prompt(payload["system"], payload["user"]),
            [_prompt_signal(sig, key) for sig, key in signals],
            profile,
        )
        async with tenant_tx("service", tenant_id) as s:
            call = await s.get(LlmCallLog, call_id)
            assert call is not None
            call.provider, call.model, call.response = result.provider, result.model, result.raw
            call.input_tokens, call.output_tokens = result.input_tokens, result.output_tokens
            call.latency_ms, call.error = result.latency_ms, result.error
            call.status = "ok" if result.batch is not None else "failed"
            await s.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(llm_tokens=Run.llm_tokens + result.input_tokens + result.output_tokens)
            )
        if result.batch is None:
            outcome.update(status="failed", error=result.error)
            return outcome
        outcome.update(
            cards_proposed=len(result.batch.cards),
            tokens=result.input_tokens + result.output_tokens,
            model=result.model,
        )
        async with tenant_tx("service", tenant_id) as s:
            rules = await org_repo.rules(s)
        if rules.card_check and result.batch.cards:
            outcome.update(
                await _second_reader(
                    tenant_id,
                    run_id,
                    role_id,
                    call_id,
                    choice,
                    payload,
                    signals,
                    profile,
                    [c.model_dump() for c in result.batch.cards],
                    rules,
                )
            )
    return outcome


async def _second_reader(
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    role_id: uuid.UUID,
    call_id: uuid.UUID,
    choice: Choice,
    payload: dict[str, Any],
    signals: Any,
    profile: RoleProfile,
    cards: list[dict[str, Any]],
    rules: Any,
) -> dict[str, Any]:
    """Check the written cards, have the failed ones written again once, and keep what passes
    (domain/card_check). When the checker itself cannot answer, the cards stand as written: they
    still pass the number check at ingest."""
    async with tenant_tx("service", tenant_id) as s:
        found = await agent_repo.active(s, CHECKER)
        lessons = await card_reviews.lessons_text(
            s, role_id, {key for _sig, key in signals}, rules, for_checker=True
        )
    if found is None:
        return {"checked": 0}
    checker_prompt = found[1].body + (f"\n\n{lessons}" if lessons else "")
    evidence = {str(sig.id): sig.evidence for sig, _key in signals}
    prompt_signals = [_prompt_signal(sig, key) for sig, key in signals]
    llm = get_llm(choice.provider, choice.model)
    reader = llm
    if found[0].model_override:  # the team may give the checker its own model
        provider, _, model = found[0].model_override.partition("/")
        if not validate_choice(provider, model):
            reader = get_llm(provider, model)
    review = await review_cards(
        llm, checker_prompt, Prompt(payload["system"], payload["user"]), prompt_signals, profile,
        cards, evidence, reader, bool(rules.card_check_strict),
    )  # fmt: skip
    kept, dropped, first = review.kept, review.dropped, review.first
    used = tuple(a + b for a, b in zip(review.rewrite_tokens, review.check_tokens, strict=True))
    async with tenant_tx("service", tenant_id) as s:
        call = await s.get(LlmCallLog, call_id)
        assert call is not None
        call.response = json.dumps({"cards": kept}, ensure_ascii=False)
        call.input_tokens += used[0]
        call.output_tokens += used[1]
        await s.execute(
            update(Run).where(Run.id == run_id).values(llm_tokens=Run.llm_tokens + sum(used))
        )
        for card, why in dropped:
            s.add(
                CardRejection(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    role_node_id=role_id,
                    payload=card,
                    reasons=[why],
                )
            )
    return {
        "checked": len(cards),
        "passed_first_time": sum(1 for v, _ in first.values() if v == card_check.SEND),
        "rewritten": len(card_check.to_rewrite(first)),
        "dropped_by_checker": len(dropped),
    }


@dataclass(frozen=True)
class Review:
    kept: list[dict[str, Any]]
    dropped: list[tuple[dict[str, Any], str]]
    rewrite_tokens: tuple[int, int]  # the writer's second pass
    check_tokens: tuple[int, int]
    first: dict[str, tuple[str, str]]
    second: dict[str, tuple[str, str]]


async def review_cards(
    llm: Any,
    checker_prompt: str,
    writer: Prompt,
    signals: list[PromptSignal],
    profile: RoleProfile,
    cards: list[dict[str, Any]],
    evidence: dict[str, dict[str, Any]],
    checker_llm: Any = None,
    strict: bool = False,
) -> Review:
    """Check, rewrite once, check again. No database: the run and the replay tool share it.
    `checker_llm` reads the cards when the checker has its own model."""
    reader = checker_llm or llm
    used = [0, 0]
    checked = [0, 0]

    async def check(batch: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
        """The batch, then every card it left unread on its own: no card goes unread because
        another one made the answer too long."""
        found = await check_once(batch)
        if len(batch) > 1:
            for card in batch:
                if (
                    found.get(card["signal_id"], (card_check.UNCHECKED, ""))[0]
                    == card_check.UNCHECKED
                ):
                    found.update(await check_once([card]))
        return found

    async def check_once(batch: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
        body = card_check.payload(profile, batch, evidence)
        wanted = {c["signal_id"] for c in batch}
        answer = None
        for effort in ("medium", "low"):  # a cut-off answer is tried once more, thinking less
            answer = await reader.structured(
                checker_prompt,
                json.dumps(body, ensure_ascii=False, default=str),
                CardChecks,
                fake=CardChecks(results=[]),
                effort=effort,
            )
            checked[0] += answer.input_tokens
            checked[1] += answer.output_tokens
            if answer.parsed is not None:
                break
            log.warning("cards.check_failed", error=answer.error, effort=effort)
        if answer is None or answer.parsed is None:
            # no verdict is never a pass: the cards are marked unchecked
            why = "the second reader could not answer"
            return {sid: (card_check.UNCHECKED, why) for sid in wanted}
        found = {
            r.signal_id: (r.verdict, r.problem)
            for r in answer.parsed.results
            if r.signal_id in wanted
        }
        for sid in wanted - found.keys():  # a card the reader skipped was not read
            found[sid] = (card_check.UNCHECKED, "the second reader gave no verdict for it")
        return found

    first = await check(cards)
    failed = set(card_check.to_rewrite(first))
    rewritten: list[dict[str, Any]] = []
    second: dict[str, tuple[str, str]] = {}
    if failed:
        again = await llm.generate(
            Prompt(
                writer.system,
                writer.user
                + "\n\n"
                + card_check.rewrite_block([c for c in cards if c["signal_id"] in failed], first),
            ),
            [s for s in signals if s.signal_id in failed],
            profile,
        )
        used[0] += again.input_tokens
        used[1] += again.output_tokens
        if again.batch is not None:
            rewritten = [c.model_dump() for c in again.batch.cards if c.signal_id in failed]
            if rewritten:
                second = await check(rewritten)
    keep, dropped = card_check.settle(cards, rewritten, first, second, strict)
    return Review(keep, dropped, (used[0], used[1]), (checked[0], checked[1]), first, second)


async def validation_context(
    s: Any,
    role_id: uuid.UUID,
    profile: RoleProfile,
    signals: dict[str, Signal],
    open_fingerprints: frozenset[str],
) -> ValidationContext:
    """What a card is checked against. Shared by ingest and the agent evaluator (ADR 0022)."""
    forbid_texts = [r.text for r in await repo.active_rules(s, role_id) if r.rule_type == "forbid"]
    return ValidationContext(
        language=profile.language,
        evidence_by_signal={k: v.evidence for k, v in signals.items()},
        fingerprint_by_signal={k: v.fingerprint for k, v in signals.items()},
        decisions_owned=profile.decisions_owned,
        decisions_forbidden=profile.decisions_forbidden,
        forbid_rules=forbid_texts,
        open_fingerprints=open_fingerprints,
        profile_text=" ".join(
            [*profile.decisions_owned, *profile.decisions_forbidden, profile.kpi_notes or ""]
        ),
    )


def check_drafts(drafts: list[Any], ctx: ValidationContext) -> list[tuple[Any, list[str]]]:
    """Each draft with its rejection reasons (empty = valid), duplicates included."""
    out, seen = [], set()
    for draft in drafts:
        reasons = validate(
            CardCandidate(
                draft.signal_id, draft.title, draft.what, draft.so_what, draft.now_what,
                draft.decision_used,
            ),
            ctx,
        )  # fmt: skip
        if draft.signal_id in seen:
            reasons.append("duplicate card for the same signal")
        if not reasons:
            seen.add(draft.signal_id)
        out.append((draft, reasons))
    return out


async def ingest_cards(
    tenant_id: uuid.UUID, run_id: uuid.UUID, role_id: uuid.UUID
) -> dict[str, Any]:
    async with step(tenant_id, run_id, role_id, "cards_ingest") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            call = await repo.latest_call(s, run_id, role_id)
            if call is None or call.status != "ok" or not call.response:
                outcome.update(status="skipped", reason="no LLM output")
                return outcome
            batch = parse_raw(call.response)
            generated_by = f"{call.provider}/{call.model}"
            agent_key, agent_version = call.agent_key, call.agent_version
            rules = await org_repo.rules(s)
            nodes = await org_repo.nodes(s)
            profile, _ = await _profile(s, role_id)
            signals = {
                str(sig.id): sig for sig, _key in await repo.selected_signals(s, run_id, role_id)
            }
            owner = org_rules.nearest_filled_ancestor(nodes, role_id) or role_id
            owned = org_rules.owned_nodes(nodes, owner)
            existing = await card_repo.open_cards(s, owned)
            run = await s.get(Run, run_id)
            if run is not None and run.type == "trial":
                # A trial round's cards are for our reviewer: they never push out the open cards
                # of the trial run the client sees (ADR 0052). Repeats are still refused below.
                rounds = set(await s.scalars(select(Run.id).where(Run.type == "trial")))
                ctx_open = existing
                existing = [c for c in existing if c.run_id in rounds]
            else:
                ctx_open = existing
            ctx = await validation_context(
                s, role_id, profile, signals,
                frozenset(c.fingerprint for c in ctx_open if c.role_node_id == role_id),
            )  # fmt: skip
            valid, rejected, seen = [], 0, set()
            for draft in batch.cards:
                reasons = validate(
                    CardCandidate(
                        draft.signal_id,
                        draft.title,
                        draft.what,
                        draft.so_what,
                        draft.now_what,
                        draft.decision_used,
                    ),
                    ctx,
                )
                if draft.signal_id in seen:
                    reasons.append("duplicate card for the same signal")
                if reasons:
                    rejected += 1
                    s.add(
                        CardRejection(
                            tenant_id=tenant_id,
                            run_id=run_id,
                            role_node_id=role_id,
                            payload=draft.model_dump(),
                            reasons=reasons,
                        )
                    )
                    continue
                seen.add(draft.signal_id)
                valid.append(draft)

            # Numbers are found by code: impact comes from the signal, never from the LLM.
            for d in valid:
                sig_impact = float(signals[d.signal_id].est_impact)
                if abs(d.expected_impact - sig_impact) > 0.5:
                    log.info("card.impact_overridden", llm=d.expected_impact, signal=sig_impact)
            plan = plan_storage(
                [
                    Ranked(str(c.id), score(c.expected_impact, c.confidence), False)
                    for c in existing
                ],
                [
                    Ranked(d.signal_id, score(signals[d.signal_id].est_impact, d.confidence), True)
                    for d in valid
                ],
                rules.max_open_cards_per_role,
            )
            now = datetime.now(UTC)
            by_signal = {d.signal_id: d for d in valid}
            priority = {key: rank for rank, key in enumerate(plan.keep, start=1)}
            for c in existing:
                if str(c.id) in priority:
                    c.priority = priority[str(c.id)]
            for sig_id in plan.accept:
                d, sig = by_signal[sig_id], signals[sig_id]
                s.add(
                    InsightCard(
                        tenant_id=tenant_id,
                        role_node_id=role_id,
                        run_id=run_id,
                        signal_id=sig.id,
                        status="open",
                        title=fit_title(group_numbers(d.title, profile.language)),
                        what=group_numbers(d.what, profile.language),
                        so_what=group_numbers(d.so_what, profile.language),
                        now_what=group_numbers(d.now_what, profile.language),
                        decision_used=d.decision_used,
                        evidence=sig.evidence,
                        expected_impact=sig.est_impact,
                        impact_unit=sig.impact_unit,
                        confidence=_dec(min(max(d.confidence, 0.0), 1.0), 3),
                        priority=priority[sig_id],
                        fingerprint=sig.fingerprint,
                        language=profile.language,
                        suggested_window_days=clamp_window(d.suggested_window_days, rules),
                        suggested_metric_key=d.suggested_metric_key,
                        generated_by=generated_by,
                        agent_key=agent_key,
                        agent_version=agent_version,
                        expires_at=now + timedelta(days=rules.card_expiry_days),
                    )
                )
                sig.status = "carded"
            if plan.expire:
                await s.execute(
                    update(InsightCard)
                    .where(InsightCard.id.in_([uuid.UUID(i) for i in plan.expire]))
                    .values(status="expired", closed_at=now)
                )
        outcome.update(
            accepted=len(plan.accept),
            rejected=rejected,
            over_cap=len(plan.over_cap),
            expired=len(plan.expire),
        )
    return outcome


# ---------------------------------------------------------------------------------------------
# Tenant-level after phase B
# ---------------------------------------------------------------------------------------------


async def rollup(tenant_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any]:
    """Refresh role_summary (ADR 0007): open cards and value captured, own and subtree."""
    async with step(tenant_id, run_id, None, "rollup") as outcome:
        async with tenant_tx("service", tenant_id) as s:
            nodes = await org_repo.nodes(s)
            open_by_role = dict(
                (
                    await s.execute(
                        select(InsightCard.role_node_id, func.count())
                        .where(InsightCard.status == "open")
                        .group_by(InsightCard.role_node_id)
                    )
                )
                .tuples()
                .all()
            )
            value_by_role = dict(
                (
                    await s.execute(
                        select(Outcome.role_node_id, func.sum(Outcome.value_captured))
                        .where(Outcome.kind == "end")
                        .group_by(Outcome.role_node_id)
                    )
                )
                .tuples()
                .all()
            )
            now = datetime.now(UTC)
            await s.execute(delete(RoleSummary))
            for node_id in nodes:
                owned = (
                    org_rules.owned_nodes(nodes, node_id) if not nodes[node_id].vacant else set()
                )
                subtree = org_rules.descendants(nodes, node_id) | {node_id}
                s.add(
                    RoleSummary(
                        tenant_id=tenant_id,
                        role_node_id=node_id,
                        open_cards=sum(open_by_role.get(n, 0) for n in owned),
                        open_cards_subtree=sum(open_by_role.get(n, 0) for n in subtree),
                        value_captured=sum((value_by_role.get(n) or Decimal(0)) for n in owned),
                        value_captured_subtree=sum(
                            (value_by_role.get(n) or Decimal(0)) for n in subtree
                        ),
                        refreshed_at=now,
                    )
                )
        outcome.update(nodes=len(nodes), open_cards=sum(open_by_role.values()))
    return outcome
