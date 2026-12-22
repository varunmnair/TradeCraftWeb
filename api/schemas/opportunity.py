from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class OpportunityComponentScores(BaseModel):
    trend_reversal: float | None = None
    entry_attractiveness: float | None = None
    swing_suitability: float | None = None
    investment_quality: float | None = None


class OpportunityEvaluationResponse(BaseModel):
    symbol: str
    exchange: str | None = None
    trading_type: str
    opportunity_state: str | None = None
    opportunity_score: float | None = None
    score_status: Literal["COMPLETE", "PARTIAL", "UNAVAILABLE"]
    entry_readiness: Literal["READY", "WATCH", "NOT_READY", "NOT_EVALUATED", "UNAVAILABLE"]
    component_scores: OpportunityComponentScores = Field(default_factory=OpportunityComponentScores)
    quality_tier: str | None = None
    swing_suitability: dict[str, Any] | None = None
    entry_levels_revision_required: bool = False
    reasons: list[str] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)
    evaluated_at: str | None = None
    cmp_source: str | None = None
    cmp_as_of: str | None = None


class OpportunityBulkEvaluateRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list)
    trading_type: str = "SWING"


class OpportunityBulkEvaluateResponse(BaseModel):
    results: list[OpportunityEvaluationResponse] = Field(default_factory=list)


class OpportunityRankingResponse(BaseModel):
    trading_type: str
    state: str
    confirmed: list[OpportunityEvaluationResponse] = Field(default_factory=list)
    provisional: list[OpportunityEvaluationResponse] = Field(default_factory=list)
