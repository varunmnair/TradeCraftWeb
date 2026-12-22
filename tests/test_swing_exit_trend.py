"""Trend classification tests for the independent Swing Exit engine."""

from __future__ import annotations

from datetime import date, timedelta

from core.exit_candidates import ExitTrend
from core.services.swing_exit_evaluation import SwingExitEvaluationService


def _candles(closes: list[float]) -> list[dict]:
    start = date(2025, 1, 1)
    return [
        {
            "trade_date": start + timedelta(days=index),
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 100_000,
        }
        for index, close in enumerate(closes)
    ]


def test_trend_strong_uptrend():
    closes = [100 + index * 0.8 for index in range(60)]
    result = SwingExitEvaluationService().classify_trend(_candles(closes))
    assert result.trend == ExitTrend.STRONG
    assert result.metrics["ema_fast"] > result.metrics["ema_slow"]
    assert result.metrics["ema_fast_slope_pct"] > 0


def test_trend_falling_downtrend():
    closes = [150 - index * 0.8 for index in range(60)]
    result = SwingExitEvaluationService().classify_trend(_candles(closes))
    assert result.trend == ExitTrend.FALLING
    assert result.metrics["ema_fast"] < result.metrics["ema_slow"]
    assert result.metrics["ema_fast_slope_pct"] < 0


def test_trend_sideways_flat_range():
    closes = [100 + (0.4 if index % 2 else -0.4) for index in range(60)]
    result = SwingExitEvaluationService().classify_trend(_candles(closes))
    assert result.trend == ExitTrend.SIDEWAYS
    assert abs(result.metrics["price_distance_from_ema_fast_pct"]) < 2


def test_trend_mixed_structure_is_explicit():
    closes = [100 + index * 0.7 for index in range(45)]
    closes += [closes[-1] - step * 0.8 for step in range(1, 16)]
    result = SwingExitEvaluationService().classify_trend(_candles(closes))
    assert result.trend == ExitTrend.MIXED
    assert result.metrics["classification_reason"] == "mixed_market_structure"


def test_trend_unknown_with_insufficient_candles():
    result = SwingExitEvaluationService().classify_trend(_candles([100] * 20))
    assert result.trend == ExitTrend.UNKNOWN
    assert result.metrics["classification_reason"] == "insufficient_ohlcv"


def test_trend_unknown_with_invalid_close_values():
    candles = _candles([100] * 60)
    for candle in candles:
        candle["close"] = None
    result = SwingExitEvaluationService().classify_trend(candles)
    assert result.trend == ExitTrend.UNKNOWN
