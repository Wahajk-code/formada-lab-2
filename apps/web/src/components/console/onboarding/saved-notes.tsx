"use client";
/* eslint-disable @typescript-eslint/no-explicit-any -- agent outputs are schema-checked JSON */

import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";

import { deleteNote } from "@/app/console-actions";
import { Icon } from "@/components/ui/icon";
import type { SavedNote, ThreadStepName } from "@/lib/console-api";
import { cardId } from "@/lib/discovery-cards";

const WHERE: Record<string, string> = { discovery: "Discovery", mapping: "Mapping", org: "Org Web", metrics: "Metrics", rules: "Rules" };
const DECISION_WORD: Record<string, string> = { answered: "the client answered", accepted_risk: "risk accepted", fixed: "fixed" };

export type IssueDecision = { title: string; decision: string; note: string; by: string };

/** The questions our team answered, from the Discovery answer. */
export function questionAnswers(output: unknown): IssueDecision[] {
  const out = (output ?? {}) as any;
  const given = (out.question_answers ?? {}) as Record<string, { answer: string; by?: string }>;
  return ((out.questions ?? []) as any[])
    .map((q) => ({ q, a: given[cardId("question", q)] }))
    .filter((x) => x.a)
    .map(({ q, a }) => ({ title: String(q.question), decision: "answered by our team", note: a.answer, by: String(a.by ?? "").replace(/^staff:/, "") }));
}

/** The questions our team answered on a mapping, from the mapping itself. */
export function mappingAnswers(output: unknown): IssueDecision[] {
  const given = Object.values(((output ?? {}) as any).question_answers ?? {}) as { archetype: string; question: string; answer: string; by?: string }[];
  return given.map((a) => ({ title: String(a.question), decision: "answered by our team", note: a.answer, by: String(a.by ?? "").replace(/^staff:/, "") }));
}

/** shape + question -> the team's answer, so a card can show a question as settled. */
export function answeredQuestions(output: unknown): Map<string, string> {
  const given = Object.values(((output ?? {}) as any).question_answers ?? {}) as { archetype: string; question: string; answer: string }[];
  return new Map(given.map((a) => [`${a.archetype}|${a.question}`, a.answer]));
}

/** The decisions the team made on the data issues of a Discovery answer, from the answer itself. */
export function issueDecisions(output: unknown): IssueDecision[] {
  const out = (output ?? {}) as any;
  const status = (out.issue_status ?? {}) as Record<string, { status: string; note?: string; by?: string }>;
  return ((out.quality_issues ?? []) as any[])
    .map((q) => ({ q, s: status[cardId("issue", q)] }))
    .filter((x) => x.s && x.s.status !== "open")
    .map(({ q, s }) => ({ title: String(q.title), decision: DECISION_WORD[s.status] ?? s.status, note: s.note ?? "", by: String(s.by ?? "").replace(/^staff:/, "") }));
}

/** What the AI will be told on every run, built only from what the team did: a decision kept from the
 * chat (/note, "Save as note") and what was decided on each data issue. Nothing is typed in here. A kept
 * decision can be removed; an issue decision is changed on the issue itself. */
export function SavedNotes({
  workspaceId,
  step,
  notes,
  can,
  decisions = [],
}: {
  workspaceId: string;
  step: ThreadStepName;
  notes: SavedNote[];
  can: boolean;
  decisions?: IssueDecision[];
}) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const [error, setError] = useState<string | null>(null);
  const mine = notes.filter((n) => n.step === null || n.step === step);
  const remove = (id: string) =>
    start(async () => {
      const res = await deleteNote(workspaceId, id);
      if (!res.ok) setError(res.error);
      router.refresh();
    });
  const total = mine.length + decisions.length;
  return (
    <div className="saved-notes" aria-label="Decisions so far">
      <h4>
        <Icon name="pen" size={14} /> Decisions so far{total ? ` (${total})` : ""}
      </h4>
      <small className="rv-muted">
        Built from what you do: <b>/note</b> or “Save as note” in the chat, the decision you give each data issue, and the answers you give to questions. The AI is told these on every run of {WHERE[step]} and the steps after it.
      </small>
      {total === 0 && <small className="rv-muted">None yet.</small>}
      {(mine.length > 0 || decisions.length > 0) && (
        <ul>
          {mine.map((n) => (
            <li key={n.id}>
              <span>
                {n.text}
                <small>
                  {n.step ? `${WHERE[n.step]} only` : "every step"} · saved from the chat · {n.by.replace(/^staff:/, "")}
                </small>
              </span>
              {can && (
                <button type="button" disabled={pending} onClick={() => remove(n.id)} aria-label={`Remove: ${n.text.slice(0, 40)}`}>
                  Remove
                </button>
              )}
            </li>
          ))}
          {decisions.map((d) => (
            <li key={d.title}>
              <span>
                {d.title}: {d.decision}
                {d.note ? ` (${d.note})` : ""}
                <small>decided on the issue{d.by ? ` · ${d.by}` : ""}</small>
              </span>
            </li>
          ))}
        </ul>
      )}
      {error && <small role="alert">{error}</small>}
    </div>
  );
}
