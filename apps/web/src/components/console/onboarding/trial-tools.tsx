"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, useTransition } from "react";

import { applyRulesPreset, previewChange, reviewTrialCard, rewriteTrialCard } from "@/app/console-actions";
import { PRESETS, type PresetName } from "@/components/console/onboarding/rules-presets";
import { Status } from "@/components/console/onboarding/review-kit";
import { Icon } from "@/components/ui/icon";
import type { CardFull } from "@/lib/client-api";
import type { CardQuality, PreviewResult } from "@/lib/console-api";
import { whyCard } from "@/lib/trial-why";
import { cn } from "@/lib/utils";

const VERDICTS = [
  { key: "actionable", label: "Actionable", help: "Send it as it is: the owner would act on it" },
  { key: "rewrite", label: "Needs rewording", help: "The finding is right; the words or the action are not" },
  { key: "not_relevant", label: "Not relevant", help: "True, but not worth this role's time. Proposes giving this measure less weight for the role" },
  { key: "impossible", label: "Cannot act", help: "This role cannot act on it. Proposes never suggesting this exact problem to the role" },
  { key: "wrong", label: "Wrong", help: "A number, direction or fact is off: usually a data or mapping problem" },
] as const;

const REASONS: { key: string; label: string; for: string[] }[] = [
  { key: "too_small", label: "Too small", for: ["not_relevant"] },
  { key: "normal_pattern", label: "Normal for the business", for: ["not_relevant", "wrong"] },
  { key: "already_known", label: "Already known", for: ["not_relevant"] },
  { key: "wrong_owner", label: "Wrong role", for: ["not_relevant", "impossible"] },
  { key: "duplicate", label: "Same as another card", for: ["not_relevant"] },
  { key: "data_problem", label: "Data is off", for: ["wrong", "not_relevant"] },
  { key: "wrong_number", label: "Wrong number", for: ["wrong"] },
  { key: "wrong_direction", label: "Wrong direction", for: ["wrong"] },
  { key: "unclear", label: "Hard to understand", for: ["rewrite"] },
  { key: "wrong_action", label: "Wrong or vague action", for: ["rewrite", "impossible"] },
  { key: "missing_context", label: "Missing context", for: ["rewrite"] },
  { key: "other", label: "Other", for: ["rewrite", "not_relevant", "impossible", "wrong"] },
];

/**
 * Under each trial card: why it exists (the rule that let it through and what to change to get fewer or
 * more like it), and the reviewer's verdict with reasons (ADR 0052). Every verdict teaches this workspace's
 * card writer and second reader; Not relevant and Cannot act also propose a rule that waits in Rule review.
 */
