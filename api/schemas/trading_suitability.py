from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class TradingSuitabilityItem(BaseModel):
    symbol: str
    exchange: str = "NSE"
    trading_type: str
    suitability_status: str
    evaluation_score: float | None = None
    reasons: list[str] = Field(default_factory=list)
    evaluated_at: datetime | None = None


class TradingSuitabilityListResponse(BaseModel):
    symbol: str
    exchange: str = "NSE"
    results: list[TradingSuitabilityItem]
