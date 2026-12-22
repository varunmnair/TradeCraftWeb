"""Deterministic engine tests for Swing Exit Candidates.

These tests exercise the independent ``SwingExitEvaluationService`` directly.
Trend classification is fixed per test so each rule can be asserted in
isolation from OHLCV classification (covered in test_swing_exit_trend.py).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from core.exit_candidates import (
    ExitAction,
    ExitReasonCode,
    ExitStrategy,
    ExitTradingType,
    ExitTrend,
    ExitUrgency,
)
from core.exit_config import ExitConfig
from core.services.swing_exit_evaluation import (
    ExitEvaluationInput,
    SwingExitEvaluationService,
    TrendClassification,
    UnsupportedTradingTypeError,
)


class FixedTrendEvaluator(SwingExitEvaluationService):
    def __init__(self, trend: ExitTrend, *, metrics: dict | None = None, config=None):
        super().__init__(config or ExitConfig())
        self.trend = trend
        self.metrics = {
            "atr": 2.0,
            "support": 90.0,
            "resistance": 200.0,
            **(metrics or {}),
        }

    def classify_trend(self, candles):
        return TrendClassification(self.trend, dict(self.metrics))

    def _support_break_confirmation(self, candles, *, cmp, support, atr):
        confirmed = self.metrics.get("support_break_confirmed", False)
        return {
            "method": "TEST_FIXTURE",
            "confirmed": confirmed,
            "unconfirmed_break": bool(not confirmed and support and cmp and cmp < support),
            "support": support,
            "atr": atr,
            "reference_support": support,
            "confirmation_closes_below_support": 2 if confirmed else 0,
            "reason": "test_fixture",
        }


def make_input(**overrides) -> ExitEvaluationInput:
    values = {
        "symbol": "INFY",
        "exchange": "NSE",
        "broker_connection_id": 11,
        "trading_type": ExitTradingType.SWING,
        "quantity": 100,
        "average_price": 100.0,
        "cmp": 110.0,
        "candles": [],
        "holding_age_days": 10,
        "holding_age_reliable": True,
        "allocation": 20_000.0,
        "thesis_break_price": None,
        "sellable_quantity": 100,
        "sellable_quantity_reliable": True,
        "reserved_sell_quantity": 0,
        "sell_order_state_reliable": True,
        "trade_history_reliable": True,
        "da_participation": False,
        "holdings_fresh": True,
        "cmp_fresh": True,
    }
    values.update(overrides)
    return ExitEvaluationInput(**values)


def test_thesis_break_full_exit_is_critical():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(cmp=95.0, thesis_break_price=100.0)
    )

    assert candidate.exit_action == ExitAction.FULL
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_PROTECTION
    assert candidate.urgency == ExitUrgency.CRITICAL
    assert candidate.suggested_sell_quantity == 100
    assert candidate.is_selectable is True
    assert ExitReasonCode.THESIS_INVALIDATED.value in candidate.supporting_metrics["reason_codes"]


def test_thesis_break_without_verified_sellable_quantity_is_review_only():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(
            cmp=95.0,
            thesis_break_price=100.0,
            sellable_quantity=None,
            sellable_quantity_reliable=False,
        )
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.urgency == ExitUrgency.CRITICAL
    assert candidate.is_selectable is False
    assert candidate.suggested_sell_quantity == 0
    assert (
        ExitReasonCode.SELLABLE_QUANTITY_UNVERIFIED.value
        in candidate.supporting_metrics["reason_codes"]
    )


def test_support_breakdown_with_falling_trend_exits_fully():
    candidate = FixedTrendEvaluator(
        ExitTrend.FALLING, metrics={"support": 100.0, "support_break_confirmed": True}
    ).evaluate(make_input(cmp=95.0))

    assert candidate.exit_action == ExitAction.FULL
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_PROTECTION
    assert candidate.urgency == ExitUrgency.HIGH
    assert (
        ExitReasonCode.SUPPORT_BREAK_CONFIRMED.value in candidate.supporting_metrics["reason_codes"]
    )


def test_deep_unrealized_loss_with_continuing_deterioration_exits_fully():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND).evaluate(
        make_input(cmp=80.0, average_price=100.0)
    )

    assert candidate.exit_action == ExitAction.FULL
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_PROTECTION
    assert candidate.urgency == ExitUrgency.HIGH
    assert ExitReasonCode.DEEP_UNREALIZED_LOSS.value in candidate.supporting_metrics["reason_codes"]


def test_deep_unrealized_loss_with_emerging_recovery_requires_review():
    candidate = FixedTrendEvaluator(ExitTrend.POTENTIAL_RECOVERY).evaluate(
        make_input(cmp=80.0, average_price=100.0)
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_PROTECTION
    assert ExitReasonCode.RECOVERY_EMERGING.value in candidate.supporting_metrics["reason_codes"]


def test_falling_trend_without_confirmed_breakdown_never_forces_full_exit():
    candidate = FixedTrendEvaluator(ExitTrend.FALLING).evaluate(make_input(cmp=107.0))

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_PROTECTION
    assert candidate.is_selectable is False
    assert (
        candidate.supporting_metrics["decision_trace"]["primary_rule"]
        == "FALLING_TREND_NO_CONFIRMED_BREAKDOWN"
    )


def test_falling_trend_without_profit_reviews_position():
    candidate = FixedTrendEvaluator(ExitTrend.FALLING).evaluate(make_input(cmp=97.0))

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.urgency == ExitUrgency.MEDIUM
    assert ExitReasonCode.FALLING_TREND.value in candidate.supporting_metrics["reason_codes"]


def test_profit_with_weakening_uptrend_uses_protection_or_partial():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND).evaluate(make_input(cmp=110.0))

    assert candidate.exit_action in {ExitAction.HOLD_AND_PROTECT, ExitAction.PARTIAL}
    assert candidate.exit_strategy in {ExitStrategy.PROFIT_PROTECTION, ExitStrategy.PROFIT_BOOKING}
    assert ExitReasonCode.PROFIT_AT_RISK.value in candidate.supporting_metrics["reason_codes"]


def test_profit_with_sideways_trend_books_half_position():
    candidate = FixedTrendEvaluator(ExitTrend.SIDEWAYS).evaluate(make_input(cmp=110.0))

    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.exit_strategy == ExitStrategy.PROFIT_BOOKING
    assert candidate.suggested_sell_quantity == 50
    assert candidate.is_selectable is True


def test_profit_strong_trend_over_allocation_books_partial():
    candidate = FixedTrendEvaluator(ExitTrend.STRONG).evaluate(
        make_input(cmp=110.0, allocation=8_000.0)
    )

    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.exit_strategy == ExitStrategy.PROFIT_PROTECTION
    assert ExitReasonCode.OVER_ALLOCATED.value in candidate.supporting_metrics["reason_codes"]
    assert candidate.suggested_sell_quantity == 25


def test_profit_strong_trend_light_allocation_holds_with_protection():
    candidate = FixedTrendEvaluator(ExitTrend.STRONG).evaluate(
        make_input(cmp=110.0, allocation=100_000.0)
    )

    assert candidate.exit_action == ExitAction.HOLD_AND_PROTECT
    assert candidate.exit_strategy == ExitStrategy.PROFIT_PROTECTION
    assert candidate.suggested_sell_quantity == 0
    assert candidate.is_selectable is False
    assert ExitReasonCode.HOLD_AND_PROTECT.value in candidate.supporting_metrics["reason_codes"]


def test_profit_strong_trend_near_resistance_books_partial():
    candidate = FixedTrendEvaluator(ExitTrend.STRONG, metrics={"resistance": 111.5}).evaluate(
        make_input(cmp=110.0)
    )

    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.exit_strategy == ExitStrategy.PROFIT_PROTECTION
    assert (
        ExitReasonCode.PARTIAL_PROFIT_BOOKING.value in candidate.supporting_metrics["reason_codes"]
    )


def test_profit_strong_trend_with_room_holds_and_protects():
    candidate = FixedTrendEvaluator(ExitTrend.STRONG).evaluate(make_input(cmp=110.0))

    assert candidate.exit_action == ExitAction.HOLD_AND_PROTECT
    assert candidate.exit_strategy == ExitStrategy.PROFIT_PROTECTION
    assert ExitReasonCode.STRONG_TREND.value in candidate.supporting_metrics["reason_codes"]


def test_da_recovery_near_cost_releases_capital_partially():
    last_buy = date.today() - timedelta(days=30)
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(
            cmp=99.0,
            average_price=100.0,
            allocation=None,
            trade_history_reliable=True,
            da_participation=True,
            da_buy_count=2,
            da_last_buy_date=last_buy,
        )
    )

    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_RECOVERY
    assert candidate.suggested_sell_quantity == 50
    assert candidate.is_selectable is True
    assert ExitReasonCode.DA_RECOVERY_ELIGIBLE.value in candidate.supporting_metrics["reason_codes"]


def test_da_cooling_period_holds_with_protection():
    last_buy = date.today() - timedelta(days=1)
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(
            cmp=99.0,
            average_price=100.0,
            da_participation=True,
            da_buy_count=2,
            da_last_buy_date=last_buy,
        )
    )

    assert candidate.exit_action == ExitAction.HOLD_AND_PROTECT
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_RECOVERY
    assert ExitReasonCode.DA_COOLING_PERIOD.value in candidate.supporting_metrics["reason_codes"]


def test_da_history_unavailable_requires_review():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(
            cmp=99.0,
            average_price=100.0,
            trade_history_reliable=False,
            da_participation=None,
        )
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_RECOVERY
    assert (
        ExitReasonCode.DA_HISTORY_UNAVAILABLE.value in candidate.supporting_metrics["reason_codes"]
    )


def test_holding_age_review_for_sideways_position():
    candidate = FixedTrendEvaluator(ExitTrend.SIDEWAYS).evaluate(
        make_input(cmp=103.0, holding_age_days=30)
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_EFFICIENCY
    assert ExitReasonCode.HOLDING_AGE_REVIEW.value in candidate.supporting_metrics["reason_codes"]


def test_holding_age_increases_urgency():
    young = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(cmp=110.0, holding_age_days=5)
    )
    older = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(cmp=110.0, holding_age_days=20)
    )

    assert young.urgency == ExitUrgency.MEDIUM
    assert older.urgency == ExitUrgency.HIGH


def test_over_allocated_without_profit_requires_review():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(cmp=103.0, allocation=7_000.0)
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_EFFICIENCY
    assert ExitReasonCode.OVER_ALLOCATED.value in candidate.supporting_metrics["reason_codes"]


def test_strong_trend_without_profit_holds_and_protects():
    candidate = FixedTrendEvaluator(ExitTrend.STRONG).evaluate(make_input(cmp=103.0))

    assert candidate.exit_action == ExitAction.HOLD_AND_PROTECT
    assert candidate.exit_strategy == ExitStrategy.PROFIT_PROTECTION
    assert candidate.is_selectable is False


def test_no_action_when_no_rule_matches():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(make_input(cmp=103.0))

    assert candidate.exit_action == ExitAction.NO_ACTION
    assert candidate.urgency == ExitUrgency.LOW
    assert candidate.is_selectable is False
    assert candidate.suggested_sell_quantity == 0


def test_cmp_unavailable_forces_review():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(
        make_input(cmp=None, cmp_fresh=False)
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_PROTECTION
    assert candidate.is_selectable is False
    assert ExitReasonCode.CMP_UNAVAILABLE.value in candidate.supporting_metrics["reason_codes"]


def test_unavailable_sell_order_state_prevents_selectable_exit():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND).evaluate(
        make_input(
            cmp=95.0,
            thesis_break_price=100.0,
            sell_order_state_reliable=False,
        )
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.is_selectable is False
    assert candidate.suggested_sell_quantity == 0
    assert (
        ExitReasonCode.SELL_ORDER_STATE_UNAVAILABLE.value
        in candidate.supporting_metrics["reason_codes"]
    )


def test_existing_sell_reservation_blocks_full_exit():
    candidate = FixedTrendEvaluator(ExitTrend.WEAKENING_UPTREND).evaluate(
        make_input(cmp=95.0, thesis_break_price=100.0, reserved_sell_quantity=100)
    )

    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.is_selectable is False
    assert candidate.suggested_sell_quantity == 0
    assert (
        ExitReasonCode.EXISTING_SELL_ORDER_RESERVED.value
        in candidate.supporting_metrics["reason_codes"]
    )


def test_partial_quantity_is_capped_by_available_quantity():
    candidate = FixedTrendEvaluator(ExitTrend.SIDEWAYS).evaluate(
        make_input(cmp=110.0, reserved_sell_quantity=80)
    )

    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.suggested_sell_quantity == 20
    assert candidate.is_selectable is True


def test_trigger_is_atr_based_and_clamped():
    evaluator = FixedTrendEvaluator(ExitTrend.WEAKENING, metrics={"atr": 1.0})
    normal = evaluator.evaluate(make_input(cmp=100.0))
    assert normal.suggested_trigger == 98.5
    assert normal.trigger_gap_pct == 1.5

    evaluator = FixedTrendEvaluator(ExitTrend.WEAKENING, metrics={"atr": 10.0})
    clamped = evaluator.evaluate(make_input(cmp=100.0))
    assert clamped.suggested_trigger == 94.0
    assert clamped.trigger_gap_pct == 6.0


def test_trigger_rounds_to_tick_size():
    evaluator = FixedTrendEvaluator(ExitTrend.WEAKENING, metrics={"atr": 1.1})
    candidate = evaluator.evaluate(make_input(cmp=100.0, tick_size=0.1))

    assert candidate.suggested_trigger == 98.3
    assert candidate.trigger_gap_pct == 1.7


def test_candidate_id_is_stable_and_scoped():
    evaluator = FixedTrendEvaluator(ExitTrend.WEAKENING)
    first = evaluator.evaluate(make_input())
    second = evaluator.evaluate(make_input())
    other_symbol = evaluator.evaluate(make_input(symbol="TCS"))
    other_connection = evaluator.evaluate(make_input(broker_connection_id=99))

    assert first.candidate_id == second.candidate_id
    assert first.candidate_id != other_symbol.candidate_id
    assert first.candidate_id != other_connection.candidate_id


@pytest.mark.parametrize("trading_type", [ExitTradingType.LONG, ExitTradingType.DAY])
def test_engine_rejects_non_swing_types(trading_type):
    with pytest.raises(UnsupportedTradingTypeError):
        FixedTrendEvaluator(ExitTrend.WEAKENING).evaluate(make_input(trading_type=trading_type))