export function TrialCardReview({ workspaceId, card, can, onReviewed }: { workspaceId: string; card: CardFull & { quality?: CardQuality }; can: boolean; onReviewed?: () => void }) {
  const why = whyCard(card);
  const [pending, start] = useTransition();
  const [note, setNote] = useState("");
  const [picked, setPicked] = useState<(typeof VERDICTS)[number]["key"] | null>(null);
  const [reasons, setReasons] = useState<string[]>([]);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const choice = VERDICTS.find((r) => r.key === picked);
  const needsWhy = picked !== null && picked !== "actionable" && reasons.length === 0 && !note.trim();
  const toggle = (k: string) => setReasons((rs) => (rs.includes(k) ? rs.filter((r) => r !== k) : [...rs, k]));
  const router = useRouter();
  const [wish, setWish] = useState("");
  const [rewrite, setRewrite] = useState<{ ok: boolean; text: string } | null>(null);
  const redo = () =>
    start(async () => {
      const res = await rewriteTrialCard(workspaceId, card.id, wish);
      setRewrite(res.ok ? { ok: true, text: `Written again by ${res.data?.model ?? "the card writer"}. The numbers did not change.` } : { ok: false, text: res.error });
      if (res.ok) {
        setWish("");
        router.refresh();
      }
    });
  const send = () => {
    if (!picked) return;
    start(async () => {
      const res = await reviewTrialCard(workspaceId, card.id, picked, reasons, note);
      setResult(res.ok ? { ok: true, text: res.data?.message ?? "Saved." } : { ok: false, text: res.error });
      if (res.ok) {
        setPicked(null);
        setReasons([]);
        setNote("");
        onReviewed?.();
      }
    });
  };
  return (
    <details className="stage-disclosure trial-review">
      <summary>
        <span>Why this card, and your verdict</span>
        {card.quality && (
          <span className={cn("trial-quality", card.quality.score < 80 && "is-low")} title="How easy this card is to read and act on, scored by code. It does not judge whether the card is right.">
            Readability {card.quality.score}
          </span>
        )}
        <Icon name="chevron-down" size={15} />
      </summary>
      <div className="trial-review-body">
        {card.quality && card.quality.problems.length > 0 && (
          <>
            <p className="rv-muted">To make it easier to read:</p>
            <ul className="rv-list">
              {card.quality.problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </>
        )}
        <ul className="rv-list">
          {why.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
        {why.tune.length > 0 && (
          <>
            <p className="rv-muted">To change how many cards like this appear:</p>
            <ul className="rv-list">
              {why.tune.map((t) => (
                <li key={t}>{t}</li>
              ))}
            </ul>
          </>
        )}
        {can && (
          <div className="trial-rate">
            <div className="trial-rate-buttons" role="group" aria-label="Your verdict on this card">
              {VERDICTS.map((r) => (
                <button
                  key={r.key}
                  type="button"
                  aria-pressed={picked === r.key}
                  title={r.help}
                  className={cn("btn btn-secondary", picked === r.key && "is-on")}
                  disabled={pending}
                  onClick={() => {
                    setPicked(picked === r.key ? null : r.key);
                    setReasons([]);
                  }}
                >
                  {r.label}
                </button>
              ))}
            </div>
            {choice && (
              <div className="trial-rate-note">
                <p className="rv-muted">{choice.help}.</p>
                {picked !== "actionable" && (
                  <div className="trial-rate-buttons" role="group" aria-label="Why">
                    {REASONS.filter((r) => r.for.includes(picked!)).map((r) => (
                      <button key={r.key} type="button" aria-pressed={reasons.includes(r.key)} className={cn("btn btn-secondary", reasons.includes(r.key) && "is-on")} disabled={pending} onClick={() => toggle(r.key)}>
                        {r.label}
                      </button>
                    ))}
                  </div>
                )}
                <input value={note} maxLength={1000} placeholder={picked === "actionable" ? "Anything to keep doing? (optional)" : "In your words: what would make it right? (the writer learns from this)"} onChange={(e) => setNote(e.target.value)} aria-label="Note" />
                <button type="button" className="btn btn-primary" disabled={pending || needsWhy} onClick={send}>
                  <Icon name="check" size={15} /> <span>{pending ? "Saving…" : "Save verdict"}</span>
                </button>
              </div>
            )}
            {result && (
              <p className={cn("rv-alert", !result.ok && "rv-alert-fail")} role="status">
                {result.text}
              </p>
            )}
            <div className="trial-rate-note">
              <p className="rv-muted">Not happy with the words? Say what to change and the card writer writes this card again. The figures stay as measured, and the new text must pass the same checks.</p>
              <input value={wish} maxLength={500} placeholder="For example: shorter, and say what to do first" onChange={(e) => setWish(e.target.value)} aria-label="What to change in this card" />
              <button type="button" className="btn btn-secondary" disabled={pending || !wish.trim()} onClick={redo}>
                <Icon name="sparkles" size={15} /> <span>{pending ? "Writing…" : "Write it again"}</span>
              </button>
              {rewrite && (
                <p className={cn("rv-alert", !rewrite.ok && "rv-alert-fail")} role="status">
                  {rewrite.text}
                </p>
              )}
            </div>
          </div>
        )}
      </div>
    </details>
  );
}

type Row = { role: string; now: number; counts: Partial<Record<PresetName, number>> };

/**
 * How many cards each setting would give each role, replayed on the trial run (the same preview as in
 * Config & rules). Pick the volume with the numbers in front of you, apply it, and run the trial again.
 */
export function TrialTune({ workspaceId, can, currency }: { workspaceId: string; can: boolean; currency: string }) {
  const router = useRouter();
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, start] = useTransition();
  const [msg, setMsg] = useState<string | null>(null);
  const names = Object.keys(PRESETS) as PresetName[];

  useEffect(() => {
    let stop = false;
    void (async () => {
      const results: Partial<Record<PresetName, PreviewResult>> = {};
      for (const name of names) {
        const p = PRESETS[name];
        const res = await previewChange(workspaceId, { min_signal_impact: p.min_signal_impact, max_open_cards_per_role: p.max_open_cards_per_role, top_signals_per_role: p.top_signals_per_role }, {});
        if (stop) return;
        if (!res.ok || !res.data) {
          setError(res.ok ? "No preview." : res.error);
          return;
        }
        results[name] = res.data;
      }
      const first = results[names[0]]!;
      setRows(first.roles.map((r, i) => ({ role: r.role, now: r.before, counts: Object.fromEntries(names.map((n) => [n, results[n]!.roles[i]?.after ?? 0])) })));
    })();
    return () => {
      stop = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the presets are constants
  }, [workspaceId]);

  const money = (v: number) => new Intl.NumberFormat("en-CA", { style: "currency", currency, maximumFractionDigits: 0 }).format(v);
  const total = (f: (r: Row) => number) => rows?.reduce((n, r) => n + f(r), 0) ?? 0;
  return (
    <div className="trial-insight-section">
      <h4>How many cards each setting would give</h4>
      <p className="rv-muted">Replayed on this run. &ldquo;Now&rdquo; is what your current settings gave. Apply a setting, then run the trial again to see the cards.</p>
      {error ? (
        <p className="stage-helper">{error}</p>
      ) : !rows ? (
        <p className="stage-helper">Counting…</p>
      ) : (
        <div className="stage-table-scroll">
          <table className="stage-table rv-compact">
            <thead>
              <tr>
                <th scope="col">Role</th>
                <th scope="col">Now</th>
                {names.map((n) => (
                  <th key={n} scope="col">
                    {PRESETS[n].label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.role}>
                  <td>{r.role}</td>
                  <td>{r.now}</td>
                  {names.map((n) => (
                    <td key={n} className={cn(r.counts[n] === 0 && "rv-muted")}>
                      {r.counts[n]}
                    </td>
                  ))}
                </tr>
              ))}
              <tr className="rv-total">
                <td>
                  <b>All roles</b>
                </td>
                <td>
                  <b>{total((r) => r.now)}</b>
                </td>
                {names.map((n) => (
                  <td key={n}>
                    <b>{total((r) => r.counts[n] ?? 0)}</b>
                  </td>
                ))}
              </tr>
              {can && (
                <tr>
                  <td />
                  <td />
                  {names.map((n) => (
                    <td key={n}>
                      <button
                        type="button"
                        className="btn btn-secondary"
                        disabled={pending}
                        title={`${PRESETS[n].help}: over ${money(PRESETS[n].min_signal_impact)}, up to ${PRESETS[n].max_open_cards_per_role} cards each`}
                        onClick={() =>
                          start(async () => {
                            const res = await applyRulesPreset(workspaceId, n);
                            setMsg(res.ok ? `${PRESETS[n].label} applied. Run the trial again to see the cards.` : res.error);
                            router.refresh();
                          })
                        }
                      >
                        Use {PRESETS[n].label}
                      </button>
                    </td>
                  ))}
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
      {msg && <Status tone="info">{msg}</Status>}
    </div>
  );
}
