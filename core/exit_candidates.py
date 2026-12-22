"""Typed models for the Swing Exit Candidate pipeline.

This module is intentionally independent of the legacy exit scorer, the legacy
WROI trend calculation, and the legacy Exit Action logic.  Entry candidates use
different semantics (BUY/accumulation), so they keep their own models in
``core.candidates``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any


class ExitTradingType(str, Enum):
    SWING = "SWING"
    LONG = "LONG"
    DAY = "DAY"


class ExitTrend(str, Enum):
    STRONG = "STRONG"
    WEAKENING_UPTREND = "WEAKENING_UPTREND"
    # Backward-compat value retained for historical stored results.
    WEAKENING = "WEAKENING"
    SIDEWAYS = "SIDEWAYS"
    MIXED = "MIXED"
    FALLING = "FALLING"
    POTENTIAL_RECOVERY = "POTENTIAL_RECOVERY"
    UNKNOWN = "UNKNOWN"


class ExitAction(str, Enum):
    FULL = "FULL"
    PARTIAL = "PARTIAL"
    HOLD_AND_PROTECT = "HOLD_AND_PROTECT"
    REVIEW = "REVIEW"
    NO_ACTION = "NO_ACTION"


class ExitStrategy(str, Enum):
    CAPITAL_PROTECTION = "CAPITAL_PROTECTION"
    PROFIT_BOOKING = "PROFIT_BOOKING"
    PROFIT_PROTECTION = "PROFIT_PROTECTION"
    CAPITAL_RECOVERY = "CAPITAL_RECOVERY"
    CAPITAL_EFFICIENCY = "CAPITAL_EFFICIENCY"


class ExitUrgency(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ExitDataQuality(str, Enum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    UNAVAILABLE = "UNAVAILABLE"


class ExitReasonCode(str, Enum):
    THESIS_BREAK = "THESIS_BREAK"
    THESIS_INVALIDATED = "THESIS_INVALIDATED"
    HARD_RISK_LIMIT_BREACHED = "HARD_RISK_LIMIT_BREACHED"
    SUPPORT_BREAKDOWN = "SUPPORT_BREAKDOWN"
    SUPPORT_BREAK_CONFIRMED = "SUPPORT_BREAK_CONFIRMED"
    SUPPORT_BREAK_UNCONFIRMED = "SUPPORT_BREAK_UNCONFIRMED"
    FALLING_TREND = "FALLING_TREND"
    WEAKENING_TREND = "WEAKENING_TREND"
    DEEP_UNREALIZED_LOSS = "DEEP_UNREALIZED_LOSS"
    PROFIT_REVIEW_REACHED = "PROFIT_REVIEW_REACHED"
    PROFIT_AT_RISK = "PROFIT_AT_RISK"
    STRONG_TREND = "STRONG_TREND"
    OVER_ALLOCATED = "OVER_ALLOCATED"
    FULLY_ALLOCATED = "FULLY_ALLOCATED"
    LIGHT_ALLOCATION = "LIGHT_ALLOCATION"
    PARTIAL_PROFIT_BOOKING = "PARTIAL_PROFIT_BOOKING"
    HOLD_AND_PROTECT = "HOLD_AND_PROTECT"
    DA_RECOVERY_ELIGIBLE = "DA_RECOVERY_ELIGIBLE"
    DA_COOLING_PERIOD = "DA_COOLING_PERIOD"
    DA_HISTORY_UNAVAILABLE = "DA_HISTORY_UNAVAILABLE"
    HOLDING_AGE_REVIEW = "HOLDING_AGE_REVIEW"
    HOLDING_AGE_UNAVAILABLE = "HOLDING_AGE_UNAVAILABLE"
    ALLOCATION_UNAVAILABLE = "ALLOCATION_UNAVAILABLE"
    INSUFFICIENT_OHLCV = "INSUFFICIENT_OHLCV"
    CMP_UNAVAILABLE = "CMP_UNAVAILABLE"
    SELLABLE_QUANTITY_UNVERIFIED = "SELLABLE_QUANTITY_UNVERIFIED"
    SELL_ORDER_STATE_UNAVAILABLE = "SELL_ORDER_STATE_UNAVAILABLE"
    EXISTING_SELL_ORDER_RESERVED = "EXISTING_SELL_ORDER_RESERVED"
    RECOVERY_EMERGING = "RECOVERY_EMERGING"
    RECOVERY_CONFIRMED = "RECOVERY_CONFIRMED"
    NO_UPWARD_REVISION = "NO_UPWARD_REVISION"
    NO_ACTION = "NO_ACTION"


REASON_MESSAGES: dict[ExitReasonCode, str] = {
    ExitReasonCode.THESIS_BREAK: "Price is at or below the thesis-break level.",
    ExitReasonCode.THESIS_INVALIDATED: "The original trade thesis is invalidated at the current price.",
    ExitReasonCode.HARD_RISK_LIMIT_BREACHED: "Price has breached the configured hard risk limit.",
    ExitReasonCode.SUPPORT_BREAKDOWN: "Price has broken below recent support.",
    ExitReasonCode.SUPPORT_BREAK_CONFIRMED: "Support breakdown is confirmed by completed-candle evidence.",
    ExitReasonCode.SUPPORT_BREAK_UNCONFIRMED: "Price is near or below support, but breakdown is not confirmed.",
    ExitReasonCode.FALLING_TREND: "Price structure and moving averages are falling.",
    ExitReasonCode.WEAKENING_TREND: "Momentum has weakened from the prior trend.",
    ExitReasonCode.DEEP_UNREALIZED_LOSS: "Unrealized loss is deep enough to require manual review.",
    ExitReasonCode.PROFIT_REVIEW_REACHED: "Unrealized profit has reached the review threshold.",
    ExitReasonCode.PROFIT_AT_RISK: "Profit is exposed to a weakening trend or structure.",
    ExitReasonCode.STRONG_TREND: "Trend remains strong; capital can stay deployed with protection.",
    ExitReasonCode.OVER_ALLOCATED: "Position is above the approved allocation tolerance.",
    ExitReasonCode.FULLY_ALLOCATED: "Position is within the full-allocation tolerance band.",
    ExitReasonCode.LIGHT_ALLOCATION: "Position is small relative to the approved allocation.",
    ExitReasonCode.PARTIAL_PROFIT_BOOKING: "Booking a portion of the position protects realized gains.",
    ExitReasonCode.HOLD_AND_PROTECT: "No immediate exit is required; protect the position with a trigger.",
    ExitReasonCode.DA_RECOVERY_ELIGIBLE: "Averaged position is near cost; recovering capital is reasonable while the outlook is weak.",
    ExitReasonCode.DA_COOLING_PERIOD: "A recent averaging purchase or sale is still inside the cooling period.",
    ExitReasonCode.DA_HISTORY_UNAVAILABLE: "Reliable trade history is unavailable, so DA participation cannot be confirmed.",
    ExitReasonCode.HOLDING_AGE_REVIEW: "Holding age has crossed a review interval.",
    ExitReasonCode.HOLDING_AGE_UNAVAILABLE: "Reliable holding age could not be determined.",
    ExitReasonCode.ALLOCATION_UNAVAILABLE: "Approved allocation is missing; utilization cannot be measured.",
    ExitReasonCode.INSUFFICIENT_OHLCV: "OHLCV history is insufficient for a trend classification.",
    ExitReasonCode.CMP_UNAVAILABLE: "Current market price is unavailable.",
    ExitReasonCode.SELLABLE_QUANTITY_UNVERIFIED: "Confirmed sellable quantity could not be verified.",
    ExitReasonCode.SELL_ORDER_STATE_UNAVAILABLE: "Existing SELL order state could not be verified.",
    ExitReasonCode.EXISTING_SELL_ORDER_RESERVED: "Existing active SELL orders reserve part of the sellable quantity.",
    ExitReasonCode.RECOVERY_EMERGING: "Early recovery signals are present, but a full trend reversal is not confirmed.",
    ExitReasonCode.RECOVERY_CONFIRMED: "Recovery is confirmed by price structure and moving-average alignment.",
    ExitReasonCode.NO_UPWARD_REVISION: "Suggested trigger is not above the existing SELL trigger; no upward revision is permitted.",
    ExitReasonCode.NO_ACTION: "No exit condition is active.",
}


@dataclass
class ExitCandidateSummary:
    total: int = 0
    executable: int = 0
    full_exit: int = 0
    partial_exit: int = 0
    hold_and_protect: int = 0
    review: int = 0
    no_action: int = 0
    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    estimated_proceeds: float = 0.0


@dataclass
class ExitCandidate:
    candidate_id: str
    symbol: str
    exchange: str | None
    broker_connection_id: int | None
    trading_type: ExitTradingType
    profit_pct: float | None
    holding_age_days: int | None
    allocation_utilization_pct: float | None
    trend: ExitTrend
    exit_strategy: ExitStrategy
    exit_action: ExitAction
    urgency: ExitUrgency
    suggested_sell_quantity: int
    cmp: float | None
    suggested_trigger: float | None
    trigger_gap_pct: float | None
    estimated_proceeds: float
    is_selectable: bool
    trigger_method: str | None = None
    trigger_reason: str | None = None
    trigger_warnings: list[str] = field(default_factory=list)
    decision_trace: dict[str, Any] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    supporting_metrics: dict[str, Any] = field(default_factory=dict)
    data_quality: ExitDataQuality = ExitDataQuality.UNAVAILABLE
    evaluated_at: str = ""


@dataclass
class ExitCandidateResult:
    session_id: str | None
    broker: str | None
    broker_connection_id: int | None
    trading_type: ExitTradingType
    status: str
    candidates: list[ExitCandidate] = field(default_factory=list)
    summary: ExitCandidateSummary = field(default_factory=ExitCandidateSummary)
    data_quality: ExitDataQuality | None = None
    evaluated_at: str = ""
    message: str | None = None


def _serializable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _serializable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serializable(item) for item in value]
    return value


def candidate_to_dict(candidate: ExitCandidate) -> dict[str, Any]:
    return _serializable(asdict(candidate))


def result_to_dict(result: ExitCandidateResult) -> dict[str, Any]:
    return _serializable(asdict(result))


def not_evaluated_result(
    *,
    trading_type: ExitTradingType,
    session_id: str | None = None,
    broker: str | None = None,
    broker_connection_id: int | None = None,
    evaluated_at: str,
) -> ExitCandidateResult:
    """Return an explicit NOT_EVALUATED result without placeholder candidates."""
    return ExitCandidateResult(
        session_id=session_id,
        broker=broker,
        broker_connection_id=broker_connection_id,
        trading_type=trading_type,
        status="NOT_EVALUATED",
        candidates=[],
        summary=ExitCandidateSummary(),
        data_quality=None,
        evaluated_at=evaluated_at,
        message=(
            f"{trading_type.value} exit evaluation is not implemented in Phase 1. "
            "Select SWING to evaluate exit candidates."
        ),
    )
