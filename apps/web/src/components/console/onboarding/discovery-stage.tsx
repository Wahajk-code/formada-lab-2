"use client";
/* eslint-disable @typescript-eslint/no-explicit-any -- agent outputs are schema-checked JSON */

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, useTransition } from "react";

import {
  addDiscoveryJoin,
  applyCardChanges,
  askClient,
  answerDiscoveryQuestion,
  askWorkspaceAI,
  discoveryChanges,
  editDiscoveryCard,
  lockDiscoveryCard,
  removeDiscoveryJoin,
  addDiscoveryLink,
  reviseDiscoverySection,
  runDiscoveryCheck,
  saveNote,
  setIssueDecision,
  suggestCardChanges,
} from "@/app/console-actions";
import { AddJoin, CardBar, CardEditor, ChangeReview, GroupBar, type CardCtx } from "@/components/console/onboarding/card-tools";
import { ChatJump } from "@/components/console/onboarding/chat-jump";
import { appendTurns, truncateTurns, useChatTurns } from "@/lib/chat-store";
import { DISCOVERY_HELP } from "@/lib/chat-help";
import { contextOf, idsToSend, missingNote, questionWithMentions, type ChatCommand, type SlashCommand } from "@/lib/mentions";
import { cardId, cardList, groupIndex, type CardSuggestion } from "@/lib/discovery-cards";
import { ContextBenchmark } from "@/components/console/onboarding/context-benchmark";
import { ViewDiagram } from "@/components/console/onboarding/view-diagram";
import { EngineerChat } from "@/components/console/onboarding/engineer-chat";
import { cn } from "@/lib/utils";
import { CoverageRow, FullGuide, IssueRow, QuestionRow } from "@/components/console/onboarding/full-guide";
import { fmt, humanName, makeNamer, Section, Status, Sub } from "@/components/console/onboarding/review-kit";
import { Icon, type IconName } from "@/components/ui/icon";
import type { AssistantTurn } from "@/lib/client-api";
import type { IssueStatus, OnboardingGuide } from "@/lib/console-api";

type Section = "guide" | "relationships" | "gaps";

const SECTIONS: Record<Section, string> = { guide: "Data guide", relationships: "Relationships", gaps: "To resolve" };
const STARTERS: Record<Section, string[]> = {
  guide: ["What is the main table and why?", "Which table holds the stock counts?"],
  relationships: ["Which join needs review?", "How do the tables connect?"],
  gaps: ["Why is this area missing?", "What should we ask the customer?"],
};
const SLASH: SlashCommand[] = [
  { name: "change", hint: "Have the AI change what you attached. Locked cards it names open after you confirm.", args: "<what should change>" },
  { name: "lock", hint: "Lock what you attached" },
  { name: "unlock", hint: "Unlock what you attached" },
  { name: "remove", hint: "Remove an attached relationship or link" },
  {
    name: "check",
    hint: "Run a read-only check on the customer's warehouse",
    options: [
      { value: "unmatched", hint: "Which sold items have no stock row, and how much they sell" },
      { value: "values", hint: "The most common values of one field: /check values TABLE.FIELD" },
    ],
  },
  { name: "diff", hint: "What changed since the previous scan" },
  { name: "note", hint: "Save a decision that every later run and step follows", args: "<the decision>" },
  { name: "answer", hint: "Answer the attached question yourself, on the client's behalf", args: "<the answer>" },
  { name: "ask", hint: "Send a question to the client", args: "<the question>" },
];
// Where each kind of card lives, and where the chat's sources point.
const TAB_OF_PREFIX: Record<string, Section> = { o: "guide", t: "guide", v: "guide", f: "guide", j: "relationships", l: "relationships", i: "gaps", c: "gaps", q: "gaps" };
const SOURCE_TARGET: Record<string, { tab: Section; el?: string }> = {
  "data_guide.quality_issues": { tab: "gaps", el: "rv-issues" },
  "data_guide.questions": { tab: "gaps", el: "rv-questions" },
  "data_guide.coverage": { tab: "gaps", el: "rv-coverage" },
  "data_guide.item_code_matches": { tab: "guide", el: "rv-overlap" },
  "data_guide.semantic_views": { tab: "guide" },
  "data_guide.tables": { tab: "guide" },
  links: { tab: "relationships", el: "rv-view-diagram" },
  warehouse_profile: { tab: "guide" },
};
const schemaOf = (t: string) => {
  const parts = t.split(".");
  return parts.length > 1 ? parts[parts.length - 2] : "SOURCE";
};
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

function PanelTitle({ title, description, icon, extra }: { title: string; description?: string; icon: IconName; extra?: React.ReactNode }) {
  return (
    <div className="stage-panel-heading">
      <span className="stage-heading-icon">
        <Icon name={icon} size={19} />
      </span>
      <div>
        <h3>{title}</h3>
        {description && <p>{description}</p>}
      </div>
      {extra}
    </div>
  );
}

