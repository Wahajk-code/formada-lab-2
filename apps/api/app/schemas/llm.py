"""The card schema the LLM must return (spec: LLM contract), plus decision_used (ADR 0013)."""

from typing import Literal

from pydantic import BaseModel


class CardDraft(BaseModel):
    signal_id: str
    title: str
    what: str
    so_what: str
    now_what: str
    decision_used: str
    expected_impact: float
    impact_unit: str
    confidence: float
    suggested_window_days: int
    suggested_metric_key: str


class CardBatch(BaseModel):
    cards: list[CardDraft]


class CardCheck(BaseModel):
    signal_id: str
    verdict: Literal["send", "fix", "block"]
    problem: str  # one sentence; empty when send


class CardChecks(BaseModel):
    results: list[CardCheck]


class CardScore(BaseModel):
    signal_id: str
    true: int  # 1 to 5 on each of the seven tests of docs/card-quality.md
    fair: int
    material: int
    specific: int
    honest: int
    plain: int
    would_send: bool
    weakest: str
    why: str


class CardScores(BaseModel):
    results: list[CardScore]


class TranslationOut(BaseModel):
    """Translator agent output (ADR 0022)."""

    title: str
    what: str
    so_what: str
    now_what: str


class RuleDraftOut(BaseModel):
    """Rule drafter agent output (ADR 0022)."""

    text: str
