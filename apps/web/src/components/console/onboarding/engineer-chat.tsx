"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ChatHelp } from "@/components/console/onboarding/chat-help";
import { ChatTurn } from "@/components/console/onboarding/chat-turn";
import { ThinkingMark } from "@/components/console/onboarding/thinking-mark";
import { Icon } from "@/components/ui/icon";
import type { AssistantTurn } from "@/lib/client-api";
import type { ChatHelpContent } from "@/lib/chat-help";
import { CHANGE_WORD, impliedCommand, isChange, looksLikeChange, parseCommand, withoutChangeWord, type ChatCommand, type SlashCommand } from "@/lib/mentions";

export type RerunConfig = {
  disabled: boolean;
  locked: boolean;
  hint: string;
  label?: string;
};

type Props = {
  /** "Discovery / Data guide": shown under the title. */
  scope: string;
  turns: AssistantTurn[];
  /** The instruction being applied right now, shown as a pending exchange. */
  pending: string;
  /** True while an answer is being fetched (no instruction text to show). */
  thinking: boolean;
  emptyTitle: string;
  intro: string;
  placeholder: string;
  starters: string[];
  rerun?: RerunConfig | null;
  onAsk: (text: string) => void;
  onRerun?: (text: string) => void;
  /** Cards the user can name with @ (IDE-style). Optional: other steps do not use it. */
  mentionables?: Mentionable[];
  mentions?: string[];
  onMentions?: (ids: string[]) => void;
  /** Rendered after the last message: the review of changes the assistant suggests. */
  extra?: React.ReactNode;
  /** Forget the saved conversation (it is kept until onboarding is done). */
  onClear?: () => void;
  /** Ask again with an edited message, from that message on (the messages below are cleared). */
  onResend?: (index: number, text: string) => void;
  /** What was attached earlier and still counts as context (not in the input any more). */
  context?: { id: string; label: string }[];
  onDropContext?: (id: string) => void;
  /** The message started with /change: the AI is authorised to propose the change. */
  onChange?: (text: string) => void;
  /** Direct commands (/confirm, /lock, /unlock, /remove) this page supports; they act on what is attached. */
  commands?: ChatCommand[];
  onCommand?: (cmd: ChatCommand, rest: string) => void;
  /** What the "/" menu offers, like the command menu of a code editor. */
  slash?: SlashCommand[];
  /** Take the person to what a chip or a source points at, and light it up. */
  onJump?: (target: { id?: string; source?: string }) => void;
  onAskClient?: (text: string) => Promise<string | null>;
  onSaveNote?: (text: string) => Promise<string | null>;
  /** Record a reply as our answer to the question that is in the conversation's context (only one is). */
  onAnswer?: (text: string) => Promise<string | null>;
  answerLabel?: string;
  /** A "How to use" window beside the message box: the commands, what they do, and examples. */
  help?: ChatHelpContent;
};

/** `note` replaces the chip's hover text (for example "Measured: read-only"). */
export type Mentionable = { id: string; label: string; kind: string; locked: boolean; note?: string };

/** The engineering assistant (Formada.AI design, engineer-chat): ask about the section, or
 * rerun just that section with a correction. */
export function EngineerChat(props: Props) {
  const [expanded, setExpanded] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = dialog.current;
    if (!d) return;
    if (expanded && !d.open) d.showModal();
    if (!expanded && d.open) d.close();
  }, [expanded]);
  // Keep the draft when the view changes between inline and full screen.
  const [draft, setDraft] = useState("");
  const shared = { ...props, draft, setDraft };
  return (
    <>
      <div id="engineer-chat" data-engineer-chat hidden={expanded}>
        <Chat {...shared} expanded={false} onView={() => setExpanded(true)} />
      </div>
      <dialog
        ref={dialog}
        className="engineer-chat-dialog"
        aria-labelledby="engineer-chat-title"
        onClose={() => setExpanded(false)}
      >
        {expanded && <Chat {...shared} expanded onView={() => setExpanded(false)} />}
      </dialog>
    </>
  );
}

