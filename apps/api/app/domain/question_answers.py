# ruff: noqa: E501  (the plain-words docstring)
"""Answering the guide's open questions ourselves, not only through the client.

Discovery ends with questions: some for the client, some for the team. Until now only the client could
answer one, by replying in their own onboarding. The team often knows the answer (or can work it out
with the chat from what the scan measured), so it can answer too, on the client's behalf. The answer
is kept in the guide's own answer (`question_answers`, by card id) with who gave it, so it travels
with every edited copy of the proposal, is shown wherever the question is, and is told to the AI that
maps the data. A full rerun is a fresh analysis, so it starts with every question open again.

Pure: no I/O.
"""

from typing import Any

from app.domain import discovery_cards as dc

MIN, MAX = 3, 2000


def question_id(question: dict[str, Any]) -> str:
    return dc.card_id("question", question)


def answer_of(out: dict[str, Any], question: dict[str, Any]) -> dict[str, Any] | None:
    found = (out.get("question_answers") or {}).get(question_id(question))
    return dict(found) if found else None


def set_answer(
    out: dict[str, Any], qid: str, answer: str | None, by: str, at: str
) -> dict[str, Any]:
    """A copy of the answer with one question answered by the team, or reopened (answer None)."""
    if qid not in {question_id(q) for q in out.get("questions", [])}:
        raise ValueError("that question is not in the guide")
    new = {**out, "question_answers": {**(out.get("question_answers") or {})}}
    if answer is None or not answer.strip():
        new["question_answers"].pop(qid, None)
        return new
    text = " ".join(answer.split())
    if len(text) < MIN:
        raise ValueError("write the answer in a few words")
    new["question_answers"][qid] = {"answer": text[:MAX], "by": by, "at": at, "source": "team"}
    return new


def answered(out: dict[str, Any]) -> list[dict[str, Any]]:
    """Every answered question with its answer, for the AI and for the decisions list."""
    rows = []
    for q in out.get("questions", []):
        a = answer_of(out, q)
        if a:
            rows.append({"question": q.get("question"), "to": q.get("to"), **a})
    return rows


def unanswered_for_client(out: dict[str, Any]) -> list[dict[str, Any]]:
    """The client's questions that nobody on the team has answered yet."""
    return [
        q for q in out.get("questions", []) if q.get("to") == "client" and not answer_of(out, q)
    ]
