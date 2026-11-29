/* eslint-disable @typescript-eslint/no-explicit-any -- agent outputs are schema-checked JSON */
/** Discovery cards on the web side. The ids, the editable fields and the groups mirror the API's
 * `domain/discovery_cards.py`: the API is the authority, this only builds the same ids and blocks
 * so a card or a whole block can be named in the chat and shown with its state.
 *
 * Everything is LOCKED unless it is in `out.unlocked_cards`: the guide is mostly right, so edits
 * are targeted. */

export type CardKind = "overview" | "table" | "join" | "issue" | "coverage" | "question" | "view" | "link";
export type CardSection = "guide" | "relationships" | "gaps";

export const OVERVIEW = "o:overview";

export const CARD_FIELDS: Record<CardKind, string[]> = {
  overview: ["summary", "cadence"],
  table: ["purpose", "grain", "key_columns"],
  join: ["confidence", "column", "references_table", "references_column"],
  issue: ["severity", "evidence", "impact", "suggested_handling"],
  coverage: ["status", "evidence"],
  question: ["why", "to"],
  view: ["purpose", "grain", "caveats"],
  link: ["keys", "to_table", "ref_keys", "note"],
};
export const LIST_FIELDS = new Set(["key_columns", "caveats"]);
export const ENUMS: Record<string, string[]> = {
  severity: ["high", "medium", "low"],
  status: ["present", "partial", "missing"],
  to: ["client", "team"],
  confidence: ["high", "medium", "low"],
};
export const FIELD_LABEL: Record<string, string> = {
  summary: "Bottom line",
  cadence: "How often the data is updated",
  purpose: "What it holds",
  grain: "One row is",
  key_columns: "Key fields (comma separated)",
  severity: "Severity",
  evidence: "Evidence",
  impact: "Impact",
  suggested_handling: "How we handle it",
  status: "Status",
  why: "Why it matters",
  to: "For",
  caveats: "What it cannot answer (comma separated)",
  confidence: "Confidence",
  column: "Field on the first table",
  references_table: "Joins to table",
  references_column: "Field on that table",
  keys: "Field(s) on the first table",
  to_table: "Finds its match in",
  ref_keys: "Field(s) on that table",
  note: "Why (the team's reason)",
};
const PREFIX: Record<CardKind, string> = { overview: "o", table: "t", join: "j", issue: "i", coverage: "c", question: "q", view: "v", link: "l" };
export const SECTION_OF: Record<CardKind, CardSection> = {
  overview: "guide",
  table: "guide",
  view: "guide",
  join: "relationships",
  issue: "gaps",
  coverage: "gaps",
  question: "gaps",
  link: "relationships",
};

export const slug = (text: string) =>
  String(text)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);

const short = (name: unknown) => String(name ?? "").split(".").pop() ?? "";

/** A join is named by its two ends, so it needs the table that owns it. */
export function cardId(kind: CardKind, item: any, owner = ""): string {
  if (kind === "overview") return OVERVIEW;
  if (kind === "join") return `j:${owner}.${item.column}>${item.references_table}.${item.references_column}`;
  if (kind === "link") return `l:${item.from_table}.${item.keys}>${item.to_table}.${item.ref_keys}`;
  const name =
    kind === "table" ? item.table : kind === "view" ? item.view : kind === "coverage" ? item.family : kind === "issue" ? slug(item.title ?? "") : slug(item.question ?? "");
  return `${PREFIX[kind]}:${name}`;
}

export function cardLabel(kind: CardKind, item: any, owner = ""): string {
  if (kind === "overview") return "Overview";
  if (kind === "join") return `${short(owner)}.${item.column} to ${short(item.references_table)}.${item.references_column}`;
  if (kind === "link") return `${short(item.from_table)} to ${short(item.to_table)} by ${item.keys}`;
  if (kind === "table") return short(item.table);
  if (kind === "view") return short(item.view);
  if (kind === "coverage") return String(item.family ?? "").replace(/_/g, " ");
  if (kind === "issue") return String(item.title ?? "");
  return String(item.question ?? "").slice(0, 80);
}

// ---- areas and groups (blocks with a heading) ---------------------------------------------------

