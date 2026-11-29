"use client";

import { useRef, useState } from "react";

import { ChatText } from "@/components/console/onboarding/chat-text";
import { AnswerCheckLine } from "@/components/onboarding/answer-check";
import { Icon } from "@/components/ui/icon";
import type { AssistantTurn } from "@/lib/client-api";

/** One message of the conversation. Copy is on every message. Edit is on your own questions and
 * works the way it does in ChatGPT and Claude: the message turns into a box right where it is,
 * with Cancel and Send. Nothing changes until you send; sending asks again from that point and
 * clears everything below it. The tools fade in when the message is hovered or focused. */
export function ChatTurn({
  turn,
  canEdit,
  elsewhere,
  onResend,
  onProgress,
  onJump,
  onAskClient,
  onSaveNote,
  onAnswer,
  answerLabel,
}: {
  turn: AssistantTurn;
  canEdit: boolean;
  /** The page this message was written on, when it is not the one being shown. */
  elsewhere?: string | null;
  /** Ask again with this text, from this message on. */
  onResend: (text: string) => void;
  onProgress: () => void;
  /** Take the person to what an attachment or a source points at, and light it up. */
  onJump?: (target: { id?: string; source?: string }) => void;
  /** Turn an answer into a question for the client. Returns an error message, or null when sent. */
  onAskClient?: (text: string) => Promise<string | null>;
  /** Keep a decision for every later run. Returns an error message, or null when saved. */
  onSaveNote?: (text: string) => Promise<string | null>;
  /** Record this reply as our answer to the question in context. */
  onAnswer?: (text: string) => Promise<string | null>;
  answerLabel?: string;
}) {
  const [action, setAction] = useState<null | "ask" | "note" | "answer">(null);
  const [actionText, setActionText] = useState("");
  const [actionState, setActionState] = useState<{ busy: boolean; msg: string | null; ok: boolean }>({ busy: false, msg: null, ok: false });
  const openAction = (kind: "ask" | "note" | "answer") => {
    setAction(kind);
    setActionText(turn.text.split(/\n\s*\n/)[0].slice(0, 600));
    setActionState({ busy: false, msg: null, ok: false });
  };
  const runAction = async () => {
    const text = actionText.trim();
    if (!text || !action) return;
    setActionState({ busy: true, msg: null, ok: false });
    const err = await (action === "ask" ? onAskClient?.(text) : action === "answer" ? onAnswer?.(text) : onSaveNote?.(text));
    setActionState({
      busy: false,
      msg: err ?? (action === "ask" ? "Sent to the client. You can follow it in the Questions panel." : action === "answer" ? "Recorded as our answer. It is shown on the question and told to the AI." : "Saved. Every later run of this step follows it."),
      ok: !err,
    });
    if (!err) window.setTimeout(() => setAction(null), 1800);
  };
  const [copied, setCopied] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(turn.text);
  const box = useRef<HTMLTextAreaElement>(null);
  const copy = () => {
    navigator.clipboard
      .writeText(turn.text)
      .then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => undefined); // some app views refuse clipboard writes
  };
  const open = () => {
    setDraft(turn.text);
    setEditing(true);
    window.setTimeout(() => {
      const el = box.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(el.value.length, el.value.length);
    }, 0);
  };
  const send = () => {
    const text = draft.trim();
    if (!text) return;
    setEditing(false);
    onResend(text);
  };
  const canResend = canEdit && (turn.intent === "ask" || turn.intent === "suggest");
  const tools = (
    <div className="turn-actions" role="toolbar" aria-label="Message tools">
      <button type="button" onClick={copy}>
        <Icon name={copied ? "check" : "copy"} size={14} /> {copied ? "Copied" : "Copy"}
      </button>
      {turn.role === "user" && canResend && (
        <button type="button" onClick={open}>
          <Icon name="edit" size={14} /> Edit
        </button>
      )}
      {turn.role === "assistant" && onAskClient && turn.text.length > 30 && (
        <button type="button" onClick={() => openAction("ask")} title="Turn this into a question for the client">
          <Icon name="send" size={14} /> Ask the client
        </button>
      )}
      {turn.role === "assistant" && onAnswer && turn.text.length > 30 && (
        <button type="button" onClick={() => openAction("answer")} title="Record this as our answer to the question you are discussing">
          <Icon name="check" size={14} /> Use as our answer
        </button>
      )}
      {turn.role === "assistant" && onSaveNote && turn.text.length > 30 && (
        <button type="button" onClick={() => openAction("note")} title="Keep this as a decision every later run follows">
          <Icon name="pen" size={14} /> Save as note
        </button>
      )}
    </div>
  );

  if (turn.role === "user" && editing)
    return (
      <li className="engineer-turn engineer-turn-user is-editing">
        <div className="turn-col turn-edit">
          <textarea
            ref={box}
            aria-label="Edit your message"
            value={draft}
            maxLength={1000}
            rows={Math.min(8, Math.max(2, draft.split("\n").length + Math.floor(draft.length / 70)))}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setEditing(false);
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !e.nativeEvent.isComposing) {
                e.preventDefault();
                send();
              }
            }}
          />
          <div className="turn-edit-actions">
            <small>Sending asks again from here and clears the messages below.</small>
            <button type="button" className="btn btn-secondary" onClick={() => setEditing(false)}>
              Cancel
            </button>
            <button type="button" className="btn btn-primary" disabled={!draft.trim()} onClick={send}>
              Send
            </button>
          </div>
        </div>
      </li>
    );

  if (turn.role === "user")
    return (
      <li className="engineer-turn engineer-turn-user turn-hover">
        <div className="turn-col">
          {(turn.attached ?? []).length > 0 && (
            <div className="turn-attached" aria-label="Attached to this message">
              {(turn.attached ?? []).map((a) => (
                <span key={a.id} className="mention-chip is-sent">
                  <span aria-hidden="true">@</span>
                  {onJump ? (
                    <button type="button" className="chip-jump" onClick={() => onJump({ id: a.id })} title="Show where this is on the page">
                      {a.label}
                    </button>
                  ) : (
                    a.label
                  )}
                </span>
              ))}
            </div>
          )}
          <article aria-label="Your message">{turn.text}</article>
          {elsewhere && <small className="turn-scope">Asked in {elsewhere}</small>}
          {tools}
        </div>
      </li>
    );
  return (
    <li className="engineer-turn engineer-turn-assistant turn-hover">
      <span className="engineer-turn-mark" aria-hidden="true">
        <Icon name="sparkles" size={18} />
      </span>
      <div className="turn-col">
        <article>
          <strong>Formada assistant</strong>
          <ChatText text={turn.text} at={turn.at} onProgress={onProgress} />
          {turn.check && <AnswerCheckLine check={turn.check} audience="team" onJump={onJump ? (source) => onJump({ source }) : undefined} />}
        </article>
        {tools}
        {action && (
          <div className="turn-composer" role="group" aria-label={action === "ask" ? "Ask the client" : action === "answer" ? "Answer the question" : "Save as a note"}>
            <strong>{action === "ask" ? "Question for the client" : action === "answer" ? `Our answer to: ${answerLabel ?? "the question"}` : "Decision to save for every later run"}</strong>
            <textarea value={actionText} maxLength={action === "ask" ? 2000 : 1000} onChange={(e) => setActionText(e.target.value)} aria-label="Edit before sending" />
            <small>{action === "ask" ? "The client sees this in their onboarding. Edit it so it stands on its own." : action === "answer" ? "This is our team answering for the client. Edit it so it is exactly what we decided." : "Saved decisions are told to the AI on every run of this step and the steps after it. You can remove one at any time."}</small>
            <div className="turn-edit-actions">
              {actionState.msg && <small role="status">{actionState.msg}</small>}
              <button type="button" className="btn btn-secondary" onClick={() => setAction(null)} disabled={actionState.busy}>
                Cancel
              </button>
              <button type="button" className="btn btn-primary" onClick={() => void runAction()} disabled={actionState.busy || !actionText.trim() || actionState.ok}>
                {actionState.busy ? <span className="btn-spinner" aria-hidden="true" /> : null} {action === "ask" ? "Send to the client" : action === "answer" ? "Save our answer" : "Save note"}
              </button>
            </div>
          </div>
        )}
      </div>
    </li>
  );
}
