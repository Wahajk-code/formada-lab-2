"use client";

import { useEffect, useRef, useState } from "react";

import { Icon } from "@/components/ui/icon";
import type { ChatHelpContent } from "@/lib/chat-help";

/** A "How to use" button for the chat box, and the window it opens: every command and what it does,
 * example conversations, and a few tips. Every example has a button that puts it in the message box. */
export function ChatHelp({ help, onTry }: { help: ChatHelpContent; onTry: (text: string) => void }) {
  const [open, setOpen] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = dialog.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  const use = (text: string) => {
    setOpen(false);
    onTry(text);
  };
  return (
    <>
      <button className="engineer-rerun" type="button" onClick={() => setOpen(true)} title="Commands, what they do, and examples">
        <Icon name="circle-help" size={16} />
        <span>How to use</span>
      </button>
      <dialog
        ref={dialog}
        className="confirm-dialog help-dialog"
        aria-labelledby="chat-help-title"
        onClose={() => setOpen(false)}
        onClick={(e) => {
          if (e.target === dialog.current) setOpen(false); // a click on the backdrop
        }}
      >
        {open && (
          <div className="help-body">
            <header>
              <h4 id="chat-help-title">What the chat can do</h4>
              <button type="button" className="icon-button" aria-label="Close" onClick={() => setOpen(false)}>
                <Icon name="x" size={18} />
              </button>
            </header>
            <p className="help-lead">Ask questions in plain words. Use a command when you want something done. Press “Use” to put an example in the message box, then change it as you like.</p>

            <section aria-label="Commands">
              <h5>Commands</h5>
              <ul className="help-commands">
                {help.commands.map((c) => (
                  <li key={c.name}>
                    <div className="help-command-head">
                      <code>{c.name}</code>
                      <span className={c.ai ? "help-tag is-ai" : "help-tag"}>{c.ai ? "asks the AI" : "no AI"}</span>
                    </div>
                    <p>{c.does}</p>
                    {c.note && <small>{c.note}</small>}
                    <div className="help-try">
                      <code>{c.example}</code>
                      <button type="button" className="btn btn-secondary" onClick={() => use(c.example)}>
                        Use
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            </section>

            <section aria-label="Example conversations">
              <h5>Example conversations</h5>
              <p className="help-lead">These show the shape of a good exchange. The numbers are from one real customer scan.</p>
              {help.examples.map((ex) => (
                <div key={ex.title} className="help-example">
                  <strong>{ex.title}</strong>
                  <small>{ex.why}</small>
                  <ol>
                    {ex.turns.map((t, i) => (
                      <li key={i} className={t.who === "you" ? "help-you" : "help-assistant"}>
                        <span>{t.who === "you" ? "You" : "Assistant"}</span>
                        <p>{t.text}</p>
                        {t.who === "you" && !t.text.startsWith("(") && (
                          <button type="button" className="help-use" onClick={() => use(t.text)} aria-label={`Use: ${t.text.slice(0, 40)}`}>
                            Use
                          </button>
                        )}
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
            </section>

            <section aria-label="Tips">
              <h5>Good to know</h5>
              <ul className="help-tips">
                {help.tips.map((t) => (
                  <li key={t}>{t}</li>
                ))}
              </ul>
            </section>
          </div>
        )}
      </dialog>
    </>
  );
}
