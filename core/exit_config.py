"""Typed configuration for the Swing Exit Evaluation engine.

Trading rules deliberately live here rather than in ``UiPageConfiguration``.
Every value can be overridden with an ``EXIT_`` environment variable.  The
defaults are conservative and documented in the Phase 1 implementation report.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, fields


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_str(name: str, default: str) -> str:
    return os.getenv(name, default)


@dataclass
class ExitConfig:
    # Profit review / booking
    profit_review_pct: float = 5.0
    partial_profit_booking_pct: float = 50.0

    # Allocation utilization
    full_allocation_tolerance_pct: float = 10.0
    light_allocation_max_pct: float = 50.0

    # Holding age
    holding_review_interval_days: int = 15

    # DA capital recovery
    da_recovery_tolerance_pct: float = 1.0
    da_capital_release_pct: float = 50.0
    da_cooling_period_days: int = 5

    # Protective trigger
    trigger_gap_method: str = "ATR"
    atr_multiplier: float = 1.5
    minimum_trigger_gap_pct: float = 1.0
    maximum_trigger_gap_pct: float = 6.0
    tick_size: float | None = None

    # SELL GTT revisions (Phase 4)
    minimum_trigger_improvement_pct: float = 1.0
    minimum_revision_interval_days: int = 1
    revision_max_ohlcv_age_days: int = 10

    # Trend classification
    ema_fast_period: int = 20
    ema_slow_period: int = 50
    atr_period: int = 14
    trend_slope_lookback: int = 5
    trend_slope_threshold_pct: float = 0.30
    sideways_slope_threshold_pct: float = 0.15
    sideways_range_max_pct: float = 8.0
    sideways_price_distance_pct: float = 2.0

    # Capital protection
    deep_loss_review_pct: float = 15.0
    structural_loss_pct: float = 5.0
    support_lookback_days: int = 20
    support_breakdown_tolerance_pct: float = 1.0

    # Data / market data
    candles_lookback_days: int = 200
    minimum_upside_pct: float = 2.0

    # Refinement feature flags (default on; keep baseline path available)
    refined_trend_enabled: bool = True
    refined_capital_protection_enabled: bool = True
    refined_hold_protect_enabled: bool = True
    structure_aware_trigger_enabled: bool = True

    # Support breakdown confirmation
    support_confirmation_method: str = "TWO_CLOSES"  # TWO_CLOSES | ATR_BUFFER
    support_confirmation_closes: int = 2
    support_break_atr_threshold: float = 0.5
    structure_buffer_atr: float = 0.25

    # Partial exit fractions (strategy-specific)
    partial_profit_protection_fraction: float = 0.25
    partial_profit_booking_fraction: float = 0.50

    # Recovery confirmation / trigger behavior
    recovery_confirmation_enabled: bool = True

    def __post_init__(self) -> None:
        """Validate ranges; invalid strategy configuration fails fast."""
        for name in (
            "profit_review_pct",
            "partial_profit_booking_pct",
            "full_allocation_tolerance_pct",
            "light_allocation_max_pct",
            "da_recovery_tolerance_pct",
            "da_capital_release_pct",
            "minimum_trigger_gap_pct",
            "maximum_trigger_gap_pct",
            "trend_slope_threshold_pct",
            "sideways_slope_threshold_pct",
            "sideways_range_max_pct",
            "sideways_price_distance_pct",
            "support_breakdown_tolerance_pct",
            "support_break_atr_threshold",
            "structure_buffer_atr",
            "partial_profit_protection_fraction",
            "partial_profit_booking_fraction",
        ):
            value = getattr(self, name)
            if value < 0:
                raise ValueError(f"EXIT_{name.upper()} must be non-negative")
        if self.maximum_trigger_gap_pct < self.minimum_trigger_gap_pct:
            raise ValueError("EXIT_MAXIMUM_TRIGGER_GAP_PCT must be >= EXIT_MINIMUM_TRIGGER_GAP_PCT")
        if self.partial_profit_protection_fraction > 1 or self.partial_profit_booking_fraction > 1:
            raise ValueError("Partial-exit fractions must be between 0 and 1")
        if self.support_confirmation_method not in {"TWO_CLOSES", "ATR_BUFFER"}:
            raise ValueError("EXIT_SUPPORT_CONFIRMATION_METHOD must be TWO_CLOSES or ATR_BUFFER")
        for name in (
            "holding_review_interval_days",
            "da_cooling_period_days",
            "ema_fast_period",
            "ema_slow_period",
            "atr_period",
            "trend_slope_lookback",
            "support_lookback_days",
            "candles_lookback_days",
            "support_confirmation_closes",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"EXIT_{name.upper()} must be positive")

    @classmethod
    def from_env(cls) -> "ExitConfig":
        values: dict[str, object] = {}
        for item in fields(cls):
            name = item.name
            default = item.default
            env_name = f"EXIT_{name.upper()}"
            if name == "tick_size":
                raw = os.getenv(env_name)
                values[name] = float(raw) if raw not in (None, "") else None
            elif isinstance(default, bool):
                values[name] = os.getenv(env_name, str(default)).lower() in {
                    "1",
                    "true",
                    "yes",
                    "on",
                }
            elif isinstance(default, int):
                values[name] = _env_int(env_name, default)
            elif isinstance(default, float):
                values[name] = _env_float(env_name, default)
            else:
                values[name] = _env_str(env_name, str(default))
        return cls(**values)  # type: ignore[arg-type]


_config: ExitConfig | None = None


def get_exit_config() -> ExitConfig:
    global _config
    if _config is None:
        _config = ExitConfig.from_env()
    return _config
