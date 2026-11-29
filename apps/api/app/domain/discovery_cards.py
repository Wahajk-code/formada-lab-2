"""Discovery cards: the unit the team edits, unlocks and mentions in the chat (pure rules, no I/O).

A card is one entry of the discovery answer: the overview, a table, a join between two tables, a
data-quality issue, a coverage area, a question or a semantic view. A group is a named set of
cards (everything in the Sales area, the Tables block, one table's relationships, a whole tab).

The guide is mostly right, so edits are targeted. EVERYTHING IS LOCKED unless the team unlocks it:
- only unlocked cards can change, by hand, by a rerun, or by the chat;
- the chat changes only cards the team named (a group names all its cards);
- only listed fields can change, with checked values; a change that does nothing is dropped;
- locked cards are put back after any AI rerun, a join the team removed stays removed;
- a hand edit locks the card again when it is saved.
"""

import copy
import re
from typing import Any

from app.domain import semantic

MAX_MENTIONS = 8  # chips one instruction may carry (a group is one chip)
MAX_EXPANDED = 60  # cards those chips may expand to
LARGE_CHANGES = 6  # more changed fields than this needs a second confirmation
MAX_TEXT = 2000
MAX_ITEMS = 12

OVERVIEW = "o:overview"

# Asking for a change is an order. The team owns its data and may know more than the scan, so the
# AI makes the change even when the evidence it can see points the other way, and says so in the
# note. It does not argue, and it does not refuse. What it may change is still limited by code
# (unlocked cards, allowed fields, checked values) and the team approves every change.
AUTHORITY = (
    "The team has authorised this change by asking for it. Make it even if the guide or the data "
    "you can see points the other way: the team owns this data and may know more than the scan. "
    "Do not refuse or argue. If you disagree, say so in one sentence in the note after making it."
)

# kind -> the fields that may change. Names that identify a card (table name, issue title,
# question text, coverage family, view name) are fixed, so a card id never changes. A join is
# identified by its two ends, so pointing it elsewhere gives it a new id (the unlock follows).
FIELDS: dict[str, tuple[str, ...]] = {
    "overview": ("summary", "cadence"),
    "table": ("purpose", "grain", "key_columns"),
    "join": ("confidence", "column", "references_table", "references_column"),
    "issue": ("severity", "evidence", "impact", "suggested_handling"),
    "coverage": ("status", "evidence"),
    "question": ("why", "to"),
    "view": ("purpose", "grain", "caveats"),
    "link": ("keys", "to_table", "ref_keys", "note"),
}
LINK_ENDS = ("keys", "to_table", "ref_keys")
JOIN_ENDS = ("column", "references_table", "references_column")
LIST_FIELDS = {"key_columns", "caveats"}
ENUMS: dict[str, tuple[str, ...]] = {
    "severity": ("high", "medium", "low"),
    "status": ("present", "partial", "missing"),
    "to": ("client", "team"),
    "confidence": ("high", "medium", "low"),
}
SECTION_OF = {
    "overview": "guide",
    "table": "guide",
    "view": "guide",
    "join": "relationships",
    "issue": "gaps",
    "coverage": "gaps",
    "question": "gaps",
    "link": "relationships",
}
LISTS = {
    "table": "tables",
    "issue": "quality_issues",
    "coverage": "coverage",
    "question": "questions",
    "view": "semantic_views",
    "link": "links",
}
PREFIX = {
    "overview": "o",
    "table": "t",
    "join": "j",
    "issue": "i",
    "coverage": "c",
    "question": "q",
    "view": "v",
    "link": "l",
}
# Kinds a rerun may have dropped that we put back when they are locked. A table is not put back:
# tables come from the scan.
RE_ADD = ("issue", "coverage", "question", "view")

AREA_KEYS = ("sales", "inventory", "purchasing", "shared")
AREA_LABEL = {
    "sales": "Sales",
    "inventory": "Inventory",
    "purchasing": "Purchasing",
    "shared": "Shared lookups",
}
AREA_FAMILIES = {
    "sales": ("sales", "returns", "customers"),
    "inventory": ("inventory", "transfers"),
    "purchasing": ("purchase_orders", "receipts", "vendors"),
    "shared": ("calendar",),
}
# Purchasing and inventory are tested first, so PURCHASE_ORDERS and TRANSFER_ORDERS are not sales.
_AREA_MATCH = (
    ("purchasing", re.compile(r"purchase|vendor|supplier|receipt|po_", re.I)),
    ("inventory", re.compile(r"inventory|stock|item_?location|aggregateitem|transfer", re.I)),
    (
        "sales",
        re.compile(
            r"sales|order|invoice|cash|customer|channel|forecast|abandon|checkout|return"
            r"|wholesale|revenue",
            re.I,
        ),
    ),
)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:48]