function Chat({
  scope,
  turns,
  pending,
  thinking,
  emptyTitle,
  intro,
  placeholder,
  starters,
  rerun,
  onAsk,
  onRerun,
  mentionables = [],
  mentions = [],
  onMentions,
  extra,
  onClear,
  onResend,
  context = [],
  onDropContext,
  onChange,
  commands = [],
  onCommand,
  slash = [],
  onJump,
  onAskClient,
  onSaveNote,
  onAnswer,
  answerLabel,
  help,
  draft,
  setDraft,
  expanded,
  onView,
}: Props & { draft: string; setDraft: (v: string) => void; expanded: boolean; onView: () => void }) {
  const scroll = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const busy = Boolean(pending) || thinking;
  const hasConversation = turns.length > 0 || busy || Boolean(extra);
  const follow = useCallback(() => {
    const el = scroll.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, []);
  const [picker, setPicker] = useState<{ query: string; start: number; end: number; index: number } | null>(null);
  // A message that reads as an order to change something is not sent as a question: the chat cannot
  // change anything from a plain message. The person chooses to send it as a change or as a question.
  const [offer, setOffer] = useState<{ text: string; cmd: "change" | ChatCommand } | null>(null);
  const sendOffer = (asCommand: boolean) => {
    if (offer == null) return;
    const { text, cmd } = offer;
    setOffer(null);
    setDraft("");
    if (asCommand && cmd === "change" && onChange) onChange(text);
    else if (asCommand && cmd !== "change" && onCommand) onCommand(cmd, text);
    else onAsk(text);
    onMentions?.([]);
  };
  const byId = new Map(mentionables.map((m) => [m.id, m]));
  // The "/" menu: command names while one is being typed, then the choices that can follow it.
  const [slashAt, setSlashAt] = useState(0);
  const [slashOff, setSlashOff] = useState(false);
  const slashList: { insert: string; name: string; hint: string }[] = (() => {
    if (!slash.length || slashOff) return [];
    const typing = /^\/([a-z-]*)$/i.exec(draft);
    if (typing)
      return slash
        .filter((c) => c.name.startsWith(typing[1].toLowerCase()))
        .map((c) => ({ insert: `/${c.name} `, name: `/${c.name}`, hint: `${c.hint}${c.args ? `  ${c.args}` : ""}` }));
    const arg = /^\/([a-z-]+)\s+(\S*)$/i.exec(draft);
    const cmd = arg ? slash.find((c) => c.name === arg[1].toLowerCase()) : undefined;
    if (arg && cmd?.options)
      return cmd.options
        .filter((o) => o.value.startsWith(arg[2].toLowerCase()) && o.value !== arg[2].toLowerCase())
        .map((o) => ({ insert: `/${cmd.name} ${o.value} `, name: o.value, hint: o.hint }));
    return [];
  })();
  const chooseSlash = (item: { insert: string }) => {
    setDraft(item.insert);
    setSlashOff(false);
    setSlashAt(0);
  };
  const [confirmClear, setConfirmClear] = useState(false);
  const clearDialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = clearDialog.current;
    if (!d) return;
    if (confirmClear && !d.open) d.showModal();
    if (!confirmClear && d.open) d.close();
  }, [confirmClear]);
  const options = picker
    ? mentionables
        .filter((m) => !mentions.includes(m.id) && `${m.kind} ${m.label}`.toLowerCase().includes(picker.query.toLowerCase()))
        .slice(0, 8)
    : [];
  const choose = (m: Mentionable) => {
    if (!picker || !onMentions) return;
    setDraft(`${draft.slice(0, picker.start)}${draft.slice(picker.end)}`.replace(/ {2,}/g, " "));
    if (mentions.length < 8) onMentions([...mentions, m.id]);
    setPicker(null);
  };
  const watch = (value: string, caret: number) => {
    if (!onMentions || !mentionables.length) return;
    const found = /(^|\s)@([^\s@]*)$/.exec(value.slice(0, caret));
    setPicker(found ? { query: found[2], start: caret - found[2].length - 1, end: caret, index: 0 } : null);
  };
  useEffect(() => {
    const el = scroll.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns.length, busy]);

  const submit = (intent: "ask" | "rerun") => {
    const text = draft.trim();
    if (!text || busy) return;
    if (intent === "rerun" && (!rerun || rerun.disabled || !onRerun)) return;
    const typed = parseCommand(text);
    if (intent === "ask" && typed && onCommand && commands.includes(typed.cmd)) {
      setDraft("");
      onCommand(typed.cmd, typed.rest);
      onMentions?.([]);
      return;
    }
    const implied = impliedCommand(text);
    if (intent === "ask" && implied && onCommand && commands.includes(implied)) {
      setOffer({ text, cmd: implied });
      return;
    }
    if (intent === "ask" && onChange && looksLikeChange(text)) {
      setOffer({ text, cmd: "change" });
      return;
    }
    setDraft("");
    // What was attached moves onto the message that is sent, so the input starts clean. It stays in
    // the conversation's context (see `context`).
    if (intent === "ask" && onChange && isChange(text)) onChange(withoutChangeWord(text));
    else if (intent === "rerun") onRerun?.(text);
    else onAsk(text);
    onMentions?.([]);
  };

  return (
    <section className={`engineer-chat${expanded ? " is-expanded" : ""}`} aria-label="Engineering assistant">
      <header className="engineer-chat-header">
        <span className="engineer-chat-mark" aria-hidden="true">
          <Icon name="sparkles" size={22} />
        </span>
        <div className="engineer-chat-heading">
          <h3 id={expanded ? "engineer-chat-title" : undefined}>Engineering assistant</h3>
          <span>{scope}</span>
        </div>
        <span className="engineer-chat-internal">Internal</span>
        <button
          className="icon-button engineer-chat-view"
          type="button"
          onClick={onView}
          aria-label={expanded ? "Close full-screen conversation" : "Open full-screen conversation"}
          title={expanded ? "Back to setup" : "Open full-screen conversation"}
        >
          <Icon name={expanded ? "x" : "expand"} size={19} />
        </button>
      </header>
      <div className="engineer-chat-scroll" tabIndex={0} aria-label="Conversation" ref={scroll}>
        {hasConversation ? (
          <ol className="engineer-chat-log" role="log" aria-label="Conversation history" aria-live="polite" aria-relevant="additions text">
            {turns.map((t, i) => (
              <ChatTurn key={`${i}:${t.at ?? 0}`} turn={t} canEdit={Boolean(onResend) && !busy && (!t.scope || t.scope === scope)} elsewhere={t.scope && t.scope !== scope ? t.scope : null} onResend={(text) => onResend?.(i, text)} onProgress={follow} onJump={onJump} onAskClient={onAskClient} onSaveNote={onSaveNote} onAnswer={onAnswer} answerLabel={answerLabel} />
            ))}
            {busy && (
              <>
                {pending && (
                  <li className="engineer-turn engineer-turn-user">
                    <article aria-label="Your message">{pending}</article>
                  </li>
                )}
                <li className="engineer-turn engineer-turn-assistant">
                  <span className="engineer-turn-mark" aria-hidden="true">
                    <Icon name="sparkles" size={18} />
                  </span>
                  <article className="engineer-thinking">
                    <strong>Formada assistant</strong>
                    <ThinkingMark label={pending ? "Rerunning this section" : "The assistant is thinking"} />
                  </article>
                </li>
              </>
            )}
            {extra && <li className="engineer-turn engineer-turn-assistant engineer-turn-extra">{extra}</li>}
          </ol>
        ) : (
          <div className="engineer-chat-welcome">
            <div className="engineer-welcome-mark" aria-hidden="true">
              <Icon name="sparkles" size={24} />
            </div>
            <h4>{emptyTitle}</h4>
            <p>{intro}</p>
            <div className="engineer-chat-starters">
              {starters.map((s) => (
                <button key={s} type="button" onClick={() => setDraft(s)}>
                  {s}
                  <Icon name="arrow-up-right" size={15} />
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
      <div className="engineer-chat-bottom">
        <form
          className="engineer-composer"
          onSubmit={(e) => {
            e.preventDefault();
            submit("ask");
          }}
        >
          {context.length > 0 && (
            <div className="mention-chips mention-context" aria-label="Still in the conversation's context">
              <small>In context</small>
              {context.map((c) => (
                <span key={c.id} className="mention-chip is-context" title="Attached earlier. It stays in the conversation until you remove it.">
                  <span aria-hidden="true">@</span>
                  {onJump ? (
                    <button type="button" className="chip-jump" onClick={() => onJump({ id: c.id })} title="Show where this is on the page">
                      {c.label}
                    </button>
                  ) : (
                    c.label
                  )}
                  {onDropContext && (
                    <button type="button" aria-label={`Remove ${c.label} from the context`} onClick={() => onDropContext(c.id)}>
                      <Icon name="x" size={12} />
                    </button>
                  )}
                </span>
              ))}
            </div>
          )}
          {mentions.length > 0 && (
            <div className="mention-chips" aria-label="Cards in this message">
              {mentions.map((id) => {
                const m = byId.get(id);
                return (
                  <span key={id} className={`mention-chip${m?.locked ? " is-locked" : ""}`} title={m?.note ?? (m?.locked ? "Locked: it will not be changed" : "Can be changed")}>
                    <span aria-hidden="true">@</span>
                    {onJump ? (
                      <button type="button" className="chip-jump" onClick={() => onJump({ id })} title="Show where this is on the page">
                        {m?.label ?? id}
                      </button>
                    ) : (
                      (m?.label ?? id)
                    )}
                    {m?.locked && <Icon name="lock" size={12} />}
                    <button type="button" aria-label={`Remove ${m?.label ?? id}`} onClick={() => onMentions?.(mentions.filter((x) => x !== id))}>
                      <Icon name="x" size={12} />
                    </button>
                  </span>
                );
              })}
            </div>
          )}
          {offer != null && (
            <div className="change-offer" role="group" aria-label="Send as a change?">
              <p>
                <Icon name="pen" size={15} />{" "}
                {offer.cmd === "change"
                  ? "That reads as a change. The assistant only reads from a plain message, so it would answer that it cannot do it."
                  : `That reads as /${offer.cmd}. Run it on what you attached? The assistant does not need to think about it.`}
              </p>
              <div className="change-offer-buttons">
                <button type="button" className="btn btn-primary" onClick={() => sendOffer(true)}>
                  <Icon name="check" size={15} /> <span>{offer.cmd === "change" ? "Propose this change" : `Run /${offer.cmd}`}</span>
                </button>
                <button type="button" className="btn btn-secondary" onClick={() => sendOffer(false)}>
                  Ask it as a question
                </button>
                <button type="button" className="btn btn-secondary" onClick={() => setOffer(null)}>
                  Edit the message
                </button>
              </div>
              <small>You see every change before it is applied, and locked cards never change.</small>
            </div>
          )}
          <div className="mention-wrap">
            <textarea
              ref={input}
              aria-label="Message to the engineering assistant"
              name="message"
              rows={2}
              maxLength={1000}
              placeholder={placeholder}
              value={draft}
              onChange={(e) => {
                setDraft(e.target.value);
                setOffer(null);
                setSlashOff(false);
                setSlashAt(0);
                watch(e.target.value, e.target.selectionStart ?? e.target.value.length);
              }}
              onKeyDown={(e) => {
                if (slashList.length) {
                  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                    e.preventDefault();
                    const n = slashList.length;
                    setSlashAt((slashAt + (e.key === "ArrowDown" ? 1 : n - 1)) % n);
                    return;
                  }
                  const chosen = slashList[Math.min(slashAt, slashList.length - 1)];
                  // Enter sends a finished command; Tab, and Enter on a half-typed one, complete it.
                  const finished = slashList.length === 1 && draft.trim() === chosen.name && !chosen.insert.includes("  ");
                  if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && !finished)) {
                    e.preventDefault();
                    chooseSlash(chosen);
                    return;
                  }
                  if (e.key === "Escape") {
                    setSlashOff(true);
                    return;
                  }
                }
                if (picker && options.length) {
                  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                    e.preventDefault();
                    const n = options.length;
                    setPicker({ ...picker, index: (picker.index + (e.key === "ArrowDown" ? 1 : n - 1)) % n });
                    return;
                  }
                  if (e.key === "Enter" || e.key === "Tab") {
                    e.preventDefault();
                    choose(options[Math.min(picker.index, options.length - 1)]);
                    return;
                  }
                }
                if (picker && e.key === "Escape") {
                  setPicker(null);
                  return;
                }
                if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
                e.preventDefault();
                submit("ask");
              }}
            />
            {slashList.length > 0 && (
              <ul className="mention-picker" role="listbox" aria-label="Commands">
                <li className="slash-head" aria-hidden="true">
                  Commands
                </li>
                {slashList.map((c, i) => (
                  <li key={c.insert} role="option" aria-selected={i === slashAt}>
                    <button type="button" className={i === slashAt ? "on" : ""} onMouseDown={(e) => { e.preventDefault(); chooseSlash(c); }} onMouseEnter={() => setSlashAt(i)}>
                      <span className="slash-name">{c.name}</span>
                      <span className="slash-hint">{c.hint}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {picker && (
              <ul className="mention-picker" role="listbox" aria-label="Cards you can mention">
                {options.length ? (
                  options.map((m, i) => (
                    <li key={m.id} role="option" aria-selected={i === picker.index}>
                      <button type="button" className={i === picker.index ? "on" : ""} onMouseDown={(e) => { e.preventDefault(); choose(m); }}>
                        <span className="mention-kind">{m.kind}</span>
                        <span className="mention-name">{m.label}</span>
                        {m.locked && <Icon name="lock" size={12} />}
                      </button>
                    </li>
                  ))
                ) : (
                  <li className="mention-empty">No card matches</li>
                )}
              </ul>
            )}
          </div>
          <div className="engineer-composer-toolbar">
            {help && (
              <ChatHelp
                help={help}
                onTry={(text) => {
                  setDraft(text);
                  window.setTimeout(() => {
                    const el = input.current;
                    if (!el) return;
                    el.focus();
                    el.setSelectionRange(el.value.length, el.value.length);
                  }, 60);
                }}
              />
            )}
            {onMentions && mentionables.length > 0 && (
              <button className="engineer-rerun" type="button" title="Mention a card" onClick={() => { setDraft(`${draft}${draft && !draft.endsWith(" ") ? " " : ""}@`); setPicker({ query: "", start: draft.length + (draft && !draft.endsWith(" ") ? 1 : 0), end: draft.length + (draft && !draft.endsWith(" ") ? 2 : 1), index: 0 }); }}>
                <span aria-hidden="true">@</span>
                <span>Mention</span>
              </button>
            )}
            {rerun && (
              <button
                className="engineer-rerun"
                type="button"
                disabled={rerun.disabled || busy || !draft.trim()}
                onClick={() => submit("rerun")}
              >
                <Icon name="refresh" size={17} />
                <span>{pending ? "Rerunning…" : (rerun.label ?? "Rerun section")}</span>
              </button>
            )}
            <button className="engineer-send" type="submit" aria-label="Send message" title="Send message" disabled={busy || !draft.trim()}>
              <Icon name="arrow-up" size={22} />
            </button>
          </div>
        </form>
        {rerun && (
          <p className="engineer-chat-note">
            <Icon name={rerun.locked ? "lock" : "info-circle"} size={15} />
            <span>{rerun.hint}</span>
          </p>
        )}
        {onChange && (
          <p className="engineer-chat-note">
            <Icon name="pen" size={15} />
            <span>
              Start a message with <b>{CHANGE_WORD}</b> to have the AI change what you attached, whatever it thinks of the change. Locked cards it names are opened once you confirm. You see every change before it is applied.
            </span>
          </p>
        )}
        {onCommand && commands.length > 0 && (
          <p className="engineer-chat-note">
            <Icon name="check" size={15} />
            <span>
              Type <b>/</b> to see every command. Directly: {commands.map((c) => `/${c}`).join(", ")}. No AI is involved, and the reply says what was done.
            </span>
          </p>
        )}
        {onClear && turns.length > 0 && !busy && (
          <p className="engineer-chat-note">
            <Icon name="clock" size={15} />
            <span>This conversation is saved until onboarding is done.</span>
            <button type="button" className="engineer-clear" onClick={() => setConfirmClear(true)}>
              Clear it
            </button>
          </p>
        )}
        <dialog ref={clearDialog} className="confirm-dialog" aria-labelledby="clear-chat-title" onClose={() => setConfirmClear(false)}>
          <form
            method="dialog"
            onSubmit={() => {
              onClear?.();
              setConfirmClear(false);
            }}
          >
            <h4 id="clear-chat-title">Clear this conversation?</h4>
            <p>
              The messages and what you attached are removed from this browser, on every page of the onboarding. Saved notes, decisions on issues and everything you changed on the cards are kept.
            </p>
            <div className="confirm-actions">
              <button type="button" className="btn btn-secondary" onClick={() => setConfirmClear(false)}>
                Keep it
              </button>
              <button type="submit" className="btn btn-primary" autoFocus>
                Clear the conversation
              </button>
            </div>
          </form>
        </dialog>
      </div>
    </section>
  );
}
