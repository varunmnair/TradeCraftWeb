from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


class CapitalSummaryResponse(BaseModel):
    trading_capital: Decimal
    safety_reserve_pct: Decimal
    deployment_limit: Decimal
    holdings_invested: Decimal
    outstanding_buy_commitment: Decimal
    committed_capital: Decimal
    raw_headroom: Decimal
    deployment_headroom: Decimal
    data_quality: Literal["COMPLETE", "PARTIAL", "UNAVAILABLE"]
    warnings: list[str] = Field(default_factory=list)
    missing_sources: list[str] = Field(default_factory=list)
    calculated_at: str
    broker_connection_id: int | None = None
    broker_name: str | None = None
    breakdown: dict[str, Any] = Field(default_factory=dict)