def _short(name: str) -> str:
    return str(name).split(".")[-1]


def area_of(table: str) -> str:
    name = _short(table)
    for key, rx in _AREA_MATCH:
        if rx.search(name):
            return key
    return "shared"


def join_id(table: str, join: dict[str, Any]) -> str:
    return (
        f"j:{table}.{join.get('column', '')}>"
        f"{join.get('references_table', '')}.{join.get('references_column', '')}"
    )


def _name(kind: str, item: dict[str, Any]) -> str:
    if kind == "table":
        return str(item.get("table", ""))
    if kind == "view":
        return str(item.get("view", ""))
    if kind == "coverage":
        return str(item.get("family", ""))
    if kind == "link":
        left = f"{item.get('from_table', '')}.{item.get('keys', '')}"
        return f"{left}>{item.get('to_table', '')}.{item.get('ref_keys', '')}"
    if kind == "issue":
        return slug(item.get("title", ""))
    return slug(item.get("question", ""))


def card_id(kind: str, item: dict[str, Any]) -> str:
    if kind == "overview":
        return OVERVIEW
    return f"{PREFIX[kind]}:{_name(kind, item)}"


def label(kind: str, item: dict[str, Any], owner: str = "") -> str:
    if kind == "overview":
        return "Overview"
    if kind in ("table", "view"):
        return _short(item.get(kind, ""))
    if kind == "join":
        left = f"{_short(owner)}.{item.get('column', '')}"
        right = f"{_short(item.get('references_table', ''))}.{item.get('references_column', '')}"
        return f"{left} to {right}"
    if kind == "coverage":
        return str(item.get("family", "")).replace("_", " ")
    if kind == "link":
        ends = f"{_short(item.get('from_table', ''))} to {_short(item.get('to_table', ''))}"
        return f"{ends} by {item.get('keys', '')}"
    if kind == "issue":
        return str(item.get("title", ""))
    return str(item.get("question", ""))[:80]


