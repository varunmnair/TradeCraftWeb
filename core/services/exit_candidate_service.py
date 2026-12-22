"""Orchestration for Phase 1 Swing Exit Candidates.

This service reads the live session, approved entry allocations, persisted trade
history, stored OHLCV, and read-only broker order state, then delegates each
SWING holding to :class:`SwingExitEvaluationService`.  It never places, modifies,
or cancels an order and it never touches the BUY candidate pipeline.

LONG and DAY trading types are explicitly unsupported in Phase 1 and return a
``NOT_EVALUATED`` result with no placeholder candidates.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable

from core.exit_candidates import (
    ExitAction,
    ExitCandidate,
    ExitCandidateResult,
    ExitCandidateSummary,
    ExitDataQuality,
    ExitTradingType,
    ExitUrgency,
    not_evaluated_result,
)
from core.exit_config import ExitConfig, get_exit_config
from core.market_data.ohlcv_store import get_ohlcv_multi
from core.services.exit_order_state import (
    BrokerSellState,
    ExitOrderStateService,
    normalize_holding_symbol,
)
from core.services.swing_exit_evaluation import (
    ExitEvaluationInput,
    SwingExitEvaluationService,
)
from core.services.trade_history_ingestion import load_trades_for_account
from core.services.trade_history_normalization import parse_trade_date

logger = logging.getLogger(__name__)

MAX_HISTORY_DAYS = 400

URGENCY_RANK = {
    ExitUrgency.CRITICAL: 0,
    ExitUrgency.HIGH: 1,
    ExitUrgency.MEDIUM: 2,
    ExitUrgency.LOW: 3,
}
ACTION_RANK = {
    ExitAction.FULL: 0,
    ExitAction.PARTIAL: 1,
    ExitAction.REVIEW: 2,
    ExitAction.HOLD_AND_PROTECT: 3,
    ExitAction.NO_ACTION: 4,
}


class InvalidTradingTypeError(ValueError):
    """Raised when a caller passes a trading type outside SWING/LONG/DAY."""


class BrokerScopeMismatchError(ValueError):
    """Raised when a request targets a different broker connection than the session."""


@dataclass
class _PositionContext:
    holding: dict[str, Any]
    symbol: str
    exchange: str
    quantity: int
    average_price: float
    cmp: float | None
    cmp_fresh: bool
    allocation: float | None
    thesis_break_price: float | None
    holding_age_days: int | None
    holding_age_reliable: bool
    holding_age_reason: str | None
    trade_history_reliable: bool
    da_participation: bool
    da_buy_count: int
    da_sell_count: int
    da_last_buy_date: date | None
    da_last_sell_date: date | None


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def coerce_trading_type(value: Any) -> ExitTradingType:
    if isinstance(value, ExitTradingType):
        return value
    try:
        return ExitTradingType(str(value or "").strip().upper())
    except ValueError as exc:
        raise InvalidTradingTypeError(
            f"Unsupported trading type '{value}'. Use SWING, LONG, or DAY."
        ) from exc


class ExitCandidateService:
    """Builds an explicit, explainable exit result for one session."""

    def __init__(
        self,
        *,
        evaluator: SwingExitEvaluationService | None = None,
        order_state_service: ExitOrderStateService | None = None,
        config: ExitConfig | None = None,
        session_factory: Callable[[], Any] | None = None,
        trade_loader: Callable[..., list[dict[str, Any]]] | None = None,
        ohlcv_loader: Callable[..., dict[str, list[dict[str, Any]]]] | None = None,
    ) -> None:
        self.config = config or get_exit_config()
        self.evaluator = evaluator or SwingExitEvaluationService(self.config)
        self.order_state_service = order_state_service or ExitOrderStateService()
        self._session_factory = session_factory
        self._trade_loader = trade_loader or load_trades_for_account
        self._ohlcv_loader = ohlcv_loader or get_ohlcv_multi

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    def generate(
        self,
        *,
        context: Any,
        trading_type: ExitTradingType | str,
        broker_connection_id: int | None = None,
    ) -> ExitCandidateResult:
        resolved_type = coerce_trading_type(trading_type)
        evaluated_at = datetime.now(timezone.utc)
        evaluated_at_text = evaluated_at.isoformat().replace("+00:00", "Z")

        session_id = getattr(context, "session_id", None)
        broker_name = getattr(context, "broker_name", None)
        context_connection_id = getattr(context, "trading_broker_connection_id", None)
        connection_id = (
            broker_connection_id if broker_connection_id is not None else context_connection_id
        )
        self._validate_scope(connection_id, context_connection_id)

        if resolved_type != ExitTradingType.SWING:
            return not_evaluated_result(
                trading_type=resolved_type,
                session_id=session_id,
                broker=broker_name,
                broker_connection_id=connection_id,
                evaluated_at=evaluated_at_text,
            )

        cache = getattr(context, "session_cache", None)
        broker = getattr(context, "broker", None) or getattr(cache, "broker", None)

        holdings_fresh = True
        try:
            raw_holdings = cache.get_holdings() if cache is not None else []
        except Exception as exc:  # noqa: BLE001 - session cache boundary
            logger.warning("Exit candidate generation: holdings unavailable: %s", exc)
            raw_holdings = []
            holdings_fresh = False

        holdings = self._normalize_holdings(raw_holdings or [])
        if not holdings:
            return ExitCandidateResult(
                session_id=session_id,
                broker=broker_name,
                broker_connection_id=connection_id,
                trading_type=resolved_type,
                status="SUCCESS",
                candidates=[],
                summary=ExitCandidateSummary(),
                data_quality=(
                    ExitDataQuality.COMPLETE if holdings_fresh else ExitDataQuality.UNAVAILABLE
                ),
                evaluated_at=evaluated_at_text,
                message=(
                    "No open holdings to evaluate."
                    if holdings_fresh
                    else "Holdings could not be loaded reliably."
                ),
            )

        cmp_manager = self._cmp_manager(cache)
        allocations, thesis_breaks, hard_risk_limits = self._entry_maps(cache)
        trades_by_symbol = self._load_trades_by_symbol(context)
        candles_by_symbol = self._load_candles([h["symbol"] for h in holdings])
        order_state = self.order_state_service.load_state(broker)

        candidates = [
            self._evaluate_position(
                holding=holding,
                broker_name=broker_name,
                connection_id=connection_id,
                cmp_manager=cmp_manager,
                allocations=allocations,
                thesis_breaks=thesis_breaks,
                hard_risk_limits=hard_risk_limits,
                trades_by_symbol=trades_by_symbol,
                candles_by_symbol=candles_by_symbol,
                order_state=order_state,
                holdings_fresh=holdings_fresh,
                evaluated_at=evaluated_at,
            )
            for holding in holdings
        ]
        candidates.sort(
            key=lambda c: (
                URGENCY_RANK.get(c.urgency, 9),
                ACTION_RANK.get(c.exit_action, 9),
                c.symbol,
            )
        )

        return ExitCandidateResult(
            session_id=session_id,
            broker=broker_name,
            broker_connection_id=connection_id,
            trading_type=resolved_type,
            status="SUCCESS",
            candidates=candidates,
            summary=self._summarize(candidates),
            data_quality=self._overall_data_quality(candidates, holdings_fresh),
            evaluated_at=evaluated_at_text,
            message=None,
        )

    # ------------------------------------------------------------------
    # Scope + inputs
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_scope(
        requested_connection_id: int | None, context_connection_id: int | None
    ) -> None:
        if (
            requested_connection_id is not None
            and context_connection_id is not None
            and int(requested_connection_id) != int(context_connection_id)
        ):
            raise BrokerScopeMismatchError(
                "Exit evaluation request targets a different broker connection "
                "than the authenticated session."
            )

    @staticmethod
    def _normalize_holdings(raw_holdings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for holding in raw_holdings:
            if not isinstance(holding, dict):
                continue
            symbol = normalize_holding_symbol(holding.get("tradingsymbol") or holding.get("symbol"))
            if not symbol:
                continue
            settled_quantity = int(holding.get("quantity") or 0)
            t1_quantity = int(holding.get("t1_quantity") or 0)
            quantity = settled_quantity + t1_quantity
            if quantity <= 0:
                continue
            normalized.append(
                {
                    **holding,
                    "symbol": symbol,
                    "tradingsymbol": holding.get("tradingsymbol") or symbol,
                    "exchange": holding.get("exchange") or "NSE",
                }
            )
        return normalized

    @staticmethod
    def _cmp_manager(cache: Any) -> Any:
        if cache is None:
            return None
        try:
            return cache.get_cmp_manager()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Exit generation: CMP manager unavailable: %s", exc)
            return None

    @staticmethod
    def _entry_maps(cache: Any) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
        allocations: dict[str, float] = {}
        thesis_breaks: dict[str, float] = {}
        hard_risk_limits: dict[str, float] = {}
        if cache is None:
            return allocations, thesis_breaks, hard_risk_limits
        try:
            levels = cache.get_entry_levels() or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("Exit generation: entry levels unavailable: %s", exc)
            return allocations, thesis_breaks, hard_risk_limits
        for level in levels:
            if not isinstance(level, dict):
                continue
            symbol = normalize_holding_symbol(level.get("symbol"))
            if not symbol:
                continue
            allocation = _to_float(level.get("Allocated") or level.get("allocated"))
            if allocation is not None:
                allocations[symbol] = allocation
            thesis_break = _to_float(level.get("thesis_break_price"))
            if thesis_break is not None:
                thesis_breaks[symbol] = thesis_break
            hard_risk = _to_float(
                level.get("hard_risk_limit_price") or level.get("risk_limit_price")
            )
            if hard_risk is not None:
                hard_risk_limits[symbol] = hard_risk
        return allocations, thesis_breaks, hard_risk_limits

    def _load_trades_by_symbol(self, context: Any) -> dict[str, list[dict[str, Any]]]:
        user_id = getattr(context, "user_record_id", None)
        broker_name = getattr(context, "broker_name", None)
        broker_account_id = getattr(context, "broker_user_id", None)
        if not user_id or not broker_name:
            return {}

        db = None
        try:
            if self._session_factory is None:
                from db.database import SessionLocal

                db = SessionLocal()
            else:
                db = self._session_factory()
            trades = self._trade_loader(
                db,
                user_id=user_id,
                broker=broker_name,
                broker_account_id=broker_account_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Exit generation: trade history unavailable: %s", exc)
            return {}
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:  # noqa: BLE001
                    pass

        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for trade in trades or []:
            if not isinstance(trade, dict):
                continue
            symbol = normalize_holding_symbol(trade.get("symbol"))
            side = str(trade.get("side") or "").strip().upper()
            trade_date = parse_trade_date(trade.get("trade_date"))
            quantity = int(trade.get("quantity") or 0)
            if not symbol or side not in {"BUY", "SELL"} or quantity <= 0:
                continue
            grouped[symbol].append({"side": side, "quantity": quantity, "trade_date": trade_date})
        return dict(grouped)

    def _load_candles(self, symbols: list[str]) -> dict[str, list[dict[str, Any]]]:
        try:
            return self._ohlcv_loader(symbols, days=self.config.candles_lookback_days) or {}
        except Exception as exc:  # noqa: BLE001 - OHLCV store is best-effort
            logger.warning("Exit generation: OHLCV unavailable: %s", exc)
            return {}

    @staticmethod
    def _resolve_cmp(
        holding: dict[str, Any],
        exchange: str,
        symbol: str,
        cmp_manager: Any,
    ) -> tuple[float | None, bool]:
        last_price = _to_float(holding.get("last_price"))
        if last_price is not None and last_price > 0:
            return last_price, True
        if cmp_manager is not None:
            try:
                cmp = _to_float(cmp_manager.get_cmp(exchange, symbol))
                if cmp is not None and cmp > 0:
                    return cmp, True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Exit generation: CMP lookup failed for %s: %s", symbol, exc)
        return None, False

    # ------------------------------------------------------------------
    # Position construction
    # ------------------------------------------------------------------
    def _evaluate_position(
        self,
        *,
        holding: dict[str, Any],
        broker_name: str | None,
        connection_id: int | None,
        cmp_manager: Any,
        allocations: dict[str, float],
        thesis_breaks: dict[str, float],
        hard_risk_limits: dict[str, float],
        trades_by_symbol: dict[str, list[dict[str, Any]]],
        candles_by_symbol: dict[str, list[dict[str, Any]]],
        order_state: BrokerSellState,
        holdings_fresh: bool,
        evaluated_at: datetime,
    ) -> ExitCandidate:
        symbol = holding["symbol"]
        exchange = str(holding.get("exchange") or "NSE")
        quantity = int(holding.get("quantity") or 0) + int(holding.get("t1_quantity") or 0)
        average_price = _to_float(holding.get("average_price")) or 0.0
        cmp, cmp_fresh = self._resolve_cmp(holding, exchange, symbol, cmp_manager)

        trades = trades_by_symbol.get(symbol, [])
        history_reliable = bool(trades)
        age, age_reliable, age_reason = self._holding_age(trades, quantity)
        da = self._da_context(trades, history_reliable)
        snapshot = self.order_state_service.snapshot(
            state=order_state, holding=holding, broker_name=broker_name
        )

        evaluation_input = ExitEvaluationInput(
            symbol=symbol,
            exchange=exchange,
            broker_connection_id=connection_id,
            trading_type=ExitTradingType.SWING,
            quantity=quantity,
            average_price=average_price,
            cmp=cmp,
            candles=candles_by_symbol.get(symbol, []) or [],
            holding_age_days=age,
            holding_age_reliable=age_reliable,
            holding_age_reason=age_reason,
            allocation=allocations.get(symbol),
            thesis_break_price=thesis_breaks.get(symbol),
            hard_risk_limit_price=hard_risk_limits.get(symbol),
            sellable_quantity=snapshot.sellable_quantity,
            sellable_quantity_reliable=snapshot.sellable_quantity_reliable,
            reserved_sell_quantity=snapshot.reserved_sell_quantity,
            sell_order_state_reliable=snapshot.order_state_reliable,
            existing_sell_trigger=snapshot.existing_sell_trigger,
            tick_size=self.config.tick_size,
            trade_history_reliable=history_reliable,
            da_participation=da["participation"],
            da_buy_count=da["buy_count"],
            da_sell_count=da["sell_count"],
            da_last_buy_date=da["last_buy_date"],
            da_last_sell_date=da["last_sell_date"],
            holdings_fresh=holdings_fresh,
            cmp_fresh=cmp_fresh,
            evaluated_at=evaluated_at,
        )
        candidate = self.evaluator.evaluate(evaluation_input)
        candidate.supporting_metrics["sell_order_state"] = snapshot.details
        return candidate

    @staticmethod
    def _holding_age(
        trades: list[dict[str, Any]], quantity: int
    ) -> tuple[int | None, bool, str | None]:
        """Weighted holding age, mirroring the holdings analyzer's safeguards."""
        dated = [trade for trade in trades if trade.get("trade_date") is not None]
        buy_trades = [trade for trade in dated if trade["side"] == "BUY"]
        if not buy_trades:
            return None, False, "no_buy_trades"

        oldest_buy = min(trade["trade_date"] for trade in buy_trades)
        relevant = [trade for trade in dated if trade["trade_date"] >= oldest_buy]
        total_buy = sum(trade["quantity"] for trade in relevant if trade["side"] == "BUY")
        total_sell = sum(trade["quantity"] for trade in relevant if trade["side"] == "SELL")
        net_quantity = total_buy - total_sell
        if quantity > 0 and net_quantity != quantity:
            return None, False, "trade_qty_mismatch"

        today = date.today()
        days_from_oldest = (today - oldest_buy).days
        if days_from_oldest > MAX_HISTORY_DAYS:
            return MAX_HISTORY_DAYS, True, "buy_trades_beyond_400_days"

        weighted_sum = 0.0
        matched_quantity = 0
        remaining = quantity
        for trade in sorted(buy_trades, key=lambda item: item["trade_date"], reverse=True):
            if remaining <= 0:
                break
            used = min(remaining, trade["quantity"])
            weighted_sum += used * trade["trade_date"].toordinal()
            matched_quantity += used
            remaining -= used
        if matched_quantity <= 0:
            return max(days_from_oldest, 0), True, None

        average_ordinal = weighted_sum / matched_quantity
        average_date = date.fromordinal(int(average_ordinal))
        return max((today - average_date).days, 0), True, None

    @staticmethod
    def _da_context(trades: list[dict[str, Any]], history_reliable: bool) -> dict[str, Any]:
        buy_dates = [
            trade["trade_date"]
            for trade in trades
            if trade["side"] == "BUY" and trade.get("trade_date") is not None
        ]
        sell_dates = [
            trade["trade_date"]
            for trade in trades
            if trade["side"] == "SELL" and trade.get("trade_date") is not None
        ]
        return {
            "participation": bool(history_reliable and len(buy_dates) >= 2),
            "buy_count": len(buy_dates),
            "sell_count": len(sell_dates),
            "last_buy_date": max(buy_dates) if buy_dates else None,
            "last_sell_date": max(sell_dates) if sell_dates else None,
        }

    # ------------------------------------------------------------------
    # Result assembly
    # ------------------------------------------------------------------
    @staticmethod
    def _summarize(candidates: list[ExitCandidate]) -> ExitCandidateSummary:
        return ExitCandidateSummary(
            total=len(candidates),
            executable=sum(1 for c in candidates if c.is_selectable),
            full_exit=sum(1 for c in candidates if c.exit_action == ExitAction.FULL),
            partial_exit=sum(1 for c in candidates if c.exit_action == ExitAction.PARTIAL),
            hold_and_protect=sum(
                1 for c in candidates if c.exit_action == ExitAction.HOLD_AND_PROTECT
            ),
            review=sum(1 for c in candidates if c.exit_action == ExitAction.REVIEW),
            no_action=sum(1 for c in candidates if c.exit_action == ExitAction.NO_ACTION),
            critical=sum(1 for c in candidates if c.urgency == ExitUrgency.CRITICAL),
            high=sum(1 for c in candidates if c.urgency == ExitUrgency.HIGH),
            medium=sum(1 for c in candidates if c.urgency == ExitUrgency.MEDIUM),
            low=sum(1 for c in candidates if c.urgency == ExitUrgency.LOW),
            estimated_proceeds=round(sum(c.estimated_proceeds for c in candidates), 2),
        )

    @staticmethod
    def _overall_data_quality(
        candidates: list[ExitCandidate], holdings_fresh: bool
    ) -> ExitDataQuality:
        if not holdings_fresh:
            return ExitDataQuality.UNAVAILABLE
        if not candidates:
            return ExitDataQuality.COMPLETE
        qualities = {candidate.data_quality for candidate in candidates}
        if qualities == {ExitDataQuality.UNAVAILABLE}:
            return ExitDataQuality.UNAVAILABLE
        if qualities == {ExitDataQuality.COMPLETE}:
            return ExitDataQuality.COMPLETE
        return ExitDataQuality.PARTIAL
