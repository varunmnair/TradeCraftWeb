"""Independent Swing Exit Evaluation engine.

The engine evaluates one holding at a time and returns exactly one primary exit
recommendation.  It does not place, modify, or cancel broker orders.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pandas as pd

from core.exit_candidates import (
    REASON_MESSAGES,
    ExitAction,
    ExitCandidate,
    ExitDataQuality,
    ExitReasonCode,
    ExitStrategy,
    ExitTradingType,
    ExitTrend,
    ExitUrgency,
)
from core.exit_config import ExitConfig, get_exit_config


class UnsupportedTradingTypeError(ValueError):
    """Raised when the swing engine is asked to evaluate LONG or DAY."""


@dataclass
class ExitEvaluationInput:
    symbol: str
    exchange: str
    broker_connection_id: int | None
    trading_type: ExitTradingType
    quantity: int
    average_price: float
    cmp: float | None
    candles: list[dict[str, Any]] = field(default_factory=list)
    holding_age_days: int | None = None
    holding_age_reliable: bool = True
    holding_age_reason: str | None = None
    allocation: float | None = None
    thesis_break_price: float | None = None
    hard_risk_limit_price: float | None = None
    sellable_quantity: int | None = None
    sellable_quantity_reliable: bool = True
    reserved_sell_quantity: int = 0
    sell_order_state_reliable: bool = True
    existing_sell_trigger: float | None = None
    tick_size: float | None = None
    trade_history_reliable: bool = False
    da_participation: bool | None = None
    da_buy_count: int = 0
    da_sell_count: int = 0
    da_last_buy_date: date | None = None
    da_last_sell_date: date | None = None
    holdings_fresh: bool = True
    cmp_fresh: bool = True
    evaluated_at: datetime | None = None


@dataclass
class TrendClassification:
    trend: ExitTrend
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class TriggerCalculation:
    trigger: float | None
    gap_pct: float | None
    details: dict[str, Any] = field(default_factory=dict)


class SwingExitEvaluationService:
    """Deterministic, explainable exit evaluation for one SWING holding."""

    def __init__(self, config: ExitConfig | None = None):
        self.config = config or get_exit_config()

    def evaluate(self, item: ExitEvaluationInput) -> ExitCandidate:
        if item.trading_type != ExitTradingType.SWING:
            raise UnsupportedTradingTypeError(
                f"{item.trading_type.value} exit evaluation is not implemented"
            )

        evaluated_at = item.evaluated_at or datetime.now(timezone.utc)
        evaluated_at_text = evaluated_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        evaluated_date = evaluated_at.date()
        cfg = self.config

        cmp = _to_float(item.cmp)
        average_price = _to_float(item.average_price) or 0.0
        quantity = max(int(item.quantity or 0), 0)
        cost_basis = quantity * average_price

        profit_pct = None
        if cmp is not None and average_price > 0:
            profit_pct = round((cmp - average_price) / average_price * 100, 2)

        allocation = _to_float(item.allocation)
        allocation_utilization = None
        if allocation is not None and allocation > 0:
            allocation_utilization = round(cost_basis / allocation * 100, 2)
        allocation_band = self._allocation_band(allocation_utilization)

        trend_result = self.classify_trend(item.candles)
        trend = trend_result.trend
        trend_metrics = trend_result.metrics

        sellable = item.sellable_quantity
        sellable_verified = bool(
            item.sellable_quantity_reliable and sellable is not None and int(sellable) > 0
        )
        sellable_quantity = max(int(sellable), 0) if sellable is not None else None
        order_state_verified = bool(
            item.sell_order_state_reliable and item.reserved_sell_quantity is not None
        )
        reserved_quantity = max(int(item.reserved_sell_quantity or 0), 0)
        available_quantity = None
        if sellable_quantity is not None and order_state_verified:
            available_quantity = max(sellable_quantity - reserved_quantity, 0)

        support = _to_float(trend_metrics.get("support"))
        atr = _to_float(trend_metrics.get("atr"))
        support_confirmation = self._support_break_confirmation(
            item.candles, cmp=cmp, support=support, atr=atr
        )
        trigger = self.calculate_trigger(
            cmp=cmp,
            atr=atr,
            support=support,
            trend=trend,
            tick_size=_to_float(item.tick_size) or cfg.tick_size,
            existing_sell_trigger=_to_float(item.existing_sell_trigger),
            hard_risk_limit_price=_to_float(item.hard_risk_limit_price),
        )

        age = item.holding_age_days
        age_reliable = bool(item.holding_age_reliable and age is not None)
        age_review = bool(
            age_reliable
            and cfg.holding_review_interval_days > 0
            and int(age) >= cfg.holding_review_interval_days
        )

        thesis_break = bool(
            item.thesis_break_price is not None
            and cmp is not None
            and cmp <= float(item.thesis_break_price)
        )
        hard_risk_limit = _to_float(item.hard_risk_limit_price)
        hard_risk_breached = bool(
            hard_risk_limit is not None and cmp is not None and cmp <= hard_risk_limit
        )
        support_breakdown_confirmed = bool(support_confirmation.get("confirmed"))
        support_breakdown_unconfirmed = bool(
            cmp is not None
            and support is not None
            and support > 0
            and cmp < support * (1 - cfg.support_breakdown_tolerance_pct / 100.0)
            and not support_breakdown_confirmed
        )

        falling = trend == ExitTrend.FALLING
        weakening = trend in {ExitTrend.WEAKENING_UPTREND, ExitTrend.WEAKENING}
        sideways = trend == ExitTrend.SIDEWAYS
        strong = trend == ExitTrend.STRONG
        potential_recovery = trend == ExitTrend.POTENTIAL_RECOVERY
        mixed = trend == ExitTrend.MIXED
        unknown_trend = trend == ExitTrend.UNKNOWN

        profit_reached = bool(profit_pct is not None and profit_pct >= cfg.profit_review_pct)
        deep_loss = bool(profit_pct is not None and profit_pct <= -cfg.deep_loss_review_pct)
        structural_loss = bool(profit_pct is not None and profit_pct <= -cfg.structural_loss_pct)
        over_allocated = allocation_band == "OVER_ALLOCATED"
        fully_allocated = allocation_band == "FULL"
        light_allocation = allocation_band == "LIGHT"
        near_resistance = self._near_resistance(cmp, _to_float(trend_metrics.get("resistance")))
        recovery_confirmed = bool(trend_metrics.get("recovery_confirmed"))

        da = self._da_metrics(
            item=item,
            trend=trend,
            cmp=cmp,
            average_price=average_price,
            evaluated_date=evaluated_date,
        )

        data_quality, data_quality_details = self._data_quality(
            item=item,
            cmp=cmp,
            trend=trend,
            sellable_verified=sellable_verified,
            order_state_verified=order_state_verified,
        )
        data_quality_details["support_breakdown"] = support_confirmation
        data_quality_details["hard_risk_limit_configured"] = hard_risk_limit is not None
        data_quality_details["thesis_break_configured"] = item.thesis_break_price is not None

        can_execute = self._can_execute(
            action_allowed=True,
            cmp=cmp,
            sellable_verified=sellable_verified,
            order_state_verified=order_state_verified,
            available_quantity=available_quantity,
            data_quality=data_quality,
        )

        primary = self._select_primary(
            cmp=cmp,
            trend=trend,
            profit_pct=profit_pct,
            profit_reached=profit_reached,
            deep_loss=deep_loss,
            structural_loss=structural_loss,
            falling=falling,
            weakening=weakening,
            sideways=sideways,
            strong=strong,
            potential_recovery=potential_recovery,
            mixed=mixed,
            unknown_trend=unknown_trend,
            thesis_break=thesis_break,
            hard_risk_breached=hard_risk_breached,
            support_breakdown_confirmed=support_breakdown_confirmed,
            support_breakdown_unconfirmed=support_breakdown_unconfirmed,
            over_allocated=over_allocated,
            light_allocation=light_allocation,
            age=age if age_reliable else None,
            age_review=age_review,
            near_resistance=near_resistance,
            recovery_confirmed=recovery_confirmed,
            da=da,
            can_execute=can_execute,
        )
        action, strategy, base_urgency, primary_code, primary_rule, suppressed = primary

        suggested_quantity = 0
        if action in {ExitAction.FULL, ExitAction.PARTIAL} and can_execute:
            suggested_quantity = self._suggested_quantity(
                action=action,
                strategy=strategy,
                sellable_quantity=sellable_quantity or 0,
                available_quantity=available_quantity or 0,
                cost_basis=cost_basis,
                cmp=cmp,
            )

        is_selectable = bool(
            action in {ExitAction.FULL, ExitAction.PARTIAL}
            and can_execute
            and suggested_quantity > 0
        )

        urgency = self._resolve_urgency(
            base=base_urgency,
            age=age if age_reliable else None,
            allocation_band=allocation_band,
            action=action,
        )

        reason_codes: list[ExitReasonCode] = []
        self._append_reason(reason_codes, primary_code)
        if thesis_break:
            self._append_reason(reason_codes, ExitReasonCode.THESIS_BREAK)
            self._append_reason(reason_codes, ExitReasonCode.THESIS_INVALIDATED)
        if hard_risk_breached:
            self._append_reason(reason_codes, ExitReasonCode.HARD_RISK_LIMIT_BREACHED)
        if support_breakdown_confirmed:
            self._append_reason(reason_codes, ExitReasonCode.SUPPORT_BREAK_CONFIRMED)
            self._append_reason(reason_codes, ExitReasonCode.SUPPORT_BREAKDOWN)
        if support_breakdown_unconfirmed:
            self._append_reason(reason_codes, ExitReasonCode.SUPPORT_BREAK_UNCONFIRMED)

        secondary_checks = [
            (ExitReasonCode.FALLING_TREND, falling),
            (ExitReasonCode.WEAKENING_TREND, weakening or (sideways and structural_loss)),
            (ExitReasonCode.DEEP_UNREALIZED_LOSS, deep_loss),
            (ExitReasonCode.PROFIT_REVIEW_REACHED, profit_reached),
            (ExitReasonCode.PROFIT_AT_RISK, profit_reached and (weakening or falling or mixed)),
            (ExitReasonCode.STRONG_TREND, strong),
            (ExitReasonCode.OVER_ALLOCATED, over_allocated),
            (ExitReasonCode.FULLY_ALLOCATED, fully_allocated),
            (ExitReasonCode.LIGHT_ALLOCATION, light_allocation),
            (ExitReasonCode.HOLDING_AGE_REVIEW, age_review),
            (ExitReasonCode.DA_RECOVERY_ELIGIBLE, da["eligible"]),
            (ExitReasonCode.DA_COOLING_PERIOD, da["cooling_active"]),
            (ExitReasonCode.DA_HISTORY_UNAVAILABLE, da["history_unavailable"]),
            (ExitReasonCode.HOLDING_AGE_UNAVAILABLE, age is not None and not age_reliable),
            (ExitReasonCode.ALLOCATION_UNAVAILABLE, allocation_utilization is None),
            (ExitReasonCode.INSUFFICIENT_OHLCV, unknown_trend),
            (ExitReasonCode.CMP_UNAVAILABLE, cmp is None),
            (ExitReasonCode.SELLABLE_QUANTITY_UNVERIFIED, not sellable_verified),
            (ExitReasonCode.SELL_ORDER_STATE_UNAVAILABLE, not order_state_verified),
            (ExitReasonCode.EXISTING_SELL_ORDER_RESERVED, reserved_quantity > 0),
            (ExitReasonCode.RECOVERY_EMERGING, potential_recovery),
            (ExitReasonCode.RECOVERY_CONFIRMED, recovery_confirmed),
            (
                ExitReasonCode.NO_UPWARD_REVISION,
                trigger.details.get("revision_code") == "NO_UPWARD_REVISION",
            ),
        ]
        for code, active in secondary_checks:
            if active:
                self._append_reason(reason_codes, code)

        # Contextual explanation for the refined falling-trend rule.
        if (
            primary_rule == "FALLING_TREND_NO_CONFIRMED_BREAKDOWN"
            and ExitReasonCode.SUPPORT_BREAK_UNCONFIRMED.value
            not in [c.value for c in reason_codes]
        ):
            # No extra code needed; message comes from primary reasons + details.
            pass

        if action in {ExitAction.FULL, ExitAction.PARTIAL} and not is_selectable:
            if (
                suggested_quantity <= 0
                and sellable_verified
                and order_state_verified
                and available_quantity == 0
            ):
                self._append_reason(reason_codes, ExitReasonCode.EXISTING_SELL_ORDER_RESERVED)

        reasons = [REASON_MESSAGES[code] for code in reason_codes]
        if primary_rule == "FALLING_TREND_NO_CONFIRMED_BREAKDOWN":
            reasons.insert(
                0,
                "Falling trend detected, but support breakdown is not confirmed. Manual capital-protection review recommended.",
            )
            # Deduplicate while preserving order.
            seen: set[str] = set()
            reasons = [r for r in reasons if not (r in seen or seen.add(r))]

        if (
            action in {ExitAction.FULL, ExitAction.PARTIAL}
            and not is_selectable
            and suggested_quantity <= 0
            and sellable_verified
            and order_state_verified
            and available_quantity == 0
        ):
            msg = "All confirmed sellable quantity is already reserved by existing SELL orders."
            if msg not in reasons:
                reasons.append(msg)

        estimated_proceeds = 0.0
        if is_selectable and cmp is not None:
            estimated_proceeds = round(suggested_quantity * cmp, 2)

        rule_priority_map = {
            "THESIS_INVALIDATED": 1,
            "HARD_RISK_LIMIT_BREACHED": 1,
            "SUPPORT_BREAK_CONFIRMED": 2,
            "DEEP_LOSS_CONTINUING_DETERIORATION": 3,
            "FALLING_TREND_NO_CONFIRMED_BREAKDOWN": 4,
            "POTENTIAL_RECOVERY_REVIEW": 5,
        }
        data_quality_limitations = []
        if not data_quality_details["cmp_fresh"]:
            data_quality_limitations.append("CMP stale or unavailable")
        if not data_quality_details["ohlcv_available"]:
            data_quality_limitations.append("OHLCV insufficient")
        if not data_quality_details["trade_history_reliable"]:
            data_quality_limitations.append("Trade history unreliable")
        if data_quality_details["sellable_quantity_confidence"] != "HIGH":
            data_quality_limitations.append("Sellable quantity unverified")
        if data_quality_details["existing_sell_order_state"] != "COMPLETE":
            data_quality_limitations.append("SELL order state unverified")

        decision_trace = {
            "primary_rule": primary_rule,
            "rule_priority": rule_priority_map.get(primary_rule, 6),
            "primary_reason_code": primary_code.value,
            "reason_codes": [code.value for code in reason_codes],
            "selected_action": action.value,
            "selected_strategy": strategy.value,
            "selected_urgency": urgency.value,
            "input_values": {
                "cmp": round(cmp, 2) if cmp is not None else None,
                "profit_pct": profit_pct,
                "trend": trend.value,
                "holding_age_days": age if age_reliable else None,
                "allocation_band": allocation_band,
            },
            "support_breakdown_confirmed": support_breakdown_confirmed,
            "support_breakdown_unconfirmed": support_breakdown_unconfirmed,
            "hard_risk_breached": hard_risk_breached,
            "thesis_break": thesis_break,
            "recovery_confirmed": recovery_confirmed,
            "suppressed_lower_priority_rules": suppressed,
            "data_quality_limitations": data_quality_limitations,
            "suggested_quantity": suggested_quantity,
            "trigger_method": trigger.details.get("method"),
            "execution_eligible": is_selectable,
        }

        supporting_metrics = {
            "quantity": quantity,
            "average_price": round(average_price, 2),
            "holding_cost_basis": round(cost_basis, 2),
            "allocation": round(allocation, 2) if allocation is not None else None,
            "allocation_band": allocation_band,
            "sellable_quantity": sellable_quantity,
            "sellable_quantity_verified": sellable_verified,
            "reserved_sell_quantity": reserved_quantity,
            "available_sell_quantity": available_quantity,
            "existing_sell_trigger": (
                round(_to_float(item.existing_sell_trigger), 2)
                if _to_float(item.existing_sell_trigger) is not None
                else None
            ),
            "broker_protection": {
                "verified": order_state_verified,
                "status": "VERIFIED" if order_state_verified else "UNVERIFIED",
                "protected_quantity": reserved_quantity if order_state_verified else None,
                "unprotected_quantity": (
                    max(sellable_quantity - reserved_quantity, 0)
                    if order_state_verified and sellable_quantity is not None
                    else None
                ),
            },
            "holding_age_reliable": age_reliable,
            "holding_age_reason": item.holding_age_reason,
            "age_review_intervals": (
                int(age) // self.config.holding_review_interval_days
                if age_reliable and self.config.holding_review_interval_days > 0
                else 0
            ),
            "trend_metrics": trend_metrics,
            "trigger_calculation": trigger.details,
            "da": da,
            "data_quality_details": data_quality_details,
            "reason_codes": [code.value for code in reason_codes],
            "decision_trace": decision_trace,
            "candles_available": len(item.candles or []),
        }

        candidate_id = self._candidate_id(
            broker_connection_id=item.broker_connection_id,
            exchange=item.exchange,
            symbol=item.symbol,
            trading_type=item.trading_type,
        )

        return ExitCandidate(
            candidate_id=candidate_id,
            symbol=item.symbol,
            exchange=item.exchange or None,
            broker_connection_id=item.broker_connection_id,
            trading_type=item.trading_type,
            profit_pct=profit_pct,
            holding_age_days=int(age) if age_reliable else None,
            allocation_utilization_pct=allocation_utilization,
            trend=trend,
            exit_strategy=strategy,
            exit_action=action,
            urgency=urgency,
            suggested_sell_quantity=suggested_quantity,
            cmp=round(cmp, 2) if cmp is not None else None,
            suggested_trigger=trigger.trigger,
            trigger_gap_pct=trigger.gap_pct,
            estimated_proceeds=estimated_proceeds,
            is_selectable=is_selectable,
            reasons=reasons,
            supporting_metrics=supporting_metrics,
            data_quality=data_quality,
            evaluated_at=evaluated_at_text,
            trigger_method=str(trigger.details.get("method") or "NONE"),
            trigger_reason=str(trigger.details.get("trigger_reason") or ""),
            trigger_warnings=list(trigger.details.get("warnings") or []),
            decision_trace=decision_trace,
        )

    def evaluate_all(self, items: list[ExitEvaluationInput]) -> list[ExitCandidate]:
        return [self.evaluate(item) for item in items]

    # ------------------------------------------------------------------
    # Trend classification
    # ------------------------------------------------------------------
    def classify_trend(self, candles: list[dict[str, Any]]) -> TrendClassification:
        cfg = self.config
        required = max(cfg.ema_slow_period, cfg.atr_period + 1, cfg.trend_slope_lookback + 1)
        base_metrics: dict[str, Any] = {
            "candles_available": len(candles or []),
            "required_candles": required,
            "classification_reason": "insufficient_ohlcv",
        }
        if not candles or len(candles) < required:
            return TrendClassification(ExitTrend.UNKNOWN, base_metrics)

        df = pd.DataFrame(candles)
        if "close" not in df.columns:
            return TrendClassification(ExitTrend.UNKNOWN, base_metrics)
        df = df.copy()
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        if "high" in df.columns:
            df["high"] = pd.to_numeric(df["high"], errors="coerce")
        if "low" in df.columns:
            df["low"] = pd.to_numeric(df["low"], errors="coerce")
        if "volume" in df.columns:
            df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
        df = df[df["close"].notna() & (df["close"] > 0)]
        if len(df) < required:
            base_metrics["candles_available"] = len(df)
            return TrendClassification(ExitTrend.UNKNOWN, base_metrics)

        close = df["close"]
        current_close = float(close.iloc[-1])
        ema_fast_series = close.ewm(span=cfg.ema_fast_period, adjust=False).mean()
        ema_slow_series = close.ewm(span=cfg.ema_slow_period, adjust=False).mean()
        ema_fast = float(ema_fast_series.iloc[-1])
        ema_slow = float(ema_slow_series.iloc[-1])
        lookback = cfg.trend_slope_lookback
        fast_reference = float(ema_fast_series.iloc[-1 - lookback])
        slow_reference = float(ema_slow_series.iloc[-1 - lookback])
        ema_fast_slope = (
            ((ema_fast - fast_reference) / fast_reference * 100) if fast_reference else 0.0
        )
        ema_slow_slope = (
            ((ema_slow - slow_reference) / slow_reference * 100) if slow_reference else 0.0
        )
        prev_ema_fast_slope = self._slope_pct(ema_fast_series, lookback, offset=1)

        highs = df["high"] if "high" in df.columns else None
        lows = df["low"] if "low" in df.columns else None
        volumes = df["volume"] if "volume" in df.columns else None
        atr = self._atr(df)
        lookback_days = max(cfg.support_lookback_days, 5)
        if highs is not None and lows is not None:
            recent_highs = highs.tail(lookback_days)
            recent_lows = lows.tail(lookback_days)
            recent_high = _safe_max(recent_highs)
            recent_low = _safe_min(recent_lows)
            prior_highs = highs.iloc[:-1].tail(lookback_days)
            prior_lows = lows.iloc[:-1].tail(lookback_days)
            support = _safe_min(prior_lows)
            resistance = _safe_max(prior_highs)
        else:
            recent_high = float(close.tail(lookback_days).max())
            recent_low = float(close.tail(lookback_days).min())
            prior = close.iloc[:-1].tail(lookback_days)
            support = _safe_min(prior)
            resistance = _safe_max(prior)

        range_pct = (
            (recent_high - recent_low) / current_close * 100
            if recent_high is not None and recent_low is not None and current_close > 0
            else None
        )
        price_distance_pct = (current_close - ema_fast) / ema_fast * 100 if ema_fast else None

        volume_ratio = None
        if volumes is not None:
            recent_volumes = volumes.tail(cfg.support_lookback_days).dropna()
            if len(recent_volumes) > 0:
                avg_volume = float(recent_volumes.mean())
                last_volume = float(recent_volumes.iloc[-1])
                if avg_volume > 0:
                    volume_ratio = round(last_volume / avg_volume, 3)

        strong_alignment = current_close > ema_fast > ema_slow
        falling_alignment = current_close < ema_fast < ema_slow
        sideways_slope = abs(ema_fast_slope) <= cfg.sideways_slope_threshold_pct
        sideways_distance = (
            price_distance_pct is not None
            and abs(price_distance_pct) <= cfg.sideways_price_distance_pct
        )
        sideways_range = range_pct is not None and range_pct <= cfg.sideways_range_max_pct

        recent_bearish = self._recent_bearish_evidence(df, ema_fast_series, ema_slow_series)
        higher_low = self._higher_low_confirmed(
            lows if lows is not None else close, lookback_days=min(lookback_days, len(df) - 1)
        )
        # Recovery confirmation: CMP > EMA50, EMA20 slope positive, higher-low confirmed.
        recovery_confirmed = bool(
            cfg.recovery_confirmation_enabled
            and current_close > ema_slow
            and ema_fast_slope > 0
            and higher_low
        )

        if not cfg.refined_trend_enabled:
            if falling_alignment and ema_fast_slope <= -cfg.trend_slope_threshold_pct:
                trend = ExitTrend.FALLING
                reason = "close_below_ema20_ema50_with_negative_slope"
            elif sideways_slope and sideways_distance and sideways_range:
                trend = ExitTrend.SIDEWAYS
                reason = "flat_ema20_with_price_near_ema20_and_narrow_range"
            elif strong_alignment and ema_fast_slope >= cfg.trend_slope_threshold_pct:
                trend = ExitTrend.STRONG
                reason = "close_above_ema20_ema50_with_positive_slope"
            else:
                trend = ExitTrend.WEAKENING
                reason = "mixed_moving_average_structure"
        else:
            trend, reason = self._classify_refined_trend(
                current_close=current_close,
                ema_fast=ema_fast,
                ema_slow=ema_slow,
                ema_fast_slope=ema_fast_slope,
                prev_ema_fast_slope=prev_ema_fast_slope,
                strong_alignment=strong_alignment,
                falling_alignment=falling_alignment,
                sideways_slope=sideways_slope,
                sideways_distance=sideways_distance,
                sideways_range=sideways_range,
                recent_bearish=recent_bearish,
                higher_low=higher_low,
            )

        metrics = {
            "candles_available": len(df),
            "required_candles": required,
            "current_close": _round_optional(current_close, 2),
            "ema_fast": _round_optional(ema_fast, 2),
            "ema_slow": _round_optional(ema_slow, 2),
            "ema_fast_slope_pct": round(ema_fast_slope, 4),
            "ema_slow_slope_pct": round(ema_slow_slope, 4),
            "previous_ema_fast_slope_pct": round(prev_ema_fast_slope, 4)
            if prev_ema_fast_slope is not None
            else None,
            "atr": _round_optional(atr, 4),
            "atr_pct": round(atr / current_close * 100, 4)
            if atr is not None and current_close > 0
            else None,
            "recent_high": _round_optional(recent_high, 2),
            "recent_low": _round_optional(recent_low, 2),
            "support": _round_optional(support, 2),
            "resistance": _round_optional(resistance, 2),
            "range_pct": round(range_pct, 4) if range_pct is not None else None,
            "price_distance_from_ema_fast_pct": round(price_distance_pct, 4)
            if price_distance_pct is not None
            else None,
            "volume_ratio": volume_ratio,
            "recent_bearish_evidence": recent_bearish,
            "higher_low_confirmed": higher_low,
            "recovery_confirmed": recovery_confirmed,
            "classification_reason": reason,
        }
        return TrendClassification(trend, metrics)

    def _classify_refined_trend(
        self,
        *,
        current_close: float,
        ema_fast: float,
        ema_slow: float,
        ema_fast_slope: float,
        prev_ema_fast_slope: float | None,
        strong_alignment: bool,
        falling_alignment: bool,
        sideways_slope: bool,
        sideways_distance: bool,
        sideways_range: bool,
        recent_bearish: bool,
        higher_low: bool,
    ) -> tuple[ExitTrend, str]:
        cfg = self.config
        slope_positive = ema_fast_slope >= cfg.trend_slope_threshold_pct
        slope_negative = ema_fast_slope <= -cfg.trend_slope_threshold_pct
        slope_improving = prev_ema_fast_slope is not None and ema_fast_slope > prev_ema_fast_slope

        if strong_alignment and slope_positive:
            return ExitTrend.STRONG, "close_above_ema20_ema50_with_positive_slope"

        # Early recovery: prior bearish evidence, reclaimed EMA20, slope improving,
        # may still be below EMA50. No hard-risk override handled by decision layer.
        if recent_bearish and current_close > ema_fast and slope_improving and not strong_alignment:
            return (
                ExitTrend.POTENTIAL_RECOVERY,
                "reclaimed_ema20_after_bearish_phase_with_improving_slope",
            )

        if falling_alignment and slope_negative:
            return ExitTrend.FALLING, "close_below_ema20_ema50_with_negative_slope"

        if sideways_slope and sideways_distance and sideways_range:
            return ExitTrend.SIDEWAYS, "flat_ema20_with_price_near_ema20_and_narrow_range"

        # Weakening uptrend: still above EMA50, bullish structure not fully broken,
        # but momentum/slope deteriorated.
        weakening_uptrend = bool(
            current_close > ema_slow
            and (
                current_close <= ema_fast
                or (prev_ema_fast_slope is not None and ema_fast_slope < prev_ema_fast_slope)
                or (0 <= ema_fast_slope < cfg.trend_slope_threshold_pct)
            )
            and not falling_alignment
        )
        if weakening_uptrend:
            return (
                ExitTrend.WEAKENING_UPTREND,
                "price_above_ema50_but_short_term_momentum_deteriorating",
            )

        # Mixed/indeterminate when data is sufficient but no clean pattern.
        return ExitTrend.MIXED, "mixed_market_structure"

    def _recent_bearish_evidence(
        self, df: pd.DataFrame, ema_fast: pd.Series, ema_slow: pd.Series
    ) -> bool:
        # Look at a recent window before the latest candle for bearish structure.
        if len(df) < 10:
            return False
        window = min(20, len(df) - 1)
        closes = df["close"].iloc[-(window + 1) : -1]
        fast = ema_fast.iloc[-(window + 1) : -1]
        slow = ema_slow.iloc[-(window + 1) : -1]
        if len(closes) < 5:
            return False
        below_fast = (closes < fast).sum()
        below_slow = (closes < slow).sum()
        down_moves = (closes.diff().dropna() < 0).sum()
        return bool(
            below_fast >= max(3, len(closes) // 2)
            or below_slow >= max(3, len(closes) // 2)
            or down_moves >= max(3, len(closes) // 2)
        )

    @staticmethod
    def _higher_low_confirmed(lows: pd.Series, *, lookback_days: int) -> bool:
        if lows is None or len(lows) < 6:
            return False
        recent = pd.to_numeric(lows, errors="coerce").dropna().tail(max(lookback_days, 6))
        if len(recent) < 6:
            return False
        # Find two local minima in order and confirm the later one is higher.
        values = (
            [float(v) for v in recent.iloc[-12:]]
            if len(recent) >= 12
            else [float(v) for v in recent]
        )
        minima: list[float] = []
        for i in range(1, len(values) - 1):
            if values[i] <= values[i - 1] and values[i] <= values[i + 1]:
                minima.append(values[i])
        if len(minima) >= 2:
            return minima[-1] > minima[-2]
        # Fallback: last trough above prior trough in split halves.
        mid = len(values) // 2
        left = min(values[:mid]) if mid > 0 else None
        right = min(values[mid:]) if mid < len(values) else None
        return bool(left is not None and right is not None and right > left)

    @staticmethod
    def _slope_pct(series: pd.Series, lookback: int, *, offset: int = 0) -> float | None:
        idx = -1 - offset
        ref_idx = idx - lookback
        if abs(ref_idx) > len(series) or abs(idx) > len(series):
            return None
        current = float(series.iloc[idx])
        ref = float(series.iloc[ref_idx])
        if ref == 0:
            return None
        return (current - ref) / ref * 100

    def _support_break_confirmation(
        self,
        candles: list[dict[str, Any]],
        *,
        cmp: float | None,
        support: float | None,
        atr: float | None,
    ) -> dict[str, Any]:
        cfg = self.config
        result: dict[str, Any] = {
            "method": cfg.support_confirmation_method,
            "confirmed": False,
            "unconfirmed_break": False,
            "support": _round_optional(support, 2),
            "atr": _round_optional(atr, 4),
            "confirmation_closes_required": cfg.support_confirmation_closes,
            "confirmation_closes_below_support": 0,
            "reason": "not_evaluated",
        }
        if cmp is None or support is None or support <= 0 or not candles:
            result["reason"] = "insufficient_data"
            return result

        df = pd.DataFrame(candles)
        if "close" not in df.columns:
            result["reason"] = "insufficient_data"
            return result
        df = df.copy()
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        if "low" in df.columns:
            df["low"] = pd.to_numeric(df["low"], errors="coerce")
        df = df[df["close"].notna() & (df["close"] > 0)]
        if len(df) < 3:
            result["reason"] = "insufficient_data"
            return result

        # Use the last completed candles for confirmation; compute reference support
        # from candles preceding the confirmation window to avoid look-ahead bias.
        confirm_n = max(int(cfg.support_confirmation_closes or 2), 1)
        method = str(cfg.support_confirmation_method or "TWO_CLOSES").upper()
        if method == "ATR_BUFFER":
            confirm_n = 1

        if len(df) <= confirm_n:
            result["reason"] = "insufficient_data"
            return result
        ref_df = df.iloc[:-confirm_n]
        eval_df = df.iloc[-confirm_n:]
        ref_support = None
        if "low" in ref_df.columns:
            ref_support = _safe_min(ref_df["low"].tail(max(cfg.support_lookback_days, 5)))
        if ref_support is None:
            ref_support = _safe_min(ref_df["close"].tail(max(cfg.support_lookback_days, 5)))
        if ref_support is None or ref_support <= 0:
            result["reason"] = "insufficient_data"
            return result

        closes = [float(v) for v in eval_df["close"].tail(confirm_n)]
        tol = ref_support * (cfg.support_breakdown_tolerance_pct / 100.0)
        below = [c < (ref_support - tol) for c in closes]
        below_count = sum(1 for b in below if b)
        result["reference_support"] = _round_optional(ref_support, 2)
        result["confirmation_closes_below_support"] = below_count
        result["evaluated_closes"] = [round(c, 2) for c in closes]

        if method == "ATR_BUFFER":
            if atr is None or atr <= 0:
                result["reason"] = "atr_unavailable"
                # Still report unconfirmed break if price is below support.
                result["unconfirmed_break"] = bool(closes and closes[-1] < (ref_support - tol))
                return result
            threshold = ref_support - (atr * float(cfg.support_break_atr_threshold))
            confirmed = bool(closes and closes[-1] < threshold)
            result["atr_break_threshold_price"] = round(threshold, 2)
            result["confirmed"] = confirmed
            result["unconfirmed_break"] = bool((not confirmed) and closes[-1] < (ref_support - tol))
            result["reason"] = "atr_buffer_confirmed" if confirmed else "atr_buffer_not_confirmed"
            return result

        # TWO_CLOSES default
        confirmed = bool(len(closes) >= confirm_n and all(below))
        result["confirmed"] = confirmed
        result["unconfirmed_break"] = bool((not confirmed) and below_count > 0)
        result["reason"] = (
            "two_closes_confirmed"
            if confirmed
            else ("insufficient_close_confirmation" if below_count > 0 else "support_intact")
        )
        return result

    def calculate_trigger(
        self,
        *,
        cmp: float | None,
        atr: float | None,
        support: float | None = None,
        trend: ExitTrend | None = None,
        tick_size: float | None = None,
        existing_sell_trigger: float | None = None,
        hard_risk_limit_price: float | None = None,
    ) -> TriggerCalculation:
        cfg = self.config
        details: dict[str, Any] = {
            "method": "NONE",
            "atr": _round_optional(atr, 4),
            "recent_support": _round_optional(support, 2),
            "atr_multiplier": cfg.atr_multiplier,
            "tick_size": tick_size,
            "existing_sell_trigger": _round_optional(existing_sell_trigger, 2),
            "hard_risk_limit_price": _round_optional(hard_risk_limit_price, 2),
            "revision_code": None,
            "warnings": [],
        }
        if cmp is None or cmp <= 0:
            details["trigger_reason"] = "CMP unavailable; no trigger calculated."
            return TriggerCalculation(None, None, details)

        min_gap = cmp * cfg.minimum_trigger_gap_pct / 100.0
        max_gap = cmp * cfg.maximum_trigger_gap_pct / 100.0

        # ATR candidate
        atr_trigger = None
        atr_gap = None
        atr_method = None
        if atr is not None and atr > 0:
            atr_gap = atr * cfg.atr_multiplier
            atr_method = "ATR"
        else:
            atr_gap = min_gap
            atr_method = "MINIMUM_PERCENT_FALLBACK"
        atr_clamped_gap = min(max(atr_gap, min_gap), max_gap)
        atr_trigger = self._round_trigger_down(
            cmp - atr_clamped_gap, cmp=cmp, tick_size=tick_size, min_gap=min_gap
        )

        # Structure candidate
        structure_trigger = None
        structure_reason = None
        if support is not None and support > 0 and atr is not None and atr > 0:
            structure_raw = support - (atr * float(cfg.structure_buffer_atr))
            structure_trigger = self._round_trigger_down(
                structure_raw, cmp=cmp, tick_size=tick_size, min_gap=min_gap
            )
            structure_reason = "support_minus_atr_buffer"
        elif support is not None and support > 0:
            structure_raw = support * (1 - cfg.support_breakdown_tolerance_pct / 100.0)
            structure_trigger = self._round_trigger_down(
                structure_raw, cmp=cmp, tick_size=tick_size, min_gap=min_gap
            )
            structure_reason = "support_minus_tolerance_fallback"
        else:
            structure_reason = "support_unavailable"

        selected = atr_trigger
        selected_method = "ATR_BASELINE"
        trigger_reason = "ATR-based protective trigger selected."

        if cfg.structure_aware_trigger_enabled and structure_trigger is not None:
            # Choose based on trend/strategy context. Never blindly pick lower/higher.
            if trend == ExitTrend.STRONG:
                # Prefer structure-aware protection when reliable support exists.
                selected = structure_trigger
                selected_method = "STRUCTURE_AWARE"
                trigger_reason = (
                    "Structure-aware protection selected using recent support and ATR buffer."
                )
            elif trend in {ExitTrend.WEAKENING_UPTREND, ExitTrend.WEAKENING}:
                # Tighter (closer to CMP) protection, but don't go above CMP.
                selected = max(atr_trigger, structure_trigger)
                selected_method = "ATR_TIGHTENED" if selected == atr_trigger else "STRUCTURE_AWARE"
                trigger_reason = "Tighter protective trigger selected for weakening trend."
            elif trend == ExitTrend.SIDEWAYS:
                selected = structure_trigger
                selected_method = "STRUCTURE_AWARE"
                trigger_reason = "Support-aware trigger selected for sideways trend."
            elif trend == ExitTrend.FALLING:
                # Capital protection priority: prefer the trigger closer to CMP (tighter) to limit downside.
                selected = max(atr_trigger, structure_trigger)
                selected_method = "ATR_TIGHTENED" if selected == atr_trigger else "STRUCTURE_AWARE"
                trigger_reason = "Tighter capital-protection trigger selected for falling trend."
            elif trend == ExitTrend.POTENTIAL_RECOVERY:
                # Avoid excessively tight trigger; prefer wider (lower) but still protective.
                selected = min(atr_trigger, structure_trigger)
                selected_method = "ATR_BASELINE" if selected == atr_trigger else "STRUCTURE_AWARE"
                trigger_reason = "Less-tight protective trigger selected to avoid noise during potential recovery."
            else:
                # MIXED/UNKNOWN: use ATR baseline.
                selected = atr_trigger
                selected_method = "ATR_BASELINE"
                trigger_reason = "ATR baseline trigger selected for mixed/unclear trend."
        else:
            # Baseline behavior
            selected = atr_trigger
            selected_method = "ATR_BASELINE" if atr_method == "ATR" else "MINIMUM_PERCENT_FALLBACK"
            trigger_reason = (
                "ATR baseline trigger selected."
                if atr_method == "ATR"
                else "ATR unavailable; minimum percentage gap fallback used."
            )

        # Clamp final selected trigger to configured gap bounds where possible, but warn when conflicting.
        gap_pct = (cmp - selected) / cmp * 100 if cmp > 0 else None
        warnings: list[str] = []
        if gap_pct is not None and gap_pct < cfg.minimum_trigger_gap_pct:
            adjusted = self._round_trigger_down(
                cmp - min_gap, cmp=cmp, tick_size=tick_size, min_gap=min_gap
            )
            warnings.append(
                "Selected trigger was tighter than minimum gap; adjusted to minimum gap."
            )
            selected = adjusted
            gap_pct = (cmp - selected) / cmp * 100
        if gap_pct is not None and gap_pct > cfg.maximum_trigger_gap_pct:
            # Do not silently force a technically invalid protective trigger; keep selected but warn.
            warnings.append("Selected trigger exceeds maximum configured gap; review risk budget.")
            details["risk_budget_conflict"] = True
        else:
            details["risk_budget_conflict"] = False

        if (
            hard_risk_limit_price is not None
            and hard_risk_limit_price > 0
            and selected < hard_risk_limit_price
        ):
            warnings.append(
                "Suggested trigger is below the configured hard risk limit; review risk budget."
            )
            details["risk_budget_conflict"] = True

        if existing_sell_trigger is not None and selected <= existing_sell_trigger:
            details["revision_code"] = "NO_UPWARD_REVISION"
            warnings.append(
                "Suggested trigger is not above existing SELL trigger; no upward revision."
            )

        if selected >= cmp:
            selected = self._round_trigger_down(
                cmp - min_gap, cmp=cmp, tick_size=tick_size, min_gap=min_gap
            )
            warnings.append("Trigger adjusted to remain below CMP.")

        gap_pct = (cmp - selected) / cmp * 100 if cmp > 0 else None
        details.update(
            {
                "method": selected_method,
                "trigger_reason": trigger_reason,
                "atr_trigger": round(atr_trigger, 2) if atr_trigger is not None else None,
                "structure_trigger": round(structure_trigger, 2)
                if structure_trigger is not None
                else None,
                "structure_reason": structure_reason,
                "selected_trigger": round(selected, 2),
                "raw_gap_atr": round(atr_gap, 4) if atr_gap is not None else None,
                "applied_gap": round(cmp - selected, 4),
                "minimum_gap": round(min_gap, 4),
                "maximum_gap": round(max_gap, 4),
                "rounded_to_tick": bool(tick_size is not None and tick_size > 0),
                "trigger_below_cmp": selected < cmp,
                "revision_code": details.get("revision_code"),
                "warnings": warnings,
                "atr14": _round_optional(atr, 4),
            }
        )
        return TriggerCalculation(
            trigger=round(selected, 2),
            gap_pct=round(gap_pct, 2) if gap_pct is not None else None,
            details=details,
        )

    @staticmethod
    def _round_trigger_down(
        trigger: float, *, cmp: float, tick_size: float | None, min_gap: float
    ) -> float:
        value = float(trigger)
        if tick_size is not None and tick_size > 0:
            value = math.floor(value / tick_size) * tick_size
            if value >= cmp:
                value -= tick_size
        value = max(value, 0.01)
        if value >= cmp:
            value = max(cmp - min_gap, 0.01)
            if tick_size is not None and tick_size > 0:
                value = math.floor(value / tick_size) * tick_size
        return round(max(value, 0.01), 4)

    def _select_primary(
        self,
        *,
        cmp: float | None,
        trend: ExitTrend,
        profit_pct: float | None,
        profit_reached: bool,
        deep_loss: bool,
        structural_loss: bool,
        falling: bool,
        weakening: bool,
        sideways: bool,
        strong: bool,
        potential_recovery: bool,
        mixed: bool,
        unknown_trend: bool,
        thesis_break: bool,
        hard_risk_breached: bool,
        support_breakdown_confirmed: bool,
        support_breakdown_unconfirmed: bool,
        over_allocated: bool,
        light_allocation: bool,
        age: int | None,
        age_review: bool,
        near_resistance: bool,
        recovery_confirmed: bool,
        da: dict[str, Any],
        can_execute: bool,
    ) -> tuple[ExitAction, ExitStrategy, ExitUrgency, ExitReasonCode, str, list[str]]:
        suppressed: list[str] = []
        if not (
            self.config.refined_capital_protection_enabled
            and self.config.refined_hold_protect_enabled
        ):
            return self._select_primary_baseline(
                cmp=cmp,
                trend=trend,
                profit_pct=profit_pct,
                profit_reached=profit_reached,
                deep_loss=deep_loss,
                structural_loss=structural_loss,
                falling=falling,
                weakening=weakening,
                sideways=sideways,
                strong=strong,
                unknown_trend=unknown_trend,
                thesis_break=thesis_break,
                hard_risk_breached=hard_risk_breached,
                support_breakdown_unconfirmed=support_breakdown_unconfirmed,
                support_breakdown_confirmed=support_breakdown_confirmed,
                over_allocated=over_allocated,
                light_allocation=light_allocation,
                age=age,
                age_review=age_review,
                near_resistance=near_resistance,
                da=da,
                can_execute=can_execute,
                suppressed=suppressed,
            )
        if cmp is None:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.CMP_UNAVAILABLE,
                "CMP_UNAVAILABLE",
                suppressed,
            )

        # 1. Thesis invalidation / hard risk breach
        if thesis_break or hard_risk_breached:
            code = (
                ExitReasonCode.THESIS_INVALIDATED
                if thesis_break
                else ExitReasonCode.HARD_RISK_LIMIT_BREACHED
            )
            rule = "THESIS_INVALIDATED" if thesis_break else "HARD_RISK_LIMIT_BREACHED"
            if can_execute:
                return (
                    ExitAction.FULL,
                    ExitStrategy.CAPITAL_PROTECTION,
                    ExitUrgency.CRITICAL,
                    code,
                    rule,
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.CRITICAL,
                code,
                rule,
                suppressed,
            )

        # 2. Confirmed structural breakdown
        if support_breakdown_confirmed:
            if potential_recovery:
                suppressed.append("POTENTIAL_RECOVERY")
            if can_execute:
                return (
                    ExitAction.FULL,
                    ExitStrategy.CAPITAL_PROTECTION,
                    ExitUrgency.HIGH,
                    ExitReasonCode.SUPPORT_BREAK_CONFIRMED,
                    "SUPPORT_BREAK_CONFIRMED",
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.HIGH,
                ExitReasonCode.SUPPORT_BREAK_CONFIRMED,
                "SUPPORT_BREAK_CONFIRMED",
                suppressed,
            )

        # 3. Deep loss with continuing deterioration
        if (
            deep_loss
            and (falling or weakening or support_breakdown_unconfirmed)
            and not potential_recovery
        ):
            if can_execute:
                return (
                    ExitAction.FULL,
                    ExitStrategy.CAPITAL_PROTECTION,
                    ExitUrgency.HIGH,
                    ExitReasonCode.DEEP_UNREALIZED_LOSS,
                    "DEEP_LOSS_CONTINUING_DETERIORATION",
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.HIGH,
                ExitReasonCode.DEEP_UNREALIZED_LOSS,
                "DEEP_LOSS_CONTINUING_DETERIORATION",
                suppressed,
            )

        if deep_loss:
            # Deep loss but no continuing structural deterioration / possible recovery.
            if potential_recovery:
                suppressed.append("AUTO_EXIT_ON_DEEP_LOSS")
                return (
                    ExitAction.REVIEW,
                    ExitStrategy.CAPITAL_PROTECTION,
                    ExitUrgency.HIGH,
                    ExitReasonCode.RECOVERY_EMERGING,
                    "DEEP_LOSS_RECOVERY_EMERGING",
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.HIGH,
                ExitReasonCode.DEEP_UNREALIZED_LOSS,
                "DEEP_LOSS_REVIEW",
                suppressed,
            )

        # 4. Falling trend without confirmed breakdown
        if falling:
            if potential_recovery:
                suppressed.append("POTENTIAL_RECOVERY_CONFLICT")
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.HIGH if structural_loss else ExitUrgency.MEDIUM,
                ExitReasonCode.FALLING_TREND,
                "FALLING_TREND_NO_CONFIRMED_BREAKDOWN",
                suppressed,
            )

        # 5. Potential recovery
        if potential_recovery:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.RECOVERY_EMERGING,
                "POTENTIAL_RECOVERY_REVIEW",
                suppressed,
            )

        # 6. Profit management
        if profit_reached:
            if strong:
                if over_allocated:
                    return (
                        ExitAction.PARTIAL,
                        ExitStrategy.PROFIT_PROTECTION,
                        ExitUrgency.MEDIUM,
                        ExitReasonCode.OVER_ALLOCATED,
                        "STRONG_PROFIT_OVERALLOCATED_PARTIAL",
                        suppressed,
                    )
                if light_allocation:
                    return (
                        ExitAction.HOLD_AND_PROTECT,
                        ExitStrategy.PROFIT_PROTECTION,
                        ExitUrgency.LOW,
                        ExitReasonCode.HOLD_AND_PROTECT,
                        "STRONG_PROFIT_LIGHT_ALLOCATION_HOLD",
                        suppressed,
                    )
                if near_resistance:
                    return (
                        ExitAction.PARTIAL,
                        ExitStrategy.PROFIT_PROTECTION,
                        ExitUrgency.LOW,
                        ExitReasonCode.PARTIAL_PROFIT_BOOKING,
                        "STRONG_PROFIT_NEAR_RESISTANCE_PARTIAL",
                        suppressed,
                    )
                return (
                    ExitAction.HOLD_AND_PROTECT,
                    ExitStrategy.PROFIT_PROTECTION,
                    ExitUrgency.LOW,
                    ExitReasonCode.STRONG_TREND,
                    "STRONG_PROFIT_HOLD_AND_PROTECT",
                    suppressed,
                )

            if weakening:
                # Weakening uptrend with profit: partial/review/hold-and-protect depending on conditions.
                if (
                    over_allocated
                    or near_resistance
                    or (age is not None and age >= self.config.holding_review_interval_days)
                ):
                    return (
                        ExitAction.PARTIAL,
                        ExitStrategy.PROFIT_BOOKING,
                        ExitUrgency.MEDIUM,
                        ExitReasonCode.PROFIT_AT_RISK,
                        "WEAKENING_UPTREND_PROFIT_PARTIAL",
                        suppressed,
                    )
                return (
                    ExitAction.HOLD_AND_PROTECT,
                    ExitStrategy.PROFIT_PROTECTION,
                    ExitUrgency.MEDIUM,
                    ExitReasonCode.PROFIT_AT_RISK,
                    "WEAKENING_UPTREND_PROFIT_PROTECT",
                    suppressed,
                )

            if sideways:
                if age_review or over_allocated or not near_resistance:
                    return (
                        ExitAction.PARTIAL,
                        ExitStrategy.PROFIT_BOOKING,
                        ExitUrgency.MEDIUM,
                        ExitReasonCode.PROFIT_REVIEW_REACHED,
                        "SIDEWAYS_PROFIT_PARTIAL",
                        suppressed,
                    )
                return (
                    ExitAction.HOLD_AND_PROTECT,
                    ExitStrategy.PROFIT_PROTECTION,
                    ExitUrgency.LOW,
                    ExitReasonCode.PROFIT_REVIEW_REACHED,
                    "SIDEWAYS_PROFIT_HOLD",
                    suppressed,
                )

            if mixed or unknown_trend:
                return (
                    ExitAction.REVIEW,
                    ExitStrategy.PROFIT_BOOKING,
                    ExitUrgency.MEDIUM,
                    ExitReasonCode.INSUFFICIENT_OHLCV
                    if unknown_trend
                    else ExitReasonCode.PROFIT_REVIEW_REACHED,
                    "PROFIT_REVIEW_MIXED_OR_UNKNOWN",
                    suppressed,
                )

        # DA recovery (capital efficiency / recovery path)
        if da["eligible"]:
            return (
                ExitAction.PARTIAL,
                ExitStrategy.CAPITAL_RECOVERY,
                ExitUrgency.MEDIUM,
                ExitReasonCode.DA_RECOVERY_ELIGIBLE,
                "DA_CAPITAL_RECOVERY",
                suppressed,
            )
        if da["cooling_active"]:
            return (
                ExitAction.HOLD_AND_PROTECT,
                ExitStrategy.CAPITAL_RECOVERY,
                ExitUrgency.LOW,
                ExitReasonCode.DA_COOLING_PERIOD,
                "DA_COOLING_PERIOD_HOLD",
                suppressed,
            )
        if da["history_unavailable"]:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_RECOVERY,
                ExitUrgency.MEDIUM,
                ExitReasonCode.DA_HISTORY_UNAVAILABLE,
                "DA_HISTORY_UNAVAILABLE_REVIEW",
                suppressed,
            )

        # 7. Capital efficiency / remaining cases
        if unknown_trend:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.INSUFFICIENT_OHLCV,
                "UNKNOWN_TREND_REVIEW",
                suppressed,
            )

        if support_breakdown_unconfirmed and (weakening or mixed):
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.SUPPORT_BREAK_UNCONFIRMED,
                "SUPPORT_BREAK_UNCONFIRMED_REVIEW",
                suppressed,
            )

        if age_review and (sideways or mixed):
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_EFFICIENCY,
                ExitUrgency.LOW,
                ExitReasonCode.HOLDING_AGE_REVIEW,
                "AGE_REVIEW_CAPITAL_EFFICIENCY",
                suppressed,
            )

        if weakening and structural_loss:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.WEAKENING_TREND,
                "WEAKENING_STRUCTURAL_LOSS_REVIEW",
                suppressed,
            )

        if sideways and structural_loss:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.WEAKENING_TREND,
                "SIDEWAYS_STRUCTURAL_LOSS_REVIEW",
                suppressed,
            )

        if over_allocated:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_EFFICIENCY,
                ExitUrgency.MEDIUM,
                ExitReasonCode.OVER_ALLOCATED,
                "OVERALLOCATED_REVIEW",
                suppressed,
            )

        if strong:
            return (
                ExitAction.HOLD_AND_PROTECT,
                ExitStrategy.PROFIT_PROTECTION,
                ExitUrgency.LOW,
                ExitReasonCode.STRONG_TREND,
                "STRONG_HOLD_AND_PROTECT",
                suppressed,
            )

        if mixed:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_EFFICIENCY,
                ExitUrgency.LOW,
                ExitReasonCode.NO_ACTION,
                "MIXED_TREND_REVIEW",
                suppressed,
            )

        return (
            ExitAction.NO_ACTION,
            ExitStrategy.CAPITAL_EFFICIENCY,
            ExitUrgency.LOW,
            ExitReasonCode.NO_ACTION,
            "NO_ACTION",
            suppressed,
        )

    def _select_primary_baseline(
        self,
        *,
        cmp: float | None,
        trend: ExitTrend,
        profit_pct: float | None,
        profit_reached: bool,
        deep_loss: bool,
        structural_loss: bool,
        falling: bool,
        weakening: bool,
        sideways: bool,
        strong: bool,
        unknown_trend: bool,
        thesis_break: bool,
        hard_risk_breached: bool,
        support_breakdown_unconfirmed: bool,
        support_breakdown_confirmed: bool,
        over_allocated: bool,
        light_allocation: bool,
        age: int | None,
        age_review: bool,
        near_resistance: bool,
        da: dict[str, Any],
        can_execute: bool,
        suppressed: list[str],
    ) -> tuple[ExitAction, ExitStrategy, ExitUrgency, ExitReasonCode, str, list[str]]:
        """Legacy rule path used for controlled baseline comparison."""
        if cmp is None:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.CMP_UNAVAILABLE,
                "BASELINE_CMP_UNAVAILABLE",
                suppressed,
            )
        if thesis_break or hard_risk_breached:
            code = (
                ExitReasonCode.THESIS_BREAK
                if thesis_break
                else ExitReasonCode.HARD_RISK_LIMIT_BREACHED
            )
            if can_execute:
                return (
                    ExitAction.FULL,
                    ExitStrategy.CAPITAL_PROTECTION,
                    ExitUrgency.CRITICAL,
                    code,
                    "BASELINE_THESIS_BREAK",
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.CRITICAL,
                code,
                "BASELINE_THESIS_BREAK_REVIEW",
                suppressed,
            )
        if (support_breakdown_unconfirmed or support_breakdown_confirmed) and falling:
            if can_execute:
                return (
                    ExitAction.FULL,
                    ExitStrategy.CAPITAL_PROTECTION,
                    ExitUrgency.HIGH,
                    ExitReasonCode.SUPPORT_BREAKDOWN,
                    "BASELINE_SUPPORT_BREAKDOWN",
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.HIGH,
                ExitReasonCode.SUPPORT_BREAKDOWN,
                "BASELINE_SUPPORT_BREAKDOWN_REVIEW",
                suppressed,
            )
        if deep_loss:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.HIGH,
                ExitReasonCode.DEEP_UNREALIZED_LOSS,
                "BASELINE_DEEP_LOSS_REVIEW",
                suppressed,
            )
        if falling:
            if profit_reached and can_execute:
                return (
                    ExitAction.FULL,
                    ExitStrategy.CAPITAL_PROTECTION,
                    ExitUrgency.HIGH,
                    ExitReasonCode.FALLING_TREND,
                    "BASELINE_FALLING_PROFIT_FULL",
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.FALLING_TREND,
                "BASELINE_FALLING_REVIEW",
                suppressed,
            )
        if profit_reached:
            if weakening:
                return (
                    ExitAction.FULL,
                    ExitStrategy.PROFIT_BOOKING,
                    ExitUrgency.MEDIUM,
                    ExitReasonCode.PROFIT_AT_RISK,
                    "BASELINE_PROFIT_WEAKENING_FULL",
                    suppressed,
                )
            if sideways:
                action = ExitAction.FULL if light_allocation else ExitAction.PARTIAL
                return (
                    action,
                    ExitStrategy.PROFIT_BOOKING,
                    ExitUrgency.MEDIUM,
                    ExitReasonCode.PROFIT_REVIEW_REACHED,
                    "BASELINE_PROFIT_SIDEWAYS",
                    suppressed,
                )
            if strong:
                if over_allocated:
                    return (
                        ExitAction.PARTIAL,
                        ExitStrategy.PROFIT_PROTECTION,
                        ExitUrgency.MEDIUM,
                        ExitReasonCode.OVER_ALLOCATED,
                        "BASELINE_PROFIT_OVERALLOCATED",
                        suppressed,
                    )
                if light_allocation:
                    return (
                        ExitAction.HOLD_AND_PROTECT,
                        ExitStrategy.PROFIT_PROTECTION,
                        ExitUrgency.LOW,
                        ExitReasonCode.HOLD_AND_PROTECT,
                        "BASELINE_PROFIT_LIGHT_HOLD",
                        suppressed,
                    )
                if near_resistance:
                    return (
                        ExitAction.PARTIAL,
                        ExitStrategy.PROFIT_PROTECTION,
                        ExitUrgency.LOW,
                        ExitReasonCode.PARTIAL_PROFIT_BOOKING,
                        "BASELINE_PROFIT_RESISTANCE",
                        suppressed,
                    )
                return (
                    ExitAction.HOLD_AND_PROTECT,
                    ExitStrategy.PROFIT_PROTECTION,
                    ExitUrgency.LOW,
                    ExitReasonCode.STRONG_TREND,
                    "BASELINE_PROFIT_STRONG_HOLD",
                    suppressed,
                )
            return (
                ExitAction.REVIEW,
                ExitStrategy.PROFIT_BOOKING,
                ExitUrgency.MEDIUM,
                ExitReasonCode.INSUFFICIENT_OHLCV
                if unknown_trend
                else ExitReasonCode.PROFIT_REVIEW_REACHED,
                "BASELINE_PROFIT_NO_TREND",
                suppressed,
            )
        if da["eligible"]:
            return (
                ExitAction.PARTIAL,
                ExitStrategy.CAPITAL_RECOVERY,
                ExitUrgency.MEDIUM,
                ExitReasonCode.DA_RECOVERY_ELIGIBLE,
                "BASELINE_DA_RECOVERY",
                suppressed,
            )
        if da["cooling_active"]:
            return (
                ExitAction.HOLD_AND_PROTECT,
                ExitStrategy.CAPITAL_RECOVERY,
                ExitUrgency.LOW,
                ExitReasonCode.DA_COOLING_PERIOD,
                "BASELINE_DA_COOLING",
                suppressed,
            )
        if da["history_unavailable"]:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_RECOVERY,
                ExitUrgency.MEDIUM,
                ExitReasonCode.DA_HISTORY_UNAVAILABLE,
                "BASELINE_DA_NO_HISTORY",
                suppressed,
            )
        if unknown_trend:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.INSUFFICIENT_OHLCV,
                "BASELINE_UNKNOWN_TREND",
                suppressed,
            )
        if age_review and sideways:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_EFFICIENCY,
                ExitUrgency.LOW,
                ExitReasonCode.HOLDING_AGE_REVIEW,
                "BASELINE_AGE_REVIEW",
                suppressed,
            )
        if weakening and structural_loss:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.WEAKENING_TREND,
                "BASELINE_WEAKENING_LOSS",
                suppressed,
            )
        if sideways and structural_loss:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_PROTECTION,
                ExitUrgency.MEDIUM,
                ExitReasonCode.WEAKENING_TREND,
                "BASELINE_SIDEWAYS_LOSS",
                suppressed,
            )
        if over_allocated:
            return (
                ExitAction.REVIEW,
                ExitStrategy.CAPITAL_EFFICIENCY,
                ExitUrgency.MEDIUM,
                ExitReasonCode.OVER_ALLOCATED,
                "BASELINE_OVERALLOCATED",
                suppressed,
            )
        if strong:
            return (
                ExitAction.HOLD_AND_PROTECT,
                ExitStrategy.PROFIT_PROTECTION,
                ExitUrgency.LOW,
                ExitReasonCode.STRONG_TREND,
                "BASELINE_STRONG_HOLD",
                suppressed,
            )
        return (
            ExitAction.NO_ACTION,
            ExitStrategy.CAPITAL_EFFICIENCY,
            ExitUrgency.LOW,
            ExitReasonCode.NO_ACTION,
            "BASELINE_NO_ACTION",
            suppressed,
        )

    def _allocation_band(self, utilization_pct: float | None) -> str:
        if utilization_pct is None:
            return "UNKNOWN"
        tolerance = self.config.full_allocation_tolerance_pct
        if utilization_pct > 100 + tolerance:
            return "OVER_ALLOCATED"
        if utilization_pct >= 100 - tolerance:
            return "FULL"
        if utilization_pct < self.config.light_allocation_max_pct:
            return "LIGHT"
        return "PARTIAL"

    def _near_resistance(self, cmp: float | None, resistance: float | None) -> bool:
        if cmp is None or resistance is None or cmp <= 0:
            return False
        return (resistance - cmp) / cmp * 100 <= self.config.minimum_upside_pct

    def _da_metrics(
        self,
        *,
        item: ExitEvaluationInput,
        trend: ExitTrend,
        cmp: float | None,
        average_price: float,
        evaluated_date: date,
    ) -> dict[str, Any]:
        cfg = self.config
        near_average = bool(
            cmp is not None
            and average_price > 0
            and cmp >= average_price * (1 - cfg.da_recovery_tolerance_pct / 100.0)
        )
        weak_outlook = trend in {
            ExitTrend.WEAKENING,
            ExitTrend.WEAKENING_UPTREND,
            ExitTrend.SIDEWAYS,
            ExitTrend.MIXED,
        }
        history_reliable = bool(item.trade_history_reliable)
        participation = item.da_participation if history_reliable else None
        sessions_since_buy = _trading_sessions_between(item.da_last_buy_date, evaluated_date)
        sessions_since_sell = _trading_sessions_between(item.da_last_sell_date, evaluated_date)
        cooling_active = bool(
            participation
            and (
                (sessions_since_buy is not None and sessions_since_buy < cfg.da_cooling_period_days)
                or (
                    sessions_since_sell is not None
                    and sessions_since_sell < cfg.da_cooling_period_days
                )
            )
        )
        history_unavailable = bool(not history_reliable and near_average and weak_outlook)
        eligible = bool(
            history_reliable
            and participation
            and near_average
            and weak_outlook
            and not cooling_active
        )
        return {
            "history_reliable": history_reliable,
            "participation": participation,
            "buy_count": item.da_buy_count,
            "sell_count": item.da_sell_count,
            "near_average": near_average,
            "weak_outlook": weak_outlook,
            "cooling_active": cooling_active,
            "history_unavailable": history_unavailable,
            "eligible": eligible,
            "last_buy_date": item.da_last_buy_date.isoformat() if item.da_last_buy_date else None,
            "last_sell_date": item.da_last_sell_date.isoformat()
            if item.da_last_sell_date
            else None,
            "sessions_since_buy": sessions_since_buy,
            "sessions_since_sell": sessions_since_sell,
            "cooling_period_days": cfg.da_cooling_period_days,
        }

    def _data_quality(
        self,
        *,
        item: ExitEvaluationInput,
        cmp: float | None,
        trend: ExitTrend,
        sellable_verified: bool,
        order_state_verified: bool,
    ) -> tuple[ExitDataQuality, dict[str, Any]]:
        details = {
            "holdings_fresh": bool(item.holdings_fresh),
            "cmp_fresh": bool(item.cmp_fresh and cmp is not None),
            "ohlcv_available": trend != ExitTrend.UNKNOWN,
            "trade_history_reliable": bool(item.trade_history_reliable),
            "sellable_quantity_confidence": "HIGH" if sellable_verified else "UNKNOWN",
            "existing_sell_order_state": "COMPLETE" if order_state_verified else "UNAVAILABLE",
        }
        if not details["holdings_fresh"] or not details["cmp_fresh"]:
            return ExitDataQuality.UNAVAILABLE, details
        if not details["ohlcv_available"]:
            return ExitDataQuality.PARTIAL, details
        if not (
            details["trade_history_reliable"]
            and details["sellable_quantity_confidence"] == "HIGH"
            and details["existing_sell_order_state"] == "COMPLETE"
        ):
            return ExitDataQuality.PARTIAL, details
        return ExitDataQuality.COMPLETE, details

    @staticmethod
    def _can_execute(
        *,
        action_allowed: bool,
        cmp: float | None,
        sellable_verified: bool,
        order_state_verified: bool,
        available_quantity: int | None,
        data_quality: ExitDataQuality,
    ) -> bool:
        return bool(
            action_allowed
            and cmp is not None
            and cmp > 0
            and sellable_verified
            and order_state_verified
            and available_quantity is not None
            and available_quantity > 0
            and data_quality != ExitDataQuality.UNAVAILABLE
        )

    def _suggested_quantity(
        self,
        *,
        action: ExitAction,
        strategy: ExitStrategy,
        sellable_quantity: int,
        available_quantity: int,
        cost_basis: float,
        cmp: float | None,
    ) -> int:
        if sellable_quantity <= 0 or available_quantity <= 0:
            return 0
        if action == ExitAction.FULL:
            return max(min(int(sellable_quantity), int(available_quantity)), 0)
        if action != ExitAction.PARTIAL:
            return 0
        if strategy == ExitStrategy.CAPITAL_RECOVERY:
            if cmp is None or cmp <= 0:
                return 0
            target_release = cost_basis * self.config.da_capital_release_pct / 100.0
            quantity = int(math.floor(target_release / cmp))
        elif strategy == ExitStrategy.PROFIT_PROTECTION:
            quantity = int(
                math.floor(sellable_quantity * self.config.partial_profit_protection_fraction)
            )
        else:
            quantity = int(
                math.floor(sellable_quantity * self.config.partial_profit_booking_fraction)
            )
        return max(min(quantity, int(available_quantity)), 0)

    def _resolve_urgency(
        self, *, base: ExitUrgency, age: int | None, allocation_band: str, action: ExitAction
    ) -> ExitUrgency:
        level = {
            ExitUrgency.LOW: 1,
            ExitUrgency.MEDIUM: 2,
            ExitUrgency.HIGH: 3,
            ExitUrgency.CRITICAL: 4,
        }[base]
        if age is not None and self.config.holding_review_interval_days > 0:
            level += min(int(age) // self.config.holding_review_interval_days, 2)
        if allocation_band == "OVER_ALLOCATED" and action != ExitAction.NO_ACTION:
            level += 1
        if action == ExitAction.HOLD_AND_PROTECT:
            level = min(level, 3)
        elif action == ExitAction.NO_ACTION:
            level = min(level, 2)
        level = max(1, min(level, 4))
        return {
            1: ExitUrgency.LOW,
            2: ExitUrgency.MEDIUM,
            3: ExitUrgency.HIGH,
            4: ExitUrgency.CRITICAL,
        }[level]

    @staticmethod
    def _append_reason(codes: list[ExitReasonCode], code: ExitReasonCode) -> None:
        if code not in codes:
            codes.append(code)

    @staticmethod
    def _candidate_id(
        *,
        broker_connection_id: int | None,
        exchange: str | None,
        symbol: str,
        trading_type: ExitTradingType,
    ) -> str:
        seed = "|".join(
            [
                str(broker_connection_id or ""),
                str(exchange or "").upper(),
                str(symbol or "").upper(),
                trading_type.value,
            ]
        )
        digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]
        return f"exit-{digest}"

    def _atr(self, df: pd.DataFrame) -> float | None:
        if not {"high", "low", "close"}.issubset(df.columns):
            return None
        high = pd.to_numeric(df["high"], errors="coerce")
        low = pd.to_numeric(df["low"], errors="coerce")
        close = pd.to_numeric(df["close"], errors="coerce")
        previous_close = close.shift(1)
        true_range = pd.concat(
            [(high - low).abs(), (high - previous_close).abs(), (low - previous_close).abs()],
            axis=1,
        ).max(axis=1)
        atr = (
            true_range.rolling(window=self.config.atr_period).mean().iloc[-1]
            if len(true_range)
            else None
        )
        if atr is None or pd.isna(atr):
            return None
        return float(atr)


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return result


def _round_optional(value: float | None, digits: int) -> float | None:
    if value is None or math.isnan(value) or math.isinf(value):
        return None
    return round(float(value), digits)


def _safe_min(series: pd.Series | None) -> float | None:
    if series is None or len(series) == 0:
        return None
    value = series.min()
    return None if value is None or pd.isna(value) else float(value)


def _safe_max(series: pd.Series | None) -> float | None:
    if series is None or len(series) == 0:
        return None
    value = series.max()
    return None if value is None or pd.isna(value) else float(value)


def _trading_sessions_between(start: date | None, end: date) -> int | None:
    if start is None:
        return None
    if start >= end:
        return 0
    count = 0
    cursor = start
    while cursor < end:
        cursor = cursor + timedelta(days=1)
        if cursor.weekday() < 5:
            count += 1
    return count