def joins(out: dict[str, Any]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """Every join of the answer: id -> (the table that owns it, the live join entry)."""
    found: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for t in out.get("tables") or []:
        for j in t.get("joins") or []:
            found.setdefault(join_id(str(t.get("table", "")), j), (t, j))
    return found


def index(out: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """Every card of a discovery answer: id -> (kind, the live entry)."""
    cards: dict[str, tuple[str, dict[str, Any]]] = {}
    if "summary" in out:
        cards[OVERVIEW] = ("overview", out)
    for kind, field in LISTS.items():
        for item in out.get(field) or []:
            cards.setdefault(card_id(kind, item), (kind, item))
    for cid, (_, j) in joins(out).items():
        cards.setdefault(cid, ("join", j))
    return cards


def owner_of(out: dict[str, Any], cid: str) -> str:
    """The table that owns a join card ('' for any other card)."""
    found = joins(out).get(cid)
    return str(found[0].get("table", "")) if found else ""


def view(kind: str, item: dict[str, Any], owner: str = "") -> dict[str, Any]:
    """What the chat and the AI get to see of a card: its name and its editable fields."""
    shown = {"name": label(kind, item, owner), "kind": kind}
    if kind == "join":
        shown["from_table"] = owner
    return {**shown, **{f: item.get(f) for f in FIELDS[kind]}}


# ---- groups: a named set of cards (a heading's whole block) -----------------------------------


def issue_tables(out: dict[str, Any], issue: dict[str, Any]) -> list[str]:
    """The tables an issue is about: from its TABLE.COLUMN names; for bare column names, the
    tables its text names; otherwise the only fact table. Mirrored on the web side."""
    tables = [str(t.get("table", "")) for t in out.get("tables", [])]
    names = {t.upper(): t for t in tables} | {_short(t).upper(): t for t in tables}
    hit: list[str] = []
    for col in issue.get("columns") or []:
        if "." not in str(col):
            continue
        table = str(col).rsplit(".", 1)[0]
        found = names.get(table.upper()) or names.get(_short(table).upper())
        if found and found not in hit:
            hit.append(found)
    if hit:
        return hit
    text = " ".join(str(issue.get(k, "")) for k in ("title", "evidence", "impact")).upper()
    hit = [
        t
        for t in tables
        if re.search(rf"(?<![A-Z0-9_]){re.escape(_short(t).upper())}(?![A-Z0-9_])", text)
    ]
    if hit:
        return hit
    facts = [str(t.get("table", "")) for t in out.get("tables", []) if t.get("kind") == "fact"]
    return facts if len(facts) == 1 else []


def _issue_areas(out: dict[str, Any], issue: dict[str, Any]) -> list[str]:
    """The areas an issue touches. The table names in its columns decide first: an issue about a
    table of the customer's views is not one of the guide's own tables, and would otherwise be filed
    under the one table that is (a sales issue shown under Inventory). Mirrored on the web side."""
    named = [str(c).rsplit(".", 1)[0] for c in issue.get("columns") or [] if "." in str(c)]
    if named:
        return list(dict.fromkeys(area_of(t) for t in named))
    return list(dict.fromkeys(area_of(t) for t in issue_tables(out, issue)))


def groups(out: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every group of the answer: id -> {"label", "members"}. Mirrored on the web side."""
    found: dict[str, dict[str, Any]] = {}

    def add(gid: str, name: str, members: list[str]) -> None:
        if members:
            found[gid] = {"label": name, "members": list(dict.fromkeys(members))}

    tables = [str(t.get("table", "")) for t in out.get("tables") or []]
    cards = index(out)
    views = [card_id("view", v) for v in out.get("semantic_views") or []]
    questions = [card_id("question", q) for q in out.get("questions") or []]
    all_joins = list(joins(out))
    add("g:overview", "Overview", [OVERVIEW] if OVERVIEW in cards else [])
    placed: set[str] = set()
    for key in AREA_KEYS:
        name = AREA_LABEL[key]
        tcards = [card_id("table", {"table": t}) for t in tables if area_of(t) == key]
        cov = [
            card_id("coverage", c)
            for c in out.get("coverage") or []
            if c.get("family") in AREA_FAMILIES[key]
        ]
        iss_items = [q for q in out.get("quality_issues") or [] if key in _issue_areas(out, q)]
        iss = [card_id("issue", q) for q in iss_items]
        placed |= set(iss)
        add(f"g:tables:{key}", f"{name} tables", tcards)
        add(f"g:coverage:{key}", f"{name} coverage", cov)
        add(f"g:issues:{key}", f"{name} data quality", iss)
        add(f"g:area:{key}", f"{name}: the whole area", tcards + cov + iss)
    add(
        "g:issues:general",
        "Data quality across areas",
        [
            card_id("issue", q)
            for q in out.get("quality_issues") or []
            if card_id("issue", q) not in placed
        ],
    )
    add(
        "g:issues:all",
        "Every data issue",
        [card_id("issue", q) for q in out.get("quality_issues") or []],
    )
    add("g:views", "Customer semantic views", views)
    add("g:questions", "Questions for the customer", questions)
    all_links = [card_id("link", lk) for lk in out.get("links") or []]
    for key in AREA_KEYS:
        add(
            f"g:links:{key}",
            f"{AREA_LABEL[key]} links",
            [
                card_id("link", lk)
                for lk in out.get("links") or []
                if area_of(lk.get("from_table", "")) == key
            ],
        )
    add("g:links", "All links in the customer's views", all_links)
    add("g:joins", "All relationships", all_joins)
    for t in out.get("tables") or []:
        own = [join_id(str(t.get("table", "")), j) for j in t.get("joins") or []]
        add(f"g:joins:{t.get('table', '')}", f"{_short(t.get('table', ''))} relationships", own)
    add(
        "g:section:guide",
        "Data guide",
        ([OVERVIEW] if OVERVIEW in cards else [])
        + [card_id("table", {"table": t}) for t in tables]
        + views,
    )
    add("g:section:relationships", "Relationships", all_joins + all_links)
    add(
        "g:section:gaps",
        "Coverage gaps",
        [card_id("coverage", c) for c in out.get("coverage") or []]
        + [card_id("issue", q) for q in out.get("quality_issues") or []]
        + questions,
    )
    return found


def expand(out: dict[str, Any], ids: list[str]) -> list[str]:
    """Card ids with every group replaced by its members (in order, no repeats). ValueError when a
    group does not exist or the result is too large."""
    known = groups(out)
    result: list[str] = []
    for i in ids:
        if i.startswith("g:"):
            if i not in known:
                raise ValueError("that block is not in the proposal")
            result.extend(known[i]["members"])
        else:
            result.append(i)
    result = list(dict.fromkeys(result))
    if len(result) > MAX_EXPANDED:
        raise ValueError(f"that is {len(result)} cards: name fewer than {MAX_EXPANDED + 1}")
    return result


# ---- locks --------------------------------------------------------------------------------------


def is_locked(out: dict[str, Any], cid: str) -> str | None:
    """Why a card cannot change right now, or None when it can. Locked is the default."""
    if cid not in index(out):
        return "this card is not in the proposal"
    if cid in set(out.get("unlocked_cards", [])):
        return None
    return "this card is locked; unlock it to change it"


def set_locks(out: dict[str, Any], ids: list[str], lock: bool) -> dict[str, Any]:
    """A copy of the answer with these cards locked or unlocked (groups are expanded)."""
    data: dict[str, Any] = copy.deepcopy(out)
    members = set(expand(data, ids)) & set(index(data))
    held = set(data.get("unlocked_cards", []))
    data["unlocked_cards"] = sorted(held - members if lock else held | members)
    return data


def coerce_value(field: str, value: Any) -> Any:
    """A checked value for one field, or ValueError with a plain reason."""
    if field in LIST_FIELDS:
        items = re.split(r"[,\n]", value) if isinstance(value, str) else list(value or [])
        items = [str(i).strip() for i in items if str(i).strip()]
        if len(items) > MAX_ITEMS or any(len(i) > 200 for i in items):
            raise ValueError(f"{field}: too many or too long entries")
        return items
    text = str(value if value is not None else "").strip()
    if field in ENUMS:
        text = text.lower()
        if text not in ENUMS[field]:
            raise ValueError(f"{field} must be one of {', '.join(ENUMS[field])}")
        return text
    if not text:
        raise ValueError(f"{field} cannot be empty")
    if len(text) > MAX_TEXT:
        raise ValueError(f"{field} is too long")
    return text


def _resolve_table(out: dict[str, Any], name: str) -> str | None:
    """The scan's own name for a table, matched on the short name, or None."""
    want = _short(name).upper()
    for t in out.get("tables") or []:
        if _short(str(t.get("table", ""))).upper() == want:
            return str(t["table"])
    return None


def _columns(profile: dict[str, Any] | None, table: str) -> dict[str, str] | None:
    """The profiled columns of a table as {UPPER: real name}, or None when it is not known."""
    for t in (profile or {}).get("tables", []):
        if _short(str(t.get("table", ""))).upper() == _short(table).upper():
            cols = {
                str(c.get("column", "")).upper(): str(c.get("column", ""))
                for c in t.get("columns", [])
            }
            return cols or None
    return None


def check_join(
    out: dict[str, Any], table: str, join: dict[str, Any], profile: dict[str, Any] | None
) -> dict[str, Any]:
    """The join with its tables and columns named as the scan names them, or ValueError with a
    plain reason."""
    ref = _resolve_table(out, str(join.get("references_table", "")))
    owner = _resolve_table(out, table)
    if owner is None:
        raise ValueError(f"{_short(table)} is not in the scan")
    if ref is None:
        raise ValueError(f"{_short(str(join.get('references_table', '')))} is not in the scan")
    fixed = {**join, "references_table": ref}
    for tbl, key in ((owner, "column"), (ref, "references_column")):
        known = _columns(profile, tbl)
        if known is None:
            continue
        real = known.get(str(join.get(key)).upper())
        if real is None:
            raise ValueError(f"{_short(tbl)} has no column {join.get(key)}")
        fixed[key] = real
    return fixed


def apply_changes(
    out: dict[str, Any],
    changes: list[dict[str, Any]],
    lock: bool,
    profile: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, str]]]:
    """A copy of the answer with the allowed changes applied.

    Returns (new answer, changes applied with before and after, changes refused with a reason).
    Each change is {"card_id", "field", "value"}. A locked card, a field not on the card's list and
    a bad value are refused; a change that does nothing is dropped. When lock is true (a hand
    edit) every card that changed is locked again. Pointing a join at other tables or columns
    gives it a new id; later changes to it in the same batch may still use the old id, and the
    unlock moves to the new one."""
    data: dict[str, Any] = copy.deepcopy(out)
    applied: list[dict[str, Any]] = []
    refused: list[dict[str, str]] = []
    touched: set[str] = set()
    alias: dict[str, str] = {}

    def now(cid: str) -> str:
        while cid in alias:
            cid = alias[cid]
        return cid

    for ch in changes:
        asked = str(ch.get("card_id", ""))
        field = str(ch.get("field", ""))
        cid = now(asked)
        if reason := is_locked(data, cid):
            refused.append({"card_id": asked, "field": field, "reason": reason})
            continue
        cards = index(data)
        kind, item = cards[cid]
        if field not in FIELDS[kind]:
            refused.append({"card_id": asked, "field": field, "reason": "this field cannot change"})
            continue
        try:
            value = coerce_value(field, ch.get("value"))
        except ValueError as exc:
            refused.append({"card_id": asked, "field": field, "reason": str(exc)})
            continue
        before = item.get(field)
        if before == value:
            continue
        owner = owner_of(data, cid) if kind == "join" else ""
        if kind == "join" and field in JOIN_ENDS:
            try:
                fixed = check_join(data, owner, {**item, field: value}, profile)
            except ValueError as exc:
                refused.append({"card_id": asked, "field": field, "reason": str(exc)})
                continue
            new = join_id(owner, fixed)
            if new != cid and new in cards:
                refused.append({"card_id": asked, "field": field,
                                "reason": "that relationship already exists"})  # fmt: skip
                continue
            value = fixed[field]
            item[field] = value
            if new != cid:
                alias[cid] = new
                if cid in data.get("unlocked_cards", []):
                    data["unlocked_cards"] = [
                        new if c == cid else c for c in data["unlocked_cards"]
                    ]
            touched.add(new)
        elif kind == "link" and field in LINK_ENDS:
            try:
                fixed = check_link({**item, field: value}, profile)
            except ValueError as exc:
                refused.append({"card_id": asked, "field": field, "reason": str(exc)})
                continue
            new = card_id("link", fixed)
            if new != cid and new in cards:
                refused.append({"card_id": asked, "field": field,
                                "reason": "that link already exists"})  # fmt: skip
                continue
            value = fixed[field]
            item.update({k: fixed[k] for k in ("from_table", *LINK_ENDS)})
            if new != cid:
                item["source"] = "team"
                # The customer's own link is replaced, so a rerun must not bring it back.
                data["removed_links"] = sorted(set(data.get("removed_links", [])) | {cid})
                alias[cid] = new
                if cid in data.get("unlocked_cards", []):
                    data["unlocked_cards"] = [
                        new if c == cid else c for c in data["unlocked_cards"]
                    ]
            touched.add(new)
        else:
            item[field] = value
            touched.add(cid)
        applied.append(
            {
                "card_id": asked,
                "name": label(kind, item, owner),
                "field": field,
                "before": before,
                "after": value,
            }
        )
    if lock and touched:
        final = {now(t) for t in touched}
        data["unlocked_cards"] = sorted(set(data.get("unlocked_cards", [])) - final)
    return data, applied, refused


def remove_join(out: dict[str, Any], cid: str) -> dict[str, Any]:
    """A copy of the answer without one join. The join stays removed after a rerun. ValueError with
    a plain reason when it cannot be removed (locked, or not there). A link of the customer's
    views is removed the same way."""
    if cid.startswith("l:"):
        return remove_link(out, cid)
    if cid not in joins(out):
        raise ValueError("this relationship is not in the proposal")
    if reason := is_locked(out, cid):
        raise ValueError(reason)
    data: dict[str, Any] = copy.deepcopy(out)
    table, _ = joins(data)[cid]
    table["joins"] = [j for j in table["joins"] if join_id(str(table["table"]), j) != cid]
    data["removed_joins"] = sorted(set(data.get("removed_joins", [])) | {cid})
    data["unlocked_cards"] = [c for c in data.get("unlocked_cards", []) if c != cid]
    return data


# ---- links: the joins the customer's own views declare ----------------------------------------


def seed_links(profile: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every link the customer's views declare, once, as cards the team can change."""
    found: dict[str, dict[str, Any]] = {}
    for v in (profile or {}).get("semantic_views", []):
        for ln in semantic.parse_links(v.get("relationships", [])):
            item = {
                "view": v.get("view", ""),
                "from_table": ln["from"],
                "keys": ln["keys"],
                "to_table": ln["to"],
                "ref_keys": ln["ref_keys"],
                "source": "view",
                "note": "",
            }
            found.setdefault(card_id("link", item), item)
    return list(found.values())


def fresh_links(
    profile: dict[str, Any] | None, previous: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """The links for a new analysis: the customer's views as declared now, minus the links the
    team removed or replaced, plus the links the team added or changed, and their notes."""
    before = previous or {}
    removed = sorted(set(before.get("removed_links", [])))
    seeded = [lk for lk in seed_links(profile) if card_id("link", lk) not in removed]
    ids = {card_id("link", lk) for lk in seeded}
    notes = {card_id("link", lk): lk.get("note", "") for lk in before.get("links", [])}
    for lk in seeded:
        lk["note"] = notes.get(card_id("link", lk), "")
    kept = [
        copy.deepcopy(lk)
        for lk in before.get("links", [])
        if lk.get("source") == "team" and card_id("link", lk) not in ids
    ]
    return seeded + kept, removed


def with_links(out: dict[str, Any], profile: dict[str, Any] | None) -> dict[str, Any]:
    """The answer with its links filled in. Answers made before links were cards get them from
    the profile, so every discovery answer has them."""
    if "links" in out or "tables" not in out:
        return out
    links, removed = fresh_links(profile, out)
    return {**out, "links": links, "removed_links": removed}


def _dimensions(profile: dict[str, Any] | None, table: str) -> tuple[str | None, set[str] | None]:
    """The view's own name for a table and its field names; the names are None when the list
    was shortened (so a field we cannot see is not wrongly refused)."""
    for v in (profile or {}).get("semantic_views", []):
        for t in v.get("tables", []):
            if str(t.get("table", "")).upper() == str(table).upper():
                dims = t.get("dimensions", [])
                total = t.get("dimension_count", len(dims))
                names = {str(d.get("name", "")).upper() for d in dims}
                return str(t["table"]), (names if total <= len(dims) else None)
    return None, None


def check_link(link: dict[str, Any], profile: dict[str, Any] | None) -> dict[str, Any]:
    """The link with its tables named as the view names them, or ValueError with a plain reason."""
    if profile is None:
        return link
    fixed = dict(link)
    for end, cols in (("from_table", "keys"), ("to_table", "ref_keys")):
        name, fields = _dimensions(profile, str(link.get(end, "")))
        if name is None:
            raise ValueError(f"{_short(str(link.get(end, '')))} is not in the customer's views")
        fixed[end] = name
        wanted = [w for w in re.split(r"[,\s]+", str(link.get(cols, ""))) if w]
        if not wanted:
            raise ValueError(f"{cols.replace('_', ' ')} cannot be empty")
        if fields is not None:
            for w in wanted:
                if w.upper() not in fields:
                    raise ValueError(f"{_short(name)} has no field {w}")
    return fixed


def _family(kind: Any) -> str:
    """text, number, date, flag or other: enough to tell two keys cannot hold the same values."""
    t = str(kind or "").upper()
    if any(w in t for w in ("CHAR", "TEXT", "STRING")):
        return "text"
    if any(w in t for w in ("DATE", "TIME")):
        return "date"
    if any(w in t for w in ("NUMBER", "INT", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "REAL")):
        return "number"
    if "BOOL" in t:
        return "flag"
    return "other"


def _plain(kind: Any) -> str:
    """A type as a person says it: NUMBER(38,0) is a number, VARCHAR(255) is text."""
    words = {"text": "text", "number": "a number", "date": "a date", "flag": "yes/no"}
    return words.get(_family(kind), str(kind).lower())


def _table_of(profile: dict[str, Any] | None, table: str) -> dict[str, Any] | None:
    for v in (profile or {}).get("semantic_views", []):
        for t in v.get("tables", []):
            if str(t.get("table", "")).upper() == str(table).upper():
                found: dict[str, Any] = t
                return found
    return None


def link_notes(link: dict[str, Any], profile: dict[str, Any] | None) -> list[str]:
    """Things worth a second look on one link, from the views' field types (no data read, no AI).
    Empty when nothing looks off. A note is a question for the team, never a verdict: a type we
    cannot see, or a field the view list was shortened before, is not flagged."""
    notes: list[str] = []
    keys = [w for w in re.split(r"[,\s]+", str(link.get("keys", ""))) if w]
    refs = [w for w in re.split(r"[,\s]+", str(link.get("ref_keys", ""))) if w]
    if len(keys) != len(refs):
        notes.append(
            f"{len(keys)} key(s) on one side, {len(refs)} on the other: they cannot pair up"
        )
    src = _table_of(profile, str(link.get("from_table", "")))
    dst = _table_of(profile, str(link.get("to_table", "")))
    if str(link.get("from_table", "")).upper() == str(link.get("to_table", "")).upper():
        notes.append("links a table to itself: check this is a parent and child, not a slip")
    if src is not None and dst is not None:
        types_a = {str(d.get("name", "")).upper(): d.get("type") for d in src.get("dimensions", [])}
        types_b = {str(d.get("name", "")).upper(): d.get("type") for d in dst.get("dimensions", [])}
        for k, r in zip(keys, refs, strict=False):
            ta, tb = types_a.get(k.upper()), types_b.get(r.upper())
            fa, fb = _family(ta), _family(tb)
            if ta and tb and "other" not in (fa, fb) and fa != fb:
                notes.append(f"{k} is {_plain(ta)} but {r} is {_plain(tb)}: may never match")
        if not src.get("metrics") and dst.get("metrics"):
            notes.append(
                "the table with the measures receives the link: the direction may be reversed"
            )
    return notes


def link_checks(out: dict[str, Any], profile: dict[str, Any] | None) -> dict[str, list[str]]:
    """The notes for every link of the answer that has any, by card id."""
    found: dict[str, list[str]] = {}
    for lk in out.get("links", []):
        if notes := link_notes(lk, profile):
            found[card_id("link", lk)] = notes
    return found


def remove_link(out: dict[str, Any], cid: str) -> dict[str, Any]:
    """A copy of the answer without one link. It stays removed after a rerun."""
    found = index(out).get(cid)
    if found is None or found[0] != "link":
        raise ValueError("this link is not in the proposal")
    if reason := is_locked(out, cid):
        raise ValueError(reason)
    data: dict[str, Any] = copy.deepcopy(out)
    data["links"] = [lk for lk in data.get("links", []) if card_id("link", lk) != cid]
    data["removed_links"] = sorted(set(data.get("removed_links", [])) | {cid})
    data["unlocked_cards"] = [c for c in data.get("unlocked_cards", []) if c != cid]
    return data


def add_link(
    out: dict[str, Any],
    from_table: str,
    keys: str,
    to_table: str,
    ref_keys: str,
    note: str,
    profile: dict[str, Any] | None,
) -> tuple[dict[str, Any], str]:
    """A copy of the answer with a link the team declares. It starts locked like every card, so a
    rerun keeps it. Returns (answer, the new card id). ValueError with a plain reason."""
    link = check_link(
        {
            "from_table": coerce_value("from_table", from_table),
            "keys": coerce_value("keys", keys),
            "to_table": coerce_value("to_table", to_table),
            "ref_keys": coerce_value("ref_keys", ref_keys),
        },
        profile,
    )
    view = next(
        (
            v.get("view", "")
            for v in (profile or {}).get("semantic_views", [])
            if any(str(t.get("table", "")) == link["from_table"] for t in v.get("tables", []))
        ),
        "",
    )
    item = {**link, "view": view, "source": "team", "note": str(note or "").strip()[:MAX_TEXT]}
    cid = card_id("link", item)
    if cid in index(out):
        raise ValueError("that link already exists")
    data: dict[str, Any] = copy.deepcopy(out)
    data.setdefault("links", []).append(item)
    data["removed_links"] = [c for c in data.get("removed_links", []) if c != cid]
    return data, cid


def effective_profile(profile: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    """The profile with each view's links replaced by the team's reviewed links, for the mapper and
    the guide. Without reviewed links the profile is returned as it is."""
    if "links" not in out:
        return profile
    known = {
        str(t.get("table", "")): v.get("view", "")
        for v in profile.get("semantic_views", [])
        for t in v.get("tables", [])
    }
    views = []
    for v in profile.get("semantic_views", []):
        mine = [
            f"{lk['from_table']} ({lk['keys']}) -> {lk['to_table']} ({lk['ref_keys']})"
            for lk in out["links"]
            if (lk.get("view") or known.get(lk.get("from_table", ""), "")) == v.get("view")
        ]
        views.append({**v, "relationships": mine})
    return {**profile, "semantic_views": views}


def add_join(
    out: dict[str, Any],
    table: str,
    column: str,
    references_table: str,
    references_column: str,
    profile: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """A copy of the answer with a relationship the team declares. It starts locked like every
    card, so a rerun keeps it. Returns (answer, the new card id). ValueError with a plain reason
    when it does not fit."""
    owner = _resolve_table(out, table)
    if owner is None:
        raise ValueError(f"{_short(table)} is not in the scan")
    join = check_join(
        out,
        owner,
        {
            "column": coerce_value("column", column),
            "references_table": coerce_value("references_table", references_table),
            "references_column": coerce_value("references_column", references_column),
            "confidence": "high",
        },
        profile,
    )
    cid = join_id(owner, join)
    if cid in joins(out):
        raise ValueError("that relationship already exists")
    data: dict[str, Any] = copy.deepcopy(out)
    next(t for t in data["tables"] if t["table"] == owner).setdefault("joins", []).append(join)
    data["removed_joins"] = [c for c in data.get("removed_joins", []) if c != cid]
    return data, cid


def restore_locked(new: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    """Put every locked card back into a fresh or revised answer, field by field. Locked is the
    default, so only cards the team unlocked may differ. A locked issue, coverage line, question
    or view the new answer dropped comes back, a locked join too; joins the team removed stay
    removed. The first answer (no previous one) has nothing to protect."""
    old = index(previous)
    if not old:
        return new
    unlocked = set(previous.get("unlocked_cards", []))
    removed = list(previous.get("removed_joins", []))
    data: dict[str, Any] = copy.deepcopy(new)
    if previous.get("removed_links"):
        gone = set(previous["removed_links"])
        data["removed_links"] = sorted(gone)
        data["links"] = [lk for lk in data.get("links", []) if card_id("link", lk) not in gone]
    for t in data.get("tables") or []:
        t["joins"] = [j for j in t.get("joins") or [] if join_id(str(t["table"]), j) not in removed]
    if removed:
        data["removed_joins"] = removed
    fresh = index(data)
    old_joins = joins(previous)
    for cid, (kind, item) in old.items():
        if cid in unlocked:
            continue
        if cid in fresh and fresh[cid][0] == kind:
            for field in FIELDS[kind]:
                fresh[cid][1][field] = copy.deepcopy(item.get(field))
        elif kind in RE_ADD or (kind == "link" and item.get("source") == "team"):
            data.setdefault(LISTS[kind], []).append(copy.deepcopy(item))
        elif kind == "join":
            owner_name = old_joins[cid][0].get("table")
            owner = next(
                (t for t in data.get("tables") or [] if t.get("table") == owner_name), None
            )
            if owner is not None:
                owner.setdefault("joins", []).append(copy.deepcopy(item))
    present = set(index(data))
    data["unlocked_cards"] = sorted(c for c in unlocked if c in present)
    return data


def filter_ai_changes(
    out: dict[str, Any], mentioned: list[str], proposed: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Keep only the AI's changes to cards the team named. Anything else is refused with a reason
    (apply_changes then refuses locked cards, bad fields and bad values)."""
    ok: list[dict[str, Any]] = []
    refused: list[dict[str, str]] = []
    named = set(mentioned)
    for ch in proposed:
        cid = str(ch.get("card_id", ""))
        if cid not in named:
            refused.append({"card_id": cid, "field": str(ch.get("field", "")),
                            "reason": "this card was not mentioned"})  # fmt: skip
            continue
        ok.append(ch)
    return ok, refused


# ---- facts: what the scan measured (read-only, can be mentioned in the chat) --------------------

FACT_PREFIX = "f:"
_LINK = re.compile(r"^(\S+) \(")


def is_fact(cid: str) -> bool:
    return str(cid).startswith(FACT_PREFIX)


def fact(profile: dict[str, Any], fid: str) -> dict[str, Any] | None:
    """The measured data behind a fact id, for the chat. None when the id names nothing.

    f:table:<T>      a table read directly: rows and every field with type, fill and distinct count
    f:vtable:<T>     a table in the customer's semantic views: fields, measures and formulas
    f:history        the main table over time: rows per date, cadence, drops, fields filled late
    f:rows:<COLUMN>  how the rows split by a category column (for example AUDIT_SOURCE)
    f:links:<area>   the links the customer's views declare from that area's tables
    f:overlap        whether item codes match between areas
    f:vfield:<T>.<F> one measure or field of a table in the customer's views
    f:column:<T>.<C> one column of a table read directly: type, fill and distinct count
    """
    kind, _, name = str(fid)[len(FACT_PREFIX) :].partition(":")
    if kind == "table":
        for t in profile.get("tables", []):
            if _short(t.get("table", "")).upper() == _short(name).upper():
                return {"fact": fid, "table": t.get("table"), "rows": t.get("rows"),
                        "columns": t.get("columns", [])[:80]}  # fmt: skip
        return None
    if kind == "vtable":
        for v in profile.get("semantic_views", []):
            for t in v.get("tables", []):
                if str(t.get("table", "")).upper() == name.upper():
                    return {"fact": fid, "view": v.get("view"), **t}
        return None
    if kind == "vfield":
        table, _, field = name.rpartition(".")
        for v in profile.get("semantic_views", []):
            for t in v.get("tables", []):
                if str(t.get("table", "")).upper() != table.upper():
                    continue
                for group, word in (("metrics", "measure"), ("dimensions", "field")):
                    for f in t.get(group, []):
                        if str(f.get("name", "")).upper() == field.upper():
                            return {"fact": fid, "view": v.get("view"), "table": t.get("table"),
                                    word: f, "measured": t.get("measured")}  # fmt: skip
        return None
    if kind == "column":
        table, _, column = name.rpartition(".")
        for t in profile.get("tables", []):
            if _short(t.get("table", "")).upper() == _short(table).upper():
                for c in t.get("columns", []):
                    if str(c.get("column", "")).upper() == column.upper():
                        return {
                            "fact": fid,
                            "table": t.get("table"),
                            "rows": t.get("rows"),
                            "column": c,
                        }
        return None
    if kind == "history":
        tp = profile.get("time_profile")
        return {"fact": fid, **tp} if tp else None
    if kind == "rows":
        for c in profile.get("categories", []):
            if str(c.get("column", "")).upper() == name.upper():
                return {"fact": fid, **c}
        return None
    if kind == "links":
        found = [
            {"view": v.get("view"), "link": r}
            for v in profile.get("semantic_views", [])
            for r in v.get("relationships", [])
            if (m := _LINK.match(str(r))) and area_of(m.group(1)) == name
        ]
        return {"fact": fid, "area": name, "links": found} if found else None
    if kind == "overlap":
        found_overlaps = profile.get("key_overlaps") or []
        return {"fact": fid, "key_overlaps": found_overlaps} if found_overlaps else None
    return None
