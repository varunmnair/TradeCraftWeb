"""Pydantic schemas for Swing Exit Candidates (Phase 1)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

TradingType = Literal["SWING", "LONG", "DAY"]


class ExitCandidateGenerateRequest(BaseModel):
    session_id: str = Field(description="Active trading session id")
    trading_type: TradingType = Field(
        description="Explicit trading type; only SWING is evaluated in Phase 1"
    )
    broker_connection_id: int | None = Field(
        default=None,
        description="Optional broker connection scope; must match the session",
    )


class ExitCandidateGenerateResponse(BaseModel):
    job_id: int
    session_id: str
    trading_type: TradingType


class ExitCandidateSchema(BaseModel):
    candidate_id: str
    symbol: str
    exchange: str | None = None
    broker_connection_id: int | None = None
    trading_type: str
    profit_pct: float | None = None
    holding_age_days: int | None = None
    allocation_utilization_pct: float | None = None
    trend: str
    exit_strategy: str
    exit_action: str
    urgency: str
    suggested_sell_quantity: int = 0
    cmp: float | None = None
    suggested_trigger: float | None = None
    trigger_gap_pct: float | None = None
    trigger_method: str | None = None
    trigger_reason: str | None = None
    trigger_warnings: list[str] = Field(default_factory=list)
    decision_trace: dict[str, Any] = Field(default_factory=dict)
    estimated_proceeds: float = 0.0
    is_selectable: bool = False
    reasons: list[str] = Field(default_factory=list)
    supporting_metrics: dict[str, Any] = Field(default_factory=dict)
    data_quality: str
    evaluated_at: str


class ExitCandidateSummarySchema(BaseModel):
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


class ExitCandidateResultSchema(BaseModel):
    session_id: str | None = None
    broker: str | None = None
    broker_connection_id: int | None = None
    trading_type: str
    status: str
    candidates: list[ExitCandidateSchema] = Field(default_factory=list)
    summary: ExitCandidateSummarySchema = Field(default_factory=ExitCandidateSummarySchema)
    data_quality: str | None = None
    evaluated_at: str
    message: str | None = None


class ExitSellPlaceOrderRequest(BaseModel):
    candidate_id: str = Field(description="Stable exit candidate identifier from the latest result")
    quantity: int = Field(gt=0, description="SELL quantity to place")
    trigger_price: float = Field(gt=0, description="GTT trigger price")
    limit_price: float | None = Field(
        default=None, gt=0, description="Limit price; defaults to trigger when omitted"
    )


class ExitSellPlaceRequest(BaseModel):
    session_id: str = Field(description="Active trading session id")
    trading_type: TradingType = Field(description="Trading type; only SWING is supported")
    broker_connection_id: int | None = Field(
        default=None, description="Broker connection scope; must match session"
    )
    evaluated_at: str = Field(description="evaluated_at from the latest exit candidate result")
    orders: list[ExitSellPlaceOrderRequest] = Field(min_length=1)
    idempotency_key: str | None = Field(default=None, max_length=255)


class ExitSellPlaceOrderResult(BaseModel):
    candidate_id: str | None = None
    symbol: str
    exchange: str | None = None
    quantity: int
    trigger_price: float
    limit_price: float | None = None
    cmp: float | None = None
    estimated_proceeds: float | None = None
    status: str
    broker_order_id: str | None = None
    message: str | None = None


class ExitSellPlaceResponse(BaseModel):
    session_id: str
    trading_type: TradingType
    evaluated_at: str | None = None
    results: list[ExitSellPlaceOrderResult] = Field(default_factory=list)
    replayed: bool = False
    placement_status: str | None = None


# ---------------------------------------------------------------------------
# Phase 4: SELL GTT protection and upward trigger revisions
# ---------------------------------------------------------------------------


class ExitSellProtectionRowSchema(BaseModel):
    gtt_id: str | None = None
    symbol: str
    exchange: str | None = None
    broker: str | None = None
    quantity: int = 0
    cmp: float | None = None
    current_trigger: float | None = None
    trigger_gap_pct: float | None = None
    suggested_trigger: float | None = None
    suggested_gap_pct: float | None = None
    suggested_limit_price: float | None = None
    improvement_pct: float | None = None
    atr: float | None = None
    order_price: float | None = None
    protection_status: str
    protected_quantity: int = 0
    holding_quantity: int = 0
    unprotected_quantity: int = 0
    sellable_quantity: int | None = None
    revision_available: bool = False
    revision_mode: str = "unsupported"
    revision_reason: str | None = None
    revision_reason_code: str | None = None
    requires_explicit_approval: bool = False
    broker_status: str | None = None
    last_revised_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class ExitSellProtectionResponse(BaseModel):
    session_id: str
    broker: str | None = None
    broker_connection_id: int | None = None
    generated_at: str
    rows: list[ExitSellProtectionRowSchema] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    data_quality: str = "COMPLETE"


class ExitRevisionReviewRequest(BaseModel):
    session_id: str = Field(description="Active trading session id")
    broker_connection_id: int | None = Field(
        default=None, description="Broker connection scope; must match session"
    )
    gtt_id: str = Field(min_length=1, description="Broker GTT id of the active SELL GTT")
    proposed_trigger: float | None = Field(
        default=None, gt=0, description="Optional manual upward trigger override"
    )
    proposed_limit_price: float | None = Field(
        default=None, gt=0, description="Optional related limit price"
    )
    allow_cancel_replace: bool = Field(
        default=False,
        description="Explicitly approve cancel-and-replace when the broker requires it",
    )


class ExitRevisionProposalSchema(BaseModel):
    gtt_id: str | None = None
    symbol: str
    exchange: str | None = None
    broker: str | None = None
    quantity: int = 0
    cmp: float | None = None
    current_trigger: float | None = None
    current_limit_price: float | None = None
    proposed_trigger: float | None = None
    proposed_limit_price: float | None = None
    suggested_trigger: float | None = None
    atr: float | None = None
    current_gap_pct: float | None = None
    proposed_gap_pct: float | None = None
    improvement_pct: float | None = None
    tick_size: float | None = None
    revision_mode: str = "unsupported"
    requires_explicit_approval: bool = False
    last_revised_at: str | None = None
    holding_quantity: int = 0
    sellable_quantity: int | None = None
    protected_quantity: int = 0
    unprotected_quantity: int = 0
    protection_status: str = "STATUS_UNKNOWN"


class ExitRevisionReviewResponse(BaseModel):
    status: str
    proposal: ExitRevisionProposalSchema
    reasons: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)


class ExitRevisionConfirmRequest(ExitRevisionReviewRequest):
    idempotency_key: str | None = Field(default=None, max_length=255)


class ExitRevisionConfirmResponse(BaseModel):
    status: str
    symbol: str
    exchange: str | None = None
    broker: str | None = None
    gtt_id: str | None = None
    quantity: int = 0
    cmp: float | None = None
    previous_trigger: float | None = None
    requested_trigger: float | None = None
    confirmed_trigger: float | None = None
    confirmed_quantity: int | None = None
    previous_limit_price: float | None = None
    requested_limit_price: float | None = None
    suggested_trigger: float | None = None
    atr: float | None = None
    revision_mode: str = "unsupported"
    broker_order_id: str | None = None
    broker_status: str | None = None
    protection_status: str = "STATUS_UNKNOWN"
    protection_lost: bool = False
    cancellation_status: str | None = None
    replacement_status: str | None = None
    cancelled_gtt_id: str | None = None
    replacement_gtt_id: str | None = None
    message: str = ""
    replayed: bool = False
    placement_status: str | None = None
