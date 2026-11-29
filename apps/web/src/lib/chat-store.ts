import { useCallback, useEffect, useSyncExternalStore } from "react";

import { archiveChat, keepChatTurns, loadChat, saveChatTurns } from "@/app/console-actions";
import type { AssistantTurn } from "@/lib/client-api";

/**
 * The engineering assistant's conversation, kept in this browser per workspace, so it survives a
 * refresh, leaving the step and coming back. It is ONE conversation for the whole onboarding: the
 * three discovery tabs and mapping share it, and each message remembers the page it was written
 * on.
 *
 * The record lives on the server (`onboarding_chat_turn`): everything is written through to it, in
 * order, and the page loads from it, so the conversation is shared by the team and survives a cleared
 * browser. This browser copy only makes the page instant and works while the server cannot be
 * reached; what is not sent yet is sent with the next message. "Clear" and going live hide the
 * conversation, they do not delete it from the record.
 *
 * Browser storage can be missing or blocked, so every read and write is guarded and an in-memory
 * copy keeps the chat working for the current visit.
 */

const PREFIX = "formada.chat.v1";
const MAX_TURNS = 200; // the same window the server sends, so an index means the same message on both
const EMPTY: AssistantTurn[] = [];
const listeners = new Set<() => void>();
const memory = new Map<string, AssistantTurn[]>();
const cache = new Map<string, { raw: string | null; turns: AssistantTurn[] }>();

const THREAD = "team";
const LEGACY = ["discovery:guide", "discovery:relationships", "discovery:gaps", "mapping"];
const keyOf = (workspaceId: string) => `${PREFIX}.${workspaceId}.${THREAD}`;
const notify = () => listeners.forEach((l) => l());

// ---- the server record --------------------------------------------------------------------------------
// One chain per workspace, so what is sent, trimmed or cleared reaches the server in the order it
// happened. A message that could not be sent stays in `unsent` and goes with the next one.
const chain = new Map<string, Promise<unknown>>();
const unsent = new Map<string, AssistantTurn[]>();
const hydrated = new Set<string>();
const later = <T,>(workspaceId: string, job: () => Promise<T>) => {
  const next = (chain.get(workspaceId) ?? Promise.resolve()).then(job, job);
  chain.set(workspaceId, next.catch(() => undefined));
  return next;
};
const plain = (t: AssistantTurn) => JSON.parse(JSON.stringify(t)) as Record<string, unknown>;
function send(workspaceId: string) {
  void later(workspaceId, async () => {
    const batch = unsent.get(workspaceId) ?? [];
    if (!batch.length) return;
    unsent.set(workspaceId, []);
    for (let i = 0; i < batch.length; i += 30) {
      const part = batch.slice(i, i + 30);
      const res = await saveChatTurns(workspaceId, part.map(plain)).catch(() => ({ ok: false as const }));
      if (!res.ok) {
        unsent.set(workspaceId, [...batch.slice(i), ...(unsent.get(workspaceId) ?? [])]);
        return;
      }
    }
  });
}
const valid = (t: unknown): t is AssistantTurn =>
  Boolean(t) && typeof t === "object" && ((t as AssistantTurn).role === "user" || (t as AssistantTurn).role === "assistant") && typeof (t as AssistantTurn).text === "string";

/** Conversations saved before there was one shared thread (one per tab and step) are merged into
 * it once, oldest first, and removed. */
function migrate(key: string): string | null {
  const base = key.slice(0, key.length - THREAD.length);
  const found: AssistantTurn[] = [];
  const names: Record<string, string> = { "discovery:guide": "Discovery / Data guide", "discovery:relationships": "Discovery / Relationships", "discovery:gaps": "Discovery / To resolve", mapping: "Mapping" };
  for (const old of LEGACY) {
    const raw = window.localStorage.getItem(`${base}${old}`);
    if (!raw) continue;
    try {
      const parsed: unknown = JSON.parse(raw);
      if (Array.isArray(parsed)) found.push(...parsed.filter(valid).map((t) => ({ scope: names[old], ...t })));
    } catch {
      /* a broken old copy is dropped */
    }
    window.localStorage.removeItem(`${base}${old}`);
  }
  if (!found.length) return null;
  found.sort((a, b) => (a.at ?? 0) - (b.at ?? 0));
  const merged = JSON.stringify(found.slice(-MAX_TURNS));
  window.localStorage.setItem(key, merged);
  return merged;
}

