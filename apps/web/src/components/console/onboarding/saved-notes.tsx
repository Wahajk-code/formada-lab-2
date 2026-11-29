"use client";

import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";

import { deleteNote, saveNote } from "@/app/console-actions";
import { Icon } from "@/components/ui/icon";
import type { SavedNote, ThreadStepName } from "@/lib/console-api";

const WHERE: Record<string, string> = { discovery: "Discovery", mapping: "Mapping", org: "Org Web", metrics: "Metrics", rules: "Rules" };

/** Decisions saved once, which the AI is told on every run of the step (and the other steps, when
 * they were saved for all). Saved from the chat with /note, or typed here. The Instructions box
 * above is for one run only; these last for the whole onboarding. */
export function SavedNotes({ workspaceId, step, notes, can }: { workspaceId: string; step: ThreadStepName; notes: SavedNote[]; can: boolean }) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const [text, setText] = useState("");
  const [scope, setScope] = useState<"all" | "step">("all");
  const [error, setError] = useState<string | null>(null);
  const mine = notes.filter((n) => n.step === null || n.step === step);
  const add = () =>
    start(async () => {
      setError(null);
      const res = await saveNote(workspaceId, text, scope === "all" ? null : step, "manual");
      if (res.ok) {
        setText("");
        router.refresh();
      } else setError(res.error);
    });
  const remove = (id: string) =>
    start(async () => {
      const res = await deleteNote(workspaceId, id);
      if (!res.ok) setError(res.error);
      router.refresh();
    });
  return (
    <div className="saved-notes" aria-label="Saved decisions">
      <h4>
        <Icon name="pen" size={14} /> Saved decisions ({mine.length})
      </h4>
      <small className="rv-muted">
        Said once, followed on every run. The AI is told these on each run of {WHERE[step]} and the steps after it. Different from the box above, which is for this run only.
      </small>
      {mine.length > 0 && (
        <ul>
          {mine.map((n) => (
            <li key={n.id}>
              <span>
                {n.text}
                <small>
                  {n.step ? `${WHERE[n.step]} only` : "every step"} · {n.source === "chat" ? "saved from the chat" : "typed here"} · {n.by.replace(/^staff:/, "")}
                </small>
              </span>
              {can && (
                <button type="button" disabled={pending} onClick={() => remove(n.id)} aria-label={`Remove: ${n.text.slice(0, 40)}`}>
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {can && (
        <div className="saved-add">
          <input
            value={text}
            maxLength={1000}
            placeholder="For example: stock rows before March are carried forward, ignore them."
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && text.trim().length >= 5 && !pending) {
                e.preventDefault();
                add();
              }
            }}
            aria-label="A decision to save"
          />
          <select value={scope} onChange={(e) => setScope(e.target.value as "all" | "step")} aria-label="Applies to">
            <option value="all">Every step</option>
            <option value="step">{WHERE[step]} only</option>
          </select>
          <button type="button" className="btn btn-secondary" disabled={pending || text.trim().length < 5} onClick={add}>
            {pending ? <span className="btn-spinner" aria-hidden="true" /> : null} Save
          </button>
        </div>
      )}
      {error && <small role="alert">{error}</small>}
    </div>
  );
}