export type AreaKey = "sales" | "inventory" | "purchasing" | "shared";
export const AREA_KEYS: AreaKey[] = ["sales", "inventory", "purchasing", "shared"];
export const AREA_LABEL: Record<AreaKey, string> = { sales: "Sales", inventory: "Inventory", purchasing: "Purchasing", shared: "Shared lookups" };
export const AREA_FAMILIES: Record<AreaKey, string[]> = {
  sales: ["sales", "returns", "customers"],
  inventory: ["inventory", "transfers"],
  purchasing: ["purchase_orders", "receipts", "vendors"],
  shared: ["calendar"],
};
/** Purchasing and inventory are tested first, so PURCHASE_ORDERS and TRANSFER_ORDERS are not sales. */
const AREA_MATCH: [AreaKey, RegExp][] = [
  ["purchasing", /purchase|vendor|supplier|receipt|po_/i],
  ["inventory", /inventory|stock|item_?location|aggregateitem|transfer/i],
  ["sales", /sales|order|invoice|cash|customer|channel|forecast|abandon|checkout|return|wholesale|revenue/i],
];
export function areaOf(table: string): AreaKey {
  const name = short(table);
  for (const [key, rx] of AREA_MATCH) if (rx.test(name)) return key;
  return "shared";
}

export type Group = { label: string; members: string[] };

/** The tables an issue is about: from its TABLE.COLUMN names; for bare column names, the tables
 * its text names; otherwise the only fact table. Mirrors `issue_tables` in the API. */
export function issueTables(out: any, issue: any): string[] {
  const tables: string[] = (out.tables ?? []).map((t: any) => String(t.table ?? ""));
  const names = new Map<string, string>();
  for (const t of tables) {
    names.set(t.toUpperCase(), t);
    names.set(short(t).toUpperCase(), t);
  }
  const hit: string[] = [];
  for (const col of issue.columns ?? []) {
    if (!String(col).includes(".")) continue;
    const table = String(col).split(".").slice(0, -1).join(".");
    const found = names.get(table.toUpperCase()) ?? names.get(short(table).toUpperCase());
    if (found && !hit.includes(found)) hit.push(found);
  }
  if (hit.length) return hit;
  const text = ["title", "evidence", "impact"].map((k) => String(issue[k] ?? "")).join(" ").toUpperCase();
  // A whole word: the name is not part of a longer name (letters, digits or underscores around it).
  const word = (name: string) => {
    for (let i = text.indexOf(name); i >= 0; i = text.indexOf(name, i + 1)) {
      const before = text[i - 1] ?? " ";
      const after = text[i + name.length] ?? " ";
      if (!/[A-Z0-9_]/.test(before) && !/[A-Z0-9_]/.test(after)) return true;
    }
    return false;
  };
  const named = tables.filter((t) => word(short(t).toUpperCase()));
  if (named.length) return named;
  const facts = (out.tables ?? []).filter((t: any) => t.kind === "fact").map((t: any) => String(t.table ?? ""));
  return facts.length === 1 ? facts : [];
}

/** The areas an issue touches. The table names in its columns decide first: a table of the customer's
 * views is not one of the guide's own tables, and would otherwise be filed under the one that is. */
export function issueAreas(out: any, issue: any): AreaKey[] {
  const named = (issue.columns ?? []).filter((c: any) => String(c).includes(".")).map((c: any) => String(c).split(".").slice(0, -1).join("."));
  if (named.length) return [...new Set<AreaKey>(named.map((t: string) => areaOf(t)))];
  return [...new Set(issueTables(out, issue).map(areaOf))];
}