function read(key: string): AssistantTurn[] {
  let raw: string | null;
  try {
    raw = window.localStorage.getItem(key);
    if (raw === null) raw = migrate(key);
  } catch {
    return memory.get(key) ?? EMPTY; // storage blocked: this visit only
  }
  const hit = cache.get(key);
  if (hit && hit.raw === raw) return hit.turns;
  let turns = EMPTY;
  if (raw) {
    try {
      const parsed: unknown = JSON.parse(raw);
      if (Array.isArray(parsed)) turns = parsed.filter(valid).slice(-MAX_TURNS);
    } catch {
      turns = EMPTY;
    }
  }
  cache.set(key, { raw, turns });
  return turns;
}

function write(key: string, turns: AssistantTurn[]) {
  const kept = turns.slice(-MAX_TURNS);
  memory.set(key, kept);
  try {
    if (kept.length) window.localStorage.setItem(key, JSON.stringify(kept));
    else window.localStorage.removeItem(key);
  } catch {
    /* storage full or blocked: the in-memory copy still works */
  }
  notify();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener); // another tab changed it
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

/** Add turns to the conversation (safe to call after the page has moved on). `scope` is the page
 * they were written on; it is kept on each message, the conversation itself is shared. */
export function appendTurns(workspaceId: string, scope: string, ...more: AssistantTurn[]) {
  const key = keyOf(workspaceId);
  const at = Date.now(); // lets a just-arrived answer be revealed word by word
  const added = more.map((t) => ({ at, scope, ...t }));
  write(key, [...read(key), ...added]);
  unsent.set(workspaceId, [...(unsent.get(workspaceId) ?? []), ...added]);
  send(workspaceId);
}

/** Drop a message and everything after it (the person is editing it). */
export function truncateTurns(workspaceId: string, _scope: string, from: number) {
  const key = keyOf(workspaceId);
  const keep = Math.max(0, from);
  write(key, read(key).slice(0, keep));
  // Anything still waiting to be sent belongs to the part that was just removed or is already counted.
  unsent.set(workspaceId, []);
  void later(workspaceId, () => keepChatTurns(workspaceId, keep).catch(() => undefined));
}

/** Forget every conversation of a workspace (onboarding is finished). */
export function clearWorkspaceChats(workspaceId: string) {
  const start = `${PREFIX}.${workspaceId}.`;
  try {
    for (const k of Object.keys(window.localStorage)) if (k.startsWith(start)) window.localStorage.removeItem(k);
  } catch {
    /* storage blocked */
  }
  for (const k of [...memory.keys()]) if (k.startsWith(start)) memory.delete(k);
  notify();
}

/** Load the recorded conversation once per page visit (and again when the tab is shown again, so a
 * teammate's messages appear). The server's record wins; a browser that has messages the server
 * does not (written before the record existed, or while it was unreachable) sends them up. */
async function hydrate(workspaceId: string) {
  const key = keyOf(workspaceId);
  await (chain.get(workspaceId) ?? Promise.resolve());
  if ((unsent.get(workspaceId) ?? []).length) return; // sending first keeps the order
  const res = await loadChat(workspaceId).catch(() => null);
  if (!res?.ok || !res.data) return;
  const server = (res.data.turns as unknown[]).filter(valid);
  const local = read(key);
  if (!server.length && local.length) {
    unsent.set(workspaceId, local);
    send(workspaceId);
    return;
  }
  if (server.length && JSON.stringify(server) !== JSON.stringify(local)) write(key, server);
}

/** The saved conversation of the workspace, the same on every page that has the chat. Empty on the
 * server, so the page renders the same on both sides, then fills in. */
export function useChatTurns(workspaceId: string) {
  const key = keyOf(workspaceId);
  const turns = useSyncExternalStore(
    subscribe,
    () => read(key),
    () => EMPTY,
  );
  useEffect(() => {
    if (!hydrated.has(workspaceId)) {
      hydrated.add(workspaceId);
      void hydrate(workspaceId);
    }
    const again = () => {
      if (document.visibilityState === "visible") void hydrate(workspaceId);
    };
    document.addEventListener("visibilitychange", again);
    return () => document.removeEventListener("visibilitychange", again);
  }, [workspaceId]);
  const clear = useCallback(() => {
    write(key, []);
    unsent.set(workspaceId, []);
    void later(workspaceId, () => archiveChat(workspaceId).catch(() => undefined));
  }, [key, workspaceId]);
  return { turns, clear };
}