type TableRow = {
  table: string;
  schema: string;
  kind: string;
  grain: string;
  purpose: string;
  keys: string[];
  joins: { column: string; references_table: string; references_column: string; confidence: string }[];
  rows: number;
  columns: { column: string; fill_pct: number | null }[];
};


/** Measured facts the chat can be given with @ (read-only). Ids match `domain/discovery_cards.fact`. */
function factList(guide: OnboardingGuide | null): { id: string; label: string }[] {
  if (!guide) return [];
  const found: { id: string; label: string }[] = [];
  found.push({ id: "f:benchmark", label: "Does the AI have the right context? (checked by code)" });
  if ((guide.time_profile?.dates.length ?? 0) > 1) found.push({ id: "f:history", label: "The main table over time" });
  for (const c of guide.categories ?? [])
    if (/audit|source|origin|backfill|carried/i.test(c.column) && c.values.length > 1) found.push({ id: `f:rows:${c.column}`, label: `Where the rows come from (${c.column})` });
  const seen = new Set<string>();
  for (const v of guide.semantic_views ?? [])
    for (const t of v.tables)
      if (!seen.has(t.table)) {
        seen.add(t.table);
        found.push({ id: `f:vtable:${t.table}`, label: `${humanName(t.table)} (customer view)` });
      }
  for (const a of ["sales", "inventory", "purchasing", "shared"]) found.push({ id: `f:links:${a}`, label: `${cap(a)} links (customer views)` });
  if ((guide.key_overlaps ?? []).length) found.push({ id: "f:overlap", label: "Cross-checks between areas" });
  return found;
}

// ---------------------------------------------------------------------------------------------
// The stage
// ---------------------------------------------------------------------------------------------

