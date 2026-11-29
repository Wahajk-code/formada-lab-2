# ruff: noqa: E501  (the plain-words docstring)
"""Answering the questions a mapping asks, from our side.

Each shape the mapper proposes ends with questions: which code is the PO number, is freight repeated
on every line. Until now they waited for the client. The team often knows (or has just worked it out
in the chat), so it can answer on the client's behalf. The answer is kept in the mapping's own answer
(`question_answers`, by shape and question), with who gave it, so it travels with every edited copy,
shows under "Decisions so far", and goes to the AI on the next run so it is applied and not asked
again. A full rerun starts from the saved answers of the last proposal, not from nothing.

Pure: no I/O.
"""

import hashlib
from typing import Any

MIN, MAX = 3, 2000


def key_of(archetype: str, question: str) -> str:
    digest = hashlib.sha1(" ".join(question.lower().split()).encode()).hexdigest()[:10]
    return f"{archetype}:{digest}"


def _shape(out: dict[str, Any], archetype: str) -> dict[str, Any]:
    for a in out.get("archetypes", []):
        if a.get("archetype") == archetype:
            return dict(a)
    raise ValueError("that shape is not in the mapping")


def set_answer(
    out: dict[str, Any], archetype: str, question: str, answer: str | None, by: str, at: str
) -> dict[str, Any]:
    """A copy of the mapping with one question answered by the team, or reopened (answer None)."""
    if question not in _shape(out, archetype).get("questions", []):
        raise ValueError("that question is not on this shape")
    k = key_of(archetype, question)
    new = {**out, "question_answers": {**(out.get("question_answers") or {})}}
    if answer is None or not answer.strip():
        new["question_answers"].pop(k, None)
        return new
    text = " ".join(answer.split())
    if len(text) < MIN:
        raise ValueError("write the answer in a few words")
    new["question_answers"][k] = {
        "archetype": archetype,
        "question": question,
        "answer": text[:MAX],
        "by": by,
        "at": at,
    }
    return new


def answer_of(out: dict[str, Any], archetype: str, question: str) -> dict[str, Any] | None:
    found = (out.get("question_answers") or {}).get(key_of(archetype, question))
    return dict(found) if found else None


def answered(out: dict[str, Any]) -> list[dict[str, Any]]:
    """Every answered question that is still on its shape, for the AI and the decisions list."""
    rows = []
    for a in out.get("archetypes", []):
        for q in a.get("questions", []):
            found = answer_of(out, str(a["archetype"]), q)
            if found:
                rows.append(found)
    return rows


def open_questions(out: dict[str, Any]) -> list[dict[str, str]]:
    """The questions nobody has answered yet."""
    return [
        {"archetype": str(a["archetype"]), "question": q}
        for a in out.get("archetypes", [])
        for q in a.get("questions", [])
        if not answer_of(out, str(a["archetype"]), q)
    ]
