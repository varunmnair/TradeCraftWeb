from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator


class UserTradingSettingsResponse(BaseModel):
    trading_capital: Decimal = Field(default=Decimal("1000000"))
    safety_reserve_pct: Decimal = Field(default=Decimal("30"))
    active_opportunity_review_days: int = 60
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UserTradingSettingsUpdateRequest(BaseModel):
    trading_capital: Decimal = Field(...)
    safety_reserve_pct: Decimal = Field(...)
    active_opportunity_review_days: int = Field(...)

    @field_validator("trading_capital")
    @classmethod
    def validate_trading_capital(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("trading_capital must be positive")
        return value

    @field_validator("safety_reserve_pct")
    @classmethod
    def validate_safety_reserve_pct(cls, value: Decimal) -> Decimal:
        if value < 0 or value > 100:
            raise ValueError("safety_reserve_pct must be between 0 and 100")
        return value

    @field_validator("active_opportunity_review_days")
    @classmethod
    def validate_review_days(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("active_opportunity_review_days must be a positive integer")
        return value