export function DiscoveryStage({
  out,
  guide,
  workspaceId,
  stepId,
  can,
  actions,
}: {
  out: any;
  guide: OnboardingGuide | null;
  workspaceId: string;
  stepId: string;
  can: boolean;
  /** The step's own actions (instructions, mark complete, run again): after the review, before the chat. */
  actions?: React.ReactNode;
}) {
  const router = useRouter();
  const [section, setSection] = useState<Section>("guide");
  // The conversation is saved in this browser per tab, until onboarding is done.
  const chat = useChatTurns(workspaceId);
  const [pending, setPending] = useState("");
  const [thinking, setThinking] = useState(false);
  const [sent, setSent] = useState<Set<string>>(new Set());
  const [mentioned, setMentioned] = useState<string[]>([]);
  // Attachments the person removed from the conversation's context.
  const [dropped, setDropped] = useState<string[]>([]);
  const context = useMemo(() => contextOf(chat.turns, dropped), [chat.turns, dropped]);
  const [editing, setEditing] = useState<string | null>(null);
  const [saved, setSaved] = useState<{ stepId: string; data: CardSuggestion } | null>(null);
  // A new version of the proposal (an edit, a lock, a rerun) makes an old suggestion stale.
  const suggestion = saved && saved.stepId === stepId ? saved.data : null;
  const setSuggestion = (data: CardSuggestion | null) => setSaved(data ? { stepId, data } : null);
  const [applying, setApplying] = useState(false);
  const [busy, start] = useTransition();
  // The card or block whose lock is changing right now: its button shows the work, and it ends when
  // the new version of the guide arrives (or after a while, so a failure never leaves it spinning).
  const [pendingLock, setPendingLock] = useState<{ id: string; lock: boolean } | null>(null);
  const unlocked = new Set<string>(out.unlocked_cards ?? []);
  const groups = useMemo(() => groupIndex(out), [out]);
  const cardRefs = useMemo(() => cardList(out), [out]);
  // How many cards of each tab are open for changes (everything else is locked).
  const openIn = (key: Section) => (groups[`g:section:${key}`]?.members ?? []).filter((m) => unlocked.has(m)).length;
  const totalIn = (key: Section) => groups[`g:section:${key}`]?.members.length ?? 0;
  const openCount = openIn(section);
  const everythingLocked = openCount === 0;
  const facts = useMemo(() => factList(guide), [guide]);
  // Done once the new guide shows the state that was asked for. Until then the button works; the
  // clean-up runs in a timer, so a failure can never leave it spinning for good.
  const lockDone = (() => {
    if (!pendingLock) return false;
    const members = groups[pendingLock.id]?.members ?? [pendingLock.id];
    const now = members.filter((m) => unlocked.has(m)).length;
    return pendingLock.lock ? now === 0 : now === members.length;
  })();
  const pendingNow = pendingLock && !lockDone ? pendingLock : null;
  useEffect(() => {
    if (!pendingLock) return;
    const t = window.setTimeout(() => setPendingLock(null), lockDone ? 0 : 15000);
    return () => window.clearTimeout(t);
  }, [pendingLock, lockDone]);
  const mentions = mentioned.filter((id) => id in groups || cardRefs.some((c) => c.id === id) || facts.some((f) => f.id === id) || /^f:(vfield|column):/.test(id));
  // Measured facts can be asked about, never changed: only cards count as changes.
  const editable = mentions.filter((id) => !id.startsWith("f:"));
  const mention = (id: string) => setMentioned((cur) => (cur.includes(id) || cur.length >= 8 ? cur : [...cur, id]));
  const cards: CardCtx = {
    can,
    unlocked,
    groups,
    mentioned: new Set(mentions),
    busy,
    pending: pendingNow,
    issueStatus: out.issue_status ?? {},
    questionAnswers: out.question_answers ?? {},
    onAnswerQuestion: async (id, answer) => {
      const res = await answerDiscoveryQuestion(workspaceId, stepId, id, answer);
      if (res.ok) router.refresh();
      return res.ok ? null : res.error;
    },    onIssueStatus: async (id, status, note) => {
      const res = await setIssueDecision(workspaceId, stepId, id, status as IssueStatus, note);
      if (res.ok) router.refresh();
      return res.ok ? null : res.error;
    },
    editing,
    setEditing,
    tables: (out.tables as any[]).map((t) => t.table),
    viewTables: (guide?.semantic_views ?? []).flatMap((v) => v.tables.map((t) => t.table)),
    onAddLink: async (body) => {
      const res = await addDiscoveryLink(workspaceId, stepId, body);
      if (res.ok) router.refresh();
      return res.ok ? null : res.error;
    },
    onLock: (id, lock) => {
      setPendingLock({ id, lock });
      void lockDiscoveryCard(workspaceId, stepId, id, lock).then((res) => {
        if (res.ok) router.refresh();
        else setPendingLock(null);
      });
    },
    onMention: mention,
    onExplain: (id) => explain(id),
    onRemove: async (id) => {
      const res = await removeDiscoveryJoin(workspaceId, stepId, id);
      if (res.ok) router.refresh();
      return res.ok ? null : res.error;
    },
    onAddJoin: async (table, column, refTable, refColumn) => {
      const res = await addDiscoveryJoin(workspaceId, stepId, table, column, refTable, refColumn);
      if (res.ok) router.refresh();
      return res.ok ? null : res.error;
    },
    onSave: async (id, fields) => {
      const res = await editDiscoveryCard(workspaceId, stepId, id, fields);
      if (res.ok) router.refresh();
      return res.ok ? null : res.error;
    },
  };

  const profiles = useMemo(() => Object.fromEntries((guide?.profile.tables ?? []).map((t) => [t.table, t])), [guide]);
  const tables: TableRow[] = useMemo(
    () =>
      (out.tables as any[]).map((t) => ({
        table: t.table,
        schema: schemaOf(t.table),
        kind: t.kind,
        grain: t.grain,
        purpose: t.purpose,
        keys: t.key_columns ?? [],
        joins: t.joins ?? [],
        rows: profiles[t.table]?.rows ?? 0,
        columns: profiles[t.table]?.columns ?? [],
      })),
    [out.tables, profiles],
  );
  const schemas = [...new Set(tables.map((t) => t.schema))];
  const joinCards = (out.tables as any[]).flatMap((t) =>
    (t.joins ?? []).map((item: any) => ({ id: cardId("join", item, t.table), owner: t.table as string, item })),
  );
  const gaps = (out.coverage as any[]).filter((c) => c.status !== "present");
  const issues = [...(out.quality_issues as any[])].sort((a, b) => "hml".indexOf(a.severity[0]) - "hml".indexOf(b.severity[0]));
  const nameOf = makeNamer(guide?.semantic_views);
  const tested = guide?.tested_joins ?? [];
  const testOf = (owner: string, j: any) =>
    tested.find(
      (x) =>
        x.source.toUpperCase().endsWith(`${String(owner).split(".").pop()}.${j.column}`.toUpperCase()) &&
        x.target.toUpperCase().endsWith(`${String(j.references_table).split(".").pop()}.${j.references_column}`.toUpperCase()),
    );
  const viewCount = guide?.semantic_views?.length ?? 0;
  const viewTables = new Set((guide?.semantic_views ?? []).flatMap((v) => v.tables.map((t) => String(t.base_table ?? t.table).split(".").pop()!.toUpperCase())));
  const ready = (out.coverage as any[]).filter((c) => c.status === "present").length;

  // One conversation for the whole onboarding: each message remembers the page it was written on.
  const scopeName = (s: Section) => `Discovery / ${SECTIONS[s]}`;
  const push = (s: Section, ...more: AssistantTurn[]) => appendTurns(workspaceId, scopeName(s), ...more);
  const labelFor = (id: string) =>
    cardRefs.find((c) => c.id === id)?.label ??
    facts.find((f) => f.id === id)?.label ??
    groups[id]?.label ??
    (/^f:(vfield|column):/.test(id) ? id.replace(/^f:(vfield|column):/, "").split(".").slice(-2).join(".") : undefined);
  const attachedOf = (ids: string[]) => ids.map((id) => ({ id, label: labelFor(id) ?? id }));

  const ask = (text: string, again?: { history: AssistantTurn[]; cards: string[]; attached: { id: string; label: string }[] }) => {
    const s = section;
    const history = again?.history ?? chat.turns;
    const fresh = again?.attached ?? attachedOf(mentions);
    // The new attachments move onto this message; what was attached before stays in context.
    const cardIds = again?.cards ?? idsToSend(
      fresh.map((a) => a.id),
      context,
    );
    setDropped((d) => d.filter((x) => !fresh.some((a) => a.id === x)));
    push(s, { role: "user", text, intent: "ask", cards: cardIds, attached: fresh });
    setThinking(true);
    start(async () => {
      const label = (id: string) => labelFor(id) ?? context.find((c) => c.id === id)?.label;
      const res = await askWorkspaceAI(workspaceId, "discovery", questionWithMentions(text, cardIds, label), history, cardIds);
      if (res.ok && res.data) {
        const { answer, sources, grounded, unverified } = res.data;
        const note = missingNote(cardIds, res.data.mentions_missing, label);
        push(s, { role: "assistant", text: note ? `${answer}\n\n${note}` : answer, check: { sources, grounded, unverified } });
      } else push(s, { role: "assistant", text: res.ok ? "No answer." : res.error });
      setThinking(false);
    });
  };

  // Changes only ever touch cards, never measured facts, and the team approves each one.
  const rerun = (text: string, again?: { cards: string[]; attached?: { id: string; label: string }[]; unlock?: boolean }) => {
    const s = section;
    const cardIds = (again?.cards ?? editable).filter((id) => !id.startsWith("f:") && !id.startsWith("m:"));
    const shown = again?.attached ?? attachedOf(cardIds);
    setPending(text);
    if (cardIds.length) {
      // Only the cards named with @ may change, and the team approves each change.
      start(async () => {
        const res = await suggestCardChanges(workspaceId, stepId, cardIds, text, Boolean(again?.unlock));
        push(
          s,
          { role: "user", text, intent: "suggest", cards: cardIds, attached: shown },
          {
            role: "assistant",
            text: res.ok
              ? res.data!.changes.length
                ? `I suggest ${res.data!.changes.length} ${res.data!.changes.length === 1 ? "change" : "changes"}. Nothing is saved until you apply them.${
                    res.data!.will_unlock?.length ? ` ${res.data!.will_unlock.length === 1 ? "1 of those cards is" : `${res.data!.will_unlock.length} of those cards are`} locked: applying opens ${res.data!.will_unlock.length === 1 ? "it" : "them"} once you confirm below.` : ""
                  }`
                : "I found nothing to change on those cards."
              : res.error,
          },
        );
        if (res.ok) setSuggestion(res.data!);
        setPending("");
      });
      return;
    }
    start(async () => {
      const res = await reviseDiscoverySection(workspaceId, stepId, s, text);
      push(
        s,
        { role: "user", text, intent: "revise" },
        {
          role: "assistant",
          text: res.ok
            ? `Updated the ${SECTIONS[s].toLowerCase()} section. The other sections were not changed. Review it before completing discovery.`
            : res.error,
        },
      );
      setPending("");
      if (res.ok) router.refresh();
    });
  };

  // "/change ...": the AI is authorised to propose the change, whatever it thinks of it. It acts on
  // what is attached to this message, else on what is still in the conversation's context.
  const change = (text: string) => {
    const s = section;
    const named = mentions.length ? mentions : context.map((c) => c.id);
    const target = named.filter((id) => !id.startsWith("f:") && !id.startsWith("m:"));
    const say = (reply: string) => {
      push(s, { role: "user", text: `/change ${text}`.trim(), intent: "revise", attached: attachedOf(named) }, { role: "assistant", text: reply });
    };
    if (!text) return say("Say what should change after /change, for example: /change mark receipts as ready.");
    if (!target.length && named.length) return say("What is attached cannot be changed here: facts are measured from the warehouse, and mapping links change on the Mapping step. Attach a card to change it.");
    if (!target.length) return say("Nothing is attached, so there is nothing for me to change. Attach the card with @ (locked cards are fine: I will ask before opening them), then send /change again.");
    rerun(text, { cards: target, attached: attachedOf(target), unlock: true });
  };

  // One click: attach the item and ask for a plain-words explanation of it.
  const explain = (id: string) => ask("Explain this in plain words: what it is, why it matters, and what I should check.", { history: chat.turns, cards: idsToSend([id], context), attached: attachedOf([id]) });

  // "/lock", "/unlock", "/remove": the same actions as the card buttons, on what is attached (or still in
  // the context). No AI: it is done, and the reply says exactly what happened.
  const command = (cmd: ChatCommand, rest: string) => {
    const named = mentions.length ? mentions : context.map((c) => c.id);
    const ids = named.filter((id) => !id.startsWith("f:")).slice(0, 8);
    const typed = `/${cmd}${rest ? ` ${rest}` : ""}`;
    const say = (reply: string) => push(section, { role: "user", text: typed, intent: "revise", attached: attachedOf(named) }, { role: "assistant", text: reply });
    if (cmd === "confirm") return say("Discovery has nothing to confirm one by one. Unlock a card to change it, or complete the step when you are happy with it. Links are confirmed in Mapping.");
    const reply = (work: () => Promise<string>) => {
      setThinking(true);
      start(async () => {
        const text = await work();
        push(section, { role: "user", text: typed, intent: "ask", attached: attachedOf(named) }, { role: "assistant", text });
        setThinking(false);
      });
    };
    if (cmd === "diff") return reply(async () => {
      const res = await discoveryChanges(workspaceId);
      return res.ok ? res.data!.text : res.error;
    });
    if (cmd === "note") {
      if (!rest) return say("Write the decision after /note, for example: /note Stock rows before March are carried forward: ignore them.");
      return reply(async () => {
        const res = await saveNote(workspaceId, rest, null, "chat");
        router.refresh();
        return res.ok ? `Saved for every later run: "${rest}". It is told to the AI on every run of every step, and you can remove it under the instructions box.` : res.error;
      });
    }
    if (cmd === "answer") {
      const target = named.filter((n) => n.startsWith("q:"));
      if (target.length !== 1) return say(target.length ? "Attach one question at a time, then send /answer again." : "Attach the question you are answering with @, then send /answer and the answer.");
      if (!rest) return say("Write the answer after /answer, for example: /answer The unmatched items are gift cards and drop-ship items.");
      return reply(async () => {
        const res = await answerDiscoveryQuestion(workspaceId, stepId, target[0], rest);
        router.refresh();
        return res.ok ? `Answered: ${labelFor(target[0]) ?? "the question"}. It is kept with your name, shown on the question, and told to the AI on the next run.` : res.error;
      });
    }
    if (cmd === "ask") {
      if (!rest) return say("Write the question after /ask, for example: /ask What are the items that are sold but have no stock row?");
      return reply(async () => {
        const res = await askClient(workspaceId, "discovery", rest.slice(0, 120), rest);
        router.refresh();
        return res.ok ? "Sent to the client. You can follow it in the Questions panel." : res.error;
      });
    }
    if (cmd === "check") {
      const [kind, field] = rest.split(/\s+/);
      if (!kind) return say("Say which check: /check unmatched (sold items with no stock row), or /check values TABLE.FIELD (the most common values of a field).");
      const attachedTable = named.find((n) => n.startsWith("f:vtable:"))?.slice("f:vtable:".length);
      const args: Record<string, string> = kind === "values" ? { field: field ?? "", fact: attachedTable ?? "" } : {};
      return reply(async () => {
        const res = await runDiscoveryCheck(workspaceId, stepId, kind, args);
        router.refresh();
        return res.ok ? res.data!.text : res.error;
      });
    }
    if (!can) return say("This step cannot be changed right now: it is complete, or it has no open proposal.");
    if (!ids.length && named.length) return say(`What is attached is measured from the warehouse (a fact), so it cannot be ${cmd === "remove" ? "removed" : `${cmd}ed`}. Attach a card, then send /${cmd} again.`);
    if (!ids.length) return say(`Attach what you want to ${cmd} with @, then send /${cmd} again.`);
    setThinking(true);
    start(async () => {
      const done: string[] = [];
      const failed: string[] = [];
      for (const id of ids) {
        const name = labelFor(id) ?? context.find((c) => c.id === id)?.label ?? id;
        if (cmd === "remove" && !(id.startsWith("l:") || id.startsWith("j:"))) {
          failed.push(`${name}: only a link or a relationship can be removed`);
          continue;
        }
        const res = cmd === "remove" ? await removeDiscoveryJoin(workspaceId, stepId, id) : await lockDiscoveryCard(workspaceId, stepId, id, cmd === "lock");
        if (res.ok) done.push(name);
        else failed.push(`${name}: ${res.error}${cmd === "remove" && /locked/.test(res.error) ? " (send /unlock first)" : ""}`);
      }
      const verb = { lock: "Locked", unlock: "Unlocked", remove: "Removed" }[cmd as "lock" | "unlock" | "remove"];
      push(
        section,
        { role: "user", text: typed, intent: "revise", cards: ids, attached: attachedOf(named) },
        { role: "assistant", text: [done.length ? `${verb}: ${done.join(", ")}.` : "", failed.length ? `Not done: ${failed.join("; ")}.` : ""].filter(Boolean).join(" ") },
      );
      setThinking(false);
      router.refresh();
    });
  };

  // Edit a question in place: ask it again from that message on, and clear what came after it.
  const resend = (index: number, text: string) => {
    const earlier = chat.turns[index];
    if (!earlier) return;
    const history = chat.turns.slice(0, index);
    const cardIds = earlier.cards ?? [];
    truncateTurns(workspaceId, "", index);
    setSuggestion(null);
    if (earlier.intent === "suggest") rerun(text, { cards: cardIds, attached: earlier.attached });
    else ask(text, { history, cards: cardIds, attached: earlier.attached ?? [] });
  };

  const applySuggestion = (picked: CardSuggestion["changes"], confirmLarge: boolean) => {
    if (!suggestion) return;
    setApplying(true);
    void applyCardChanges(
      workspaceId,
      stepId,
      picked.map((c) => ({ card_id: c.card_id, field: c.field, value: c.after })),
      suggestion.note,
      confirmLarge,
      (suggestion.will_unlock ?? []).map((u) => u.card_id).filter((id) => picked.some((c) => c.card_id === id)),
    ).then((res) => {
      setApplying(false);
      push(section, {
        role: "assistant",
        text: res.ok ? `Applied ${picked.length} ${picked.length === 1 ? "change" : "changes"}. Review the cards, and lock the ones that are right.` : res.error,
      });
      if (res.ok) {
        setSuggestion(null);
        router.refresh();
      }
    });
  };

  const setAll = (lock: boolean) => {
    const id = `g:section:${section}`;
    setPendingLock({ id, lock });
    void lockDiscoveryCard(workspaceId, stepId, id, lock).then((res) => {
      if (res.ok) router.refresh();
      else setPendingLock(null);
    });
  };
  const allBusy = pendingNow?.id === `g:section:${section}`;

  // Take the person to what a chip or a source points at, and light it up. The tab changes first, and
  // the line is looked for until it is on the page.
  const jumpTo = ({ id, source }: { id?: string; source?: string }) => {
    let tab: Section = section;
    let el: string | null = null;
    if (id) {
      if (id.startsWith("g:")) {
        const kind = id.split(":")[1];
        tab = kind === "joins" || kind === "links" ? "relationships" : kind === "questions" || kind === "coverage" || kind === "issues" ? "gaps" : "guide";
      } else tab = TAB_OF_PREFIX[id[0]] ?? section;
      if (id.startsWith("f:links") || id === "f:overlap") tab = "guide";
    } else if (source) {
      const t = SOURCE_TARGET[source] ?? (source.startsWith("data_guide") ? { tab: "guide" as Section } : null);
      if (!t) return;
      tab = t.tab;
      el = t.el ?? null;
    }
    setSection(tab);
    let tries = 0;
    const find = () => {
      const target = id ? document.querySelector(`[data-card-id="${CSS.escape(id)}"]`) : el ? document.getElementById(el) : document.querySelector(".discovery-workbench");
      const box = target ? (id ? (target.closest(".card-hover, .rv-item, .rv-block, article, li, tr") ?? target.parentElement) : target) : null;
      if (box) {
        const calm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
        box.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "center" });
        box.classList.remove("jump-flash");
        void (box as HTMLElement).offsetWidth; // restart the animation when it is used twice in a row
        box.classList.add("jump-flash");
        window.setTimeout(() => box.classList.remove("jump-flash"), 2800);
      } else if (tries++ < 14) window.setTimeout(find, 90);
    };
    window.setTimeout(find, 70);
  };

  return (
    <>
      <section className="stage-panel stage-content-panel discovery-workbench">
        <PanelTitle title="Discovery review" icon="database" />
        <div className="rv-scan">
          <span className="rv-scan-db">
            <Icon name="database" size={16} />
            <b>{guide?.profile.database ?? "Warehouse"}</b>
          </span>
          {tables.length > 0 && (
            <span>
              <b>{tables.length}</b> {tables.length === 1 ? "table" : "tables"} read directly{schemas.length > 1 ? ` in ${schemas.length} schemas` : ""}
            </span>
          )}
          {viewCount > 0 && (
            <span>
              <b>{viewCount}</b> customer {viewCount === 1 ? "view" : "views"}
              {viewTables.size > 0 && ` with ${viewTables.size} tables`}
            </span>
          )}
          <span>
            <b>{ready}</b> of {out.coverage.length} kinds of data ready
          </span>
        </div>
        <div className="stage-segmented discovery-sections" role="group" aria-label="Discovery sections">
          {(Object.keys(SECTIONS) as Section[]).map((key) => (
            <button key={key} type="button" aria-pressed={section === key} onClick={() => setSection(key)}>
              {SECTIONS[key]}
              {openIn(key) > 0 && (
                <span className="tab-open" title={`${openIn(key)} cards open for changes`}>
                  {openIn(key)}
                </span>
              )}
            </button>
          ))}
        </div>
        <div className={cn("lock-bar", everythingLocked ? "locked" : "open")} role="group" aria-label={`${SECTIONS[section]} locks`}>
          <span className="lock-bar-icon">
            <Icon name={everythingLocked ? "lock" : "unlock"} size={20} />
          </span>
          <div className="lock-bar-text">
            <strong>
              {everythingLocked
                ? `${SECTIONS[section]}: everything is locked`
                : `${SECTIONS[section]}: ${openCount} of ${totalIn(section)} cards open for changes`}
            </strong>
          </div>
          {can && totalIn(section) > 0 && (
            <div className="lock-bar-actions">
              <button type="button" className="btn btn-secondary" disabled={busy || allBusy || openCount === totalIn(section)} aria-busy={allBusy && pendingNow?.lock === false} onClick={() => setAll(false)}>
                {allBusy && pendingNow?.lock === false ? <span className="btn-spinner" aria-hidden="true" /> : <Icon name="unlock" size={16} />}
                <span>{allBusy && pendingNow?.lock === false ? "Unlocking…" : "Unlock all"}</span>
              </button>
              <button type="button" className="btn btn-secondary" disabled={busy || allBusy || everythingLocked} aria-busy={allBusy && pendingNow?.lock === true} onClick={() => setAll(true)}>
                {allBusy && pendingNow?.lock === true ? <span className="btn-spinner" aria-hidden="true" /> : <Icon name="lock" size={16} />}
                <span>{allBusy && pendingNow?.lock === true ? "Locking…" : "Lock all"}</span>
              </button>
            </div>
          )}
        </div>

        {section === "guide" && (
          <>
            {out.context_benchmark?.verdict !== "confirmed" && <ContextBenchmark benchmark={out.context_benchmark} cards={cards} />}
            <FullGuide out={out} guide={guide} cards={cards} onResolve={() => setSection("gaps")} />
            {out.context_benchmark?.verdict === "confirmed" && <ContextBenchmark benchmark={out.context_benchmark} cards={cards} />}
          </>
        )}

        {section === "relationships" && (
          <div className="rv">
            <ViewDiagram out={out} guide={guide} cards={cards} />
            <Section icon="network" title="How the directly-read tables join">
              {joinCards.length ? (
                (out.tables as any[])
                  .filter((t) => (t.joins ?? []).length)
                  .map((t) => (
                    <div key={t.table} className="rv-block">
                      <Sub title={nameOf(t.table)} note={`${t.joins.length} ${t.joins.length === 1 ? "join" : "joins"}`} tools={<GroupBar gid={`g:joins:${t.table}`} ctx={cards} />} />
                      <div className="rv-items">
                        {(t.joins as any[]).map((item) => {
                          const id = cardId("join", item, t.table);
                          const test = testOf(t.table, item);
                          const conf = item.confidence === "high" ? "ready" : item.confidence === "low" ? "fail" : "partial";
                          return (
                            <article key={id} className={cn("rv-item rv-join card-hover", unlocked.has(id) && "is-open")}>
                              <div className="rv-join-ends">
                                <span>
                                  <b>{nameOf(t.table)}</b>
                                  <code>{item.column}</code>
                                </span>
                                <Icon name="arrow-right" size={16} />
                                <span>
                                  <b>{nameOf(item.references_table)}</b>
                                  <code>{item.references_column}</code>
                                </span>
                              </div>
                              <div className="rv-join-facts">
                                <Status tone={conf}>{cap(item.confidence)} confidence</Status>
                                {test?.matched_pct != null ? (
                                  <span className={cn("rv-fill", test.matched_pct < 90 && "low")} title="Share of values on the first table that find a match">
                                    <i style={{ ["--p" as string]: `${test.matched_pct}%` }} />
                                    {Math.round(test.matched_pct)}% of values match
                                    {test.orphan_values ? ` · ${fmt.plural(test.orphan_values, "value")} without a match` : ""}
                                  </span>
                                ) : (
                                  <span className="rv-muted">Not tested on the data</span>
                                )}
                              </div>
                              <CardBar id={id} ctx={cards} join />
                              {editing === id && <CardEditor key={id} id={id} kind="join" item={item} ctx={cards} />}
                            </article>
                          );
                        })}
                      </div>
                    </div>
                  ))
              ) : (
                <p className="stage-helper">No joins between directly-read tables.</p>
              )}
              <AddJoin ctx={cards} disabled={busy} />
            </Section>
          </div>
        )}

        {section === "gaps" && (
          <div className="rv">
            <Section
              id="rv-questions"
              icon="message-square"
              title="Questions"
              count={out.questions.length}
              tools={<GroupBar gid="g:questions" ctx={cards} />}
            >
              <div className="rv-items">
                {(out.questions as any[]).map((q) => (
                  <QuestionRow
                    key={q.question}
                    q={q}
                    ctx={cards}
                    action={
                      q.to === "client" && can ? (
                        <button
                          type="button"
                          className="btn btn-secondary"
                          disabled={busy || sent.has(q.question)}
                          onClick={() =>
                            start(async () => {
                              const res = await askClient(workspaceId, "discovery", q.question.slice(0, 120), `${q.question}\n\nWhy we ask: ${q.why}`);
                              if (res.ok) setSent(new Set([...sent, q.question]));
                              router.refresh();
                            })
                          }
                        >
                          <Icon name={sent.has(q.question) ? "check" : "send"} size={16} />
                          <span>{sent.has(q.question) ? "Sent" : "Send to the customer"}</span>
                        </button>
                      ) : undefined
                    }
                  />
                ))}
                {!out.questions.length && <p className="stage-helper">No open questions.</p>}
              </div>
            </Section>
            <Section id="rv-coverage" icon="target" title="Data we do not fully have" count={gaps.length}>
              {gaps.length ? (
                <ul className="rv-covs">
                  {gaps.map((g) => (
                    <CoverageRow key={g.family} c={g} ctx={cards} />
                  ))}
                </ul>
              ) : (
                <p className="stage-helper">Every kind of data has a source.</p>
              )}
            </Section>
            <Section
              id="rv-issues"
              icon="danger-circle"
              title="Issues that change the numbers"
              count={issues.filter((q) => q.severity !== "low").length}
            >
              <div className="rv-items">
                {issues
                  .filter((q) => q.severity !== "low")
                  .map((q) => (
                    <IssueRow key={q.title} q={q} ctx={cards} />
                  ))}
              </div>
              {issues.some((q) => q.severity === "low") && (
                <p className="stage-helper">{issues.filter((q) => q.severity === "low").length} low issues are in the data guide, under their area.</p>
              )}
            </Section>
          </div>
        )}
      </section>

      {actions}

      <section className="stage-panel stage-content-panel discovery-assistant">
        <EngineerChat
          scope={`Discovery / ${SECTIONS[section]}`}
          turns={chat.turns}
          onClear={chat.clear}
          onResend={resend}
          pending={pending}
          thinking={thinking}
          emptyTitle="What would you like to review?"
          intro="Ask a follow-up about this section. You can also rerun it with a correction."
          placeholder="Ask a question or describe a correction…"
          starters={STARTERS[section]}
          rerun={
            can
              ? {
                  disabled: busy || (!editable.length && everythingLocked),
                  locked: !editable.length && everythingLocked,
                  label: editable.length ? `Suggest changes to ${editable.length} ${editable.length === 1 ? "mention" : "mentions"}` : undefined,
                  hint: editable.length
                    ? "Only the cards you mention can change, and only the unlocked ones. You approve every change."
                    : everythingLocked
                      ? "Everything in this tab is locked. You can still ask questions."
                      : `A rerun changes only the ${openCount} open ${openCount === 1 ? "card" : "cards"}. Mention cards or blocks with @ to change only those.`,
                }
              : null
          }
          mentionables={[
            ...Object.entries(groups)
              .filter(([gid]) => !gid.startsWith("g:section:"))
              .map(([gid, g]) => ({ id: gid, label: `${g.label} (${g.members.length})`, kind: "block", locked: !g.members.some((m) => unlocked.has(m)) })),
            ...cardRefs.map((c) => ({ id: c.id, label: c.label, kind: c.kind, locked: c.locked })),
            ...facts.map((f) => ({ id: f.id, label: f.label, kind: "fact", locked: false, note: "Measured from the warehouse: read-only" })),
          ]}
          mentions={mentions}
          onMentions={setMentioned}
          extra={suggestion ? <ChangeReview suggestion={suggestion} applying={applying} onApply={applySuggestion} onDiscard={() => setSuggestion(null)} /> : undefined}
          onAsk={(text) => ask(text)}
          onRerun={rerun}
          onChange={change}
          commands={["lock", "unlock", "remove", "check", "diff", "note", "answer", "ask"]}
          slash={SLASH}
          help={DISCOVERY_HELP}
          onJump={jumpTo}
          onAskClient={async (text) => {
            const res = await askClient(workspaceId, "discovery", text.slice(0, 120), text);
            router.refresh();
            return res.ok ? null : res.error;
          }}
          onAnswer={
            context.filter((c) => c.id.startsWith("q:")).length === 1
              ? async (text) => {
                  const target = context.find((c) => c.id.startsWith("q:"))!.id;
                  const res = await answerDiscoveryQuestion(workspaceId, stepId, target, text);
                  if (res.ok) router.refresh();
                  return res.ok ? null : res.error;
                }
              : undefined
          }
          answerLabel={context.find((c) => c.id.startsWith("q:"))?.label}
          onSaveNote={async (text) => {
            const res = await saveNote(workspaceId, text, null, "chat");
            router.refresh();
            return res.ok ? null : res.error;
          }}
          onCommand={command}
          context={context}
          onDropContext={(id) => setDropped((d) => [...d, id])}
        />
      </section>
      <ChatJump count={mentions.length} />
    </>
  );
}