/** Every named block of the answer: the group id is what the chat and the API use. */
export function groupIndex(out: any): Record<string, Group> {
  const found: Record<string, Group> = {};
  const add = (gid: string, label: string, members: string[]) => {
    if (members.length) found[gid] = { label, members: [...new Set(members)] };
  };
  const tables: string[] = (out.tables ?? []).map((t: any) => String(t.table ?? ""));
  const issues: any[] = out.quality_issues ?? [];
  const views = (out.semantic_views ?? []).map((v: any) => cardId("view", v));
  const questions = (out.questions ?? []).map((q: any) => cardId("question", q));
  const joinIds: string[] = (out.tables ?? []).flatMap((t: any) => (t.joins ?? []).map((j: any) => cardId("join", j, t.table)));
  const overview = "summary" in out ? [OVERVIEW] : [];
  add("g:overview", "Overview", overview);
  const placed = new Set<string>();
  for (const key of AREA_KEYS) {
    const name = AREA_LABEL[key];
    const t = tables.filter((x) => areaOf(x) === key).map((x) => cardId("table", { table: x }));
    const cov = (out.coverage ?? []).filter((c: any) => AREA_FAMILIES[key].includes(c.family)).map((c: any) => cardId("coverage", c));
    const iss = issues.filter((q) => issueAreas(out, q).includes(key)).map((q) => cardId("issue", q));
    iss.forEach((i) => placed.add(i));
    add(`g:tables:${key}`, `${name} tables`, t);
    add(`g:coverage:${key}`, `${name} coverage`, cov);
    add(`g:issues:${key}`, `${name} data quality`, iss);
    add(`g:area:${key}`, `${name}: the whole area`, [...t, ...cov, ...iss]);
  }
  add("g:issues:general", "Data quality across areas", issues.map((q) => cardId("issue", q)).filter((i) => !placed.has(i)));
  add("g:issues:all", "Every data issue", issues.map((q) => cardId("issue", q)));
  add("g:views", "Customer semantic views", views);
  add("g:questions", "Questions for the customer", questions);
  const links: any[] = out.links ?? [];
  const linkIds = links.map((l) => cardId("link", l));
  for (const key of AREA_KEYS)
    add(`g:links:${key}`, `${AREA_LABEL[key]} links`, links.filter((l) => areaOf(l.from_table ?? "") === key).map((l) => cardId("link", l)));
  add("g:links", "All links in the customer's views", linkIds);
  add("g:joins", "All relationships", joinIds);
  for (const t of out.tables ?? [])
    add(`g:joins:${t.table}`, `${short(t.table)} relationships`, (t.joins ?? []).map((j: any) => cardId("join", j, t.table)));
  add("g:section:guide", "Data guide", [...overview, ...tables.map((x) => cardId("table", { table: x })), ...views]);
  add("g:section:relationships", "Relationships", [...joinIds, ...linkIds]);
  add("g:section:gaps", "Coverage gaps", [...(out.coverage ?? []).map((c: any) => cardId("coverage", c)), ...issues.map((q) => cardId("issue", q)), ...questions]);
  return found;
}

export type CardRef = { id: string; kind: CardKind; label: string; locked: boolean };

/** Every card of a discovery answer. A card is locked unless the team unlocked it. */
export function cardList(out: any): CardRef[] {
  const open = new Set<string>(out.unlocked_cards ?? []);
  const lists: [CardKind, any[]][] = [
    ["table", out.tables ?? []],
    ["view", out.semantic_views ?? []],
    ["issue", out.quality_issues ?? []],
    ["coverage", out.coverage ?? []],
    ["question", out.questions ?? []],
  ];
  const ref = (kind: CardKind, id: string, label: string): CardRef => ({ id, kind, label, locked: !open.has(id) });
  const joins: CardRef[] = (out.tables ?? []).flatMap((t: any) =>
    (t.joins ?? []).map((j: any) => ref("join", cardId("join", j, t.table), cardLabel("join", j, t.table))),
  );
  const links: CardRef[] = (out.links ?? []).map((l: any) => ref("link", cardId("link", l), cardLabel("link", l)));
  return [
    ...("summary" in out ? [ref("overview", OVERVIEW, "Overview")] : []),
    ...lists.flatMap(([kind, items]) => items.map((item) => ref(kind, cardId(kind, item), cardLabel(kind, item)))),
    ...joins,
    ...links,
  ];
}

export type CardChangeView = { card_id: string; name: string; field: string; before: unknown; after: unknown };
export type CardSuggestion = {
  changes: CardChangeView[];
  refused: { card_id: string; field: string; reason: string }[];
  locked: { card_id: string; reason: string }[];
  large: boolean;
  note: string;
  /** Locked cards an explicit /change named: applying opens them, after the team confirms. */
  will_unlock?: { card_id: string; label: string }[];
};
