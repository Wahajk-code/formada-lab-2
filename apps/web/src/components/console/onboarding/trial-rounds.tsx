"use client";

import { useCallback, useEffect, useState, useTransition } from "react";

import { loadTrialReviews, sendMoreTrialCards } from "@/app/console-actions";
import { TrialPanel } from "@/components/console/onboarding/trial-panel";
import { Icon } from "@/components/ui/icon";
import type { TrialReviews } from "@/lib/console-api";
import { cn } from "@/lib/utils";

const ROUND_WORDS: Record<string, string> = { weekly: "Full run", manual: "Full run", trial: "Trial round" };

/**
 * The trial as a review loop (ADR 0052): how far the reviewed cards are from the target, every round of
 * cards so far, and a button for another round. A round writes cards for an earlier week from the numbers
 * already read, so it costs AI tokens but no warehouse credits. A new round also starts every morning on
 * its own while the workspace is in its trial.
 */
export function TrialReviewLoop(props: { workspaceId: string; runId: string | null; running: boolean; roleCount: number; can: boolean; currency: string }) {
  const { workspaceId, can } = props;
  const [data, setData] = useState<TrialReviews | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [pending, start] = useTransition();

  const [version, setVersion] = useState(0);
  const load = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let stop = false;
    const fetchIt = async () => {
      const res = await loadTrialReviews(workspaceId);
      if (!stop && res.ok && res.data) setData(res.data);
    };
    fetchIt();
    const t = setInterval(fetchIt, 15000); // a round started by the scheduler shows up by itself
    return () => {
      stop = true;
      clearInterval(t);
    };
  }, [workspaceId, version]);

  const board = data?.scoreboard;
  const runId = picked ?? data?.rounds[0]?.run_id ?? props.runId;
  const reasonWords = (k: string) => data?.reasons[k] ?? k;
  return (
    <>
      <section className="stage-panel stage-content-panel space-y-3">
        <div className="stage-panel-heading">
          <span className="stage-heading-icon">
            <Icon name="check-circle" size={19} />
          </span>
          <div>
            <h3>Reviewer scoreboard</h3>
            <p>Give every card a verdict and a reason. This workspace&apos;s card writer and second reader learn from each one, and findings you refuse do not come back.</p>
          </div>
          {board && board.reviewed > 0 && (
            <span className={cn("stage-badge", board.met ? "positive" : "attention")}>
              {board.actionable_pct}% actionable · target {board.target_pct}%
            </span>
          )}
        </div>
        {board && board.reviewed > 0 ? (
          <p className="rv-muted">
            {board.actionable} of {board.reviewed} reviewed cards are actionable. Of the rest, {board.misses_from_engine} should not have been raised (the engine) and {board.misses_from_words} were the right finding badly written (the writer).
            {Object.keys(board.reasons).length > 0 && (
              <> Most common reasons: {Object.entries(board.reasons).slice(0, 3).map(([k, n]) => `${reasonWords(k)} (${n})`).join(", ")}.</>
            )}
          </p>
        ) : (
          <p className="rv-muted">No card reviewed yet.</p>
        )}
        <div className="trial-rate-buttons" role="group" aria-label="Rounds of cards">
          {(data?.rounds ?? []).map((r) => (
            <button key={r.run_id} type="button" aria-pressed={runId === r.run_id} className={cn("btn btn-secondary", runId === r.run_id && "is-on")} onClick={() => setPicked(r.run_id)} title={`${r.cards} cards, ${r.reviewed} reviewed`}>
              {ROUND_WORDS[r.type] ?? r.type} · week of {r.week} · {r.reviewed}/{r.cards}
              {r.actionable_pct !== null && ` · ${r.actionable_pct}%`}
            </button>
          ))}
          {can && (
            <button
              type="button"
              className="btn btn-primary"
              disabled={pending}
              title="Cards for an earlier week, from the numbers already read: AI tokens only, no warehouse credits"
              onClick={() =>
                start(async () => {
                  const res = await sendMoreTrialCards(workspaceId);
                  setMsg(res.ok ? "A new round is being written. It appears here in a minute or two." : res.error);
                  setTimeout(load, 5000);
                })
              }
            >
              <Icon name="sparkles" size={15} /> <span>{pending ? "Starting…" : "Send more cards"}</span>
            </button>
          )}
        </div>
        {msg && (
          <p className="rv-alert" role="status">
            {msg}
          </p>
        )}
      </section>
      <TrialPanel {...props} key={runId ?? "none"} runId={runId} running={props.running && runId === props.runId} onReviewed={load} />
    </>
  );
}
