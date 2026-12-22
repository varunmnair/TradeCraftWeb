"""Deterministic tests for the refined SWING exit rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from core.exit_candidates import ExitAction, ExitReasonCode, ExitStrategy, ExitTrend, ExitUrgency
from core.exit_config import ExitConfig
from core.services.swing_exit_evaluation import (
    ExitEvaluationInput,
    SwingExitEvaluationService,
    TrendClassification,
)


class FixedTrendEvaluator(SwingExitEvaluationService):
    def __init__(
        self, trend: ExitTrend, *, metrics: dict | None = None, config: ExitConfig | None = None
    ):
        super().__init__(config or ExitConfig())
        self.trend = trend
        self.metrics = {"atr": 2.0, "support": 90.0, "resistance": 200.0, **(metrics or {})}

    def classify_trend(self, candles):
        return TrendClassification(self.trend, dict(self.metrics))


def make_input(**overrides):
    values = {
        "symbol": "TEST",
        "exchange": "NSE",
        "broker_connection_id": 1,
        "trading_type": __import__(
            "core.exit_candidates", fromlist=["ExitTradingType"]
        ).ExitTradingType.SWING,
        "quantity": 100,
        "average_price": 100.0,
        "cmp": 105.0,
        "candles": [],
        "holding_age_days": 10,
        "allocation": 20_000.0,
        "sellable_quantity": 100,
        "reserved_sell_quantity": 0,
        "trade_history_reliable": True,
        "holdings_fresh": True,
        "cmp_fresh": True,
    }
    values.update(overrides)
    return ExitEvaluationInput(**values)


def _candles(closes: list[float]) -> list[dict]:
    return [
        {
            "trade_date": date(2025, 1, 1) + timedelta(days=i),
            "open": c,
            "high": c + 0.5,
            "low": c - 0.5,
            "close": c,
            "volume": 1000,
        }
        for i, c in enumerate(closes)
    ]


def test_falling_trend_with_support_intact_is_review():
    candidate = FixedTrendEvaluator(ExitTrend.FALLING).evaluate(make_input(cmp=97.0))
    assert candidate.exit_action == ExitAction.REVIEW
    assert (
        candidate.supporting_metrics["decision_trace"]["primary_rule"]
        == "FALLING_TREND_NO_CONFIRMED_BREAKDOWN"
    )


def test_support_break_two_closes_is_confirmed():
    candles = _candles([110.0] * 60 + [98.0, 97.0])
    cfg = ExitConfig(support_confirmation_method="TWO_CLOSES", support_confirmation_closes=2)
    result = SwingExitEvaluationService(cfg)._support_break_confirmation(
        candles, cmp=97.0, support=105.0, atr=2.0
    )
    assert result["confirmed"] is True


def test_support_break_atr_buffer_method():
    candles = _candles([110.0] * 60 + [98.0])
    cfg = ExitConfig(support_confirmation_method="ATR_BUFFER", support_break_atr_threshold=0.5)
    result = SwingExitEvaluationService(cfg)._support_break_confirmation(
        candles, cmp=98.0, support=105.0, atr=4.0
    )
    assert result["confirmed"] is True


def test_thesis_invalidation_overrides_recovery():
    candidate = FixedTrendEvaluator(ExitTrend.POTENTIAL_RECOVERY).evaluate(
        make_input(cmp=95.0, thesis_break_price=100.0)
    )
    assert candidate.exit_action == ExitAction.FULL
    assert candidate.urgency == ExitUrgency.CRITICAL
    assert ExitReasonCode.THESIS_INVALIDATED.value in candidate.supporting_metrics["reason_codes"]


def test_hard_risk_limit_breach_is_high_priority():
    candidate = FixedTrendEvaluator(ExitTrend.STRONG).evaluate(
        make_input(cmp=94.0, hard_risk_limit_price=95.0)
    )
    assert candidate.exit_action == ExitAction.FULL
    assert (
        ExitReasonCode.HARD_RISK_LIMIT_BREACHED.value
        in candidate.supporting_metrics["reason_codes"]
    )


def test_deep_loss_deterioration_exits_but_recovery_reviews():
    deteriorating = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND).evaluate(make_input(cmp=80.0))
    recovering = FixedTrendEvaluator(ExitTrend.POTENTIAL_RECOVERY).evaluate(make_input(cmp=80.0))
    assert deteriorating.exit_action == ExitAction.FULL
    assert recovering.exit_action == ExitAction.REVIEW


@pytest.mark.parametrize("profit", [3.0, 5.0, 8.0, 10.0])
def test_strong_trend_profit_holds_and_protects(profit):
    candidate = FixedTrendEvaluator(ExitTrend.STRONG).evaluate(make_input(cmp=100 + profit))
    if profit == 3.0:
        assert candidate.exit_action == ExitAction.HOLD_AND_PROTECT
        assert candidate.exit_strategy == ExitStrategy.PROFIT_PROTECTION
    else:
        assert candidate.exit_action == ExitAction.HOLD_AND_PROTECT
        assert candidate.exit_strategy == ExitStrategy.PROFIT_PROTECTION


def test_strong_trend_over_allocated_partial_uses_protection_fraction():
    candidate = FixedTrendEvaluator(ExitTrend.STRONG).evaluate(
        make_input(cmp=105.0, allocation=8_000.0)
    )
    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.suggested_sell_quantity == 25


def test_weakening_uptrend_profit_never_forces_full_exit():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND).evaluate(make_input(cmp=110.0))
    assert candidate.exit_action in {ExitAction.PARTIAL, ExitAction.HOLD_AND_PROTECT}


def test_sideways_profit_partial_uses_booking_fraction():
    candidate = FixedTrendEvaluator(ExitTrend.SIDEWAYS).evaluate(make_input(cmp=110.0))
    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.suggested_sell_quantity == 50


def test_potential_recovery_is_not_mixed_with_unknown():
    candles = _candles([150 - i for i in range(60)] + [98, 100, 103])
    result = SwingExitEvaluationService().classify_trend(candles)
    assert result.trend != ExitTrend.UNKNOWN
    assert result.trend != ExitTrend.FALLING


def test_baseline_flag_preserves_falling_full_exit():
    cfg = replace(
        ExitConfig(),
        refined_trend_enabled=False,
        refined_capital_protection_enabled=False,
        refined_hold_protect_enabled=False,
        structure_aware_trigger_enabled=False,
    )
    candidate = FixedTrendEvaluator(ExitTrend.FALLING, config=cfg).evaluate(make_input(cmp=107.0))
    assert candidate.exit_action == ExitAction.FULL


def test_atr_trigger_and_structure_trigger_are_exposed():
    candidate = FixedTrendEvaluator(
        ExitTrend.SIDEWAYS, metrics={"atr": 2.0, "support": 100.0}
    ).evaluate(make_input(cmp=110.0))
    details = candidate.supporting_metrics["trigger_calculation"]
    assert details["atr_trigger"] is not None
    assert details["structure_trigger"] is not None
    assert candidate.trigger_method in {"STRUCTURE_AWARE", "ATR_BASELINE"}


def test_missing_support_has_no_structure_trigger():
    candidate = FixedTrendEvaluator(
        ExitTrend.STRONG, metrics={"atr": 2.0, "support": None}
    ).evaluate(make_input(cmp=110.0))
    details = candidate.supporting_metrics["trigger_calculation"]
    assert details["structure_trigger"] is None


def test_existing_higher_trigger_is_not_lowered():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND).evaluate(
        make_input(cmp=110.0, existing_sell_trigger=109.5)
    )
    assert any("no upward revision" in warning.lower() for warning in candidate.trigger_warnings)


def test_tick_size_rounding_preserves_baseline():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND, metrics={"atr": 1.1}).evaluate(
        make_input(cmp=100.0, tick_size=0.1)
    )
    assert candidate.suggested_trigger == 98.3


def test_non_executable_review_candidate_has_decision_trace():
    candidate = FixedTrendEvaluator(ExitTrend.FALLING).evaluate(
        make_input(cmp=97.0, sellable_quantity=None, sellable_quantity_reliable=False)
    )
    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.is_selectable is False
    assert candidate.supporting_metrics["decision_trace"]["execution_eligible"] is False
