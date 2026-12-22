"""Swing Exit protection reconciliation and SELL GTT trigger revisions (Phase 4).

This module only raises an existing protective SELL GTT trigger.  It never
lowers a trigger, changes an order quantity, creates a second protective order
for the same quantity, or retries an uncertain broker response automatically.

Protection is reconciled from the current broker GTT list and order book.  Local
placement records are never used to infer that a holding is protected.
"""

from __future__ import annotations

import logging
import math
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Iterator

from core.exit_config import ExitConfig, get_exit_config
from core.market_data.ohlcv_store import get_ohlcv_multi
from core.runtime.session_registry import SessionContext
from core.services.exit_order_state import (
    ACTIVE_GTT_STATUSES,
    TERMINAL_GTT_STATUSES,
    BrokerSellState,
    ExitOrderStateService,
    normalize_holding_symbol,
)
from core.services.placement_guard import PlacementGuardService, classify_broker_error
from core.services.swing_exit_evaluation import SwingExitEvaluationService

logger = logging.getLogger(__name__)

PROTECTED = "PROTECTED"
REVISION_AVAILABLE = "REVISION_AVAILABLE"
UNPROTECTED = "UNPROTECTED"
STATUS_UNKNOWN = "STATUS_UNKNOWN"

READY = "READY"
BLOCKED = "BLOCKED"
UNSUPPORTED = "UNSUPPORTED"

SUCCESS = "SUCCESS"
FAILED = "FAILED"
UNCERTAIN = "UNCERTAIN"

IN_PLACE = "in_place"
CANCEL_REPLACE = "cancel_replace"
NO_REVISION = "unsupported"

# Suggestion-only reason codes.  A manual override (the user supplies a trigger)
# is allowed to bypass these, but never the safety checks around CMP, ticks,
# quantities, or broker support.
SUGGESTION_ONLY_CODES = {
    "atr_unavailable",
    "ohlcv_unavailable",
    "ohlcv_stale",
    "suggestion_unavailable",
    "trigger_not_above_current",
    "below_minimum_improvement",
    "revision_interval_unverified",
    "revision_interval_not_elapsed",
}

REASON_MESSAGES = {
    "broker_unsupported": "Trigger revisions are not supported for this broker.",
    "gtt_state_unavailable": "The broker GTT list could not be read reliably.",
    "order_state_unavailable": "The broker order book could not be read reliably.",
    "holding_state_unavailable": "Holdings could not be read reliably.",
    "holding_not_found": "The holding for this SELL GTT is no longer available.",
    "holding_quantity_mismatch": "The holding quantity no longer matches the SELL GTT.",
    "holding_quantity_reduced": "The holding/sellable quantity no longer supports this order's quantity.",
    "sellable_quantity_unverified": "Confirmed sellable quantity could not be verified.",
    "cmp_unavailable": "Current market price is unavailable.",
    "atr_unavailable": "ATR is unavailable, so no automatic trigger suggestion can be made.",
    "ohlcv_unavailable": "OHLCV data is unavailable for this symbol.",
    "ohlcv_stale": "OHLCV data is stale; refresh market data before reviewing a revision.",
    "trigger_unavailable": "The current trigger price could not be read from the broker.",
    "suggestion_unavailable": "A valid upward trigger suggestion could not be calculated.",
    "trigger_not_above_current": "The suggested trigger is not above the current trigger.",
    "below_minimum_improvement": "The suggested trigger improvement is below the configured minimum.",
    "revision_interval_unverified": "The last revision time could not be verified.",
    "revision_interval_not_elapsed": "The minimum revision interval has not elapsed.",
    "proposed_trigger_required": "A proposed trigger price is required.",
    "proposed_trigger_not_above_current": "The new trigger must be strictly above the current trigger.",
    "proposed_trigger_not_below_cmp": "The new trigger must remain below the current market price.",
    "active_order_required": "Only an active SELL GTT can be revised.",
    "order_not_found": "The SELL GTT was not found in the current broker state.",
    "order_not_active": "The SELL GTT is no longer active.",
    "invalid_tick_size": "The proposed price does not align to the broker tick size.",
    "invalid_quantity": "The SELL GTT quantity is invalid.",
    "invalid_limit_price": "The proposed limit price is invalid.",
    "limit_above_trigger": "The limit price cannot be above the trigger price for a SELL GTT.",
    "unsupported_limit_price": "This broker supports trigger-only SELL GTTs; a limit price cannot be set.",
    "cancel_replace_approval_required": "This broker requires cancel-and-replace. Explicit approval is required.",
}

BROKER_CAPABILITIES = {
    "zerodha": {
        "mode": IN_PLACE,
        "supports_limit": True,
        "tick_size": 0.05,
    },
    "upstox": {
        "mode": CANCEL_REPLACE,
        "supports_limit": False,
        "tick_size": 1.0,
    },
}


class ExitRevisionError(Exception):
    def __init__(
        self,
        message: str,
        *,
        error_code: str = "revision_blocked",
        http_status: int = 409,
        review: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.http_status = http_status
        self.review = review


@dataclass(frozen=True)
class RevisionCapability:
    broker_name: str
    mode: str
    supports_limit: bool
    tick_size: float | None

    @property
    def supported(self) -> bool:
        return self.mode in {IN_PLACE, CANCEL_REPLACE}

    @property
    def requires_explicit_approval(self) -> bool:
        return self.mode == CANCEL_REPLACE


@dataclass
class GttInfo:
    gtt_id: str
    symbol: str
    exchange: str
    quantity: int
    trigger: float | None
    order_price: float | None
    order_type: str
    product: str
    transaction_type: str
    status: str
    created_at: Any
    updated_at: Any
    instrument_token: str | None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        status = str(self.status or "").strip().lower()
        if status in TERMINAL_GTT_STATUSES:
            return False
        return status in ACTIVE_GTT_STATUSES


@dataclass
class RevisionRequest:
    gtt_id: str
    proposed_trigger: float | None = None
    proposed_limit_price: float | None = None
    allow_cancel_replace: bool = False


@dataclass
class GttVerification:
    verified: bool
    reason: str | None = None
    trigger: float | None = None
    quantity: int | None = None
    gtt_id: str | None = None


@dataclass
class ProtectionContext:
    now: datetime
    state: BrokerSellState
    holdings_by_symbol: dict[str, dict[str, Any]]
    candles_by_symbol: dict[str, list[dict[str, Any]]]
    cmp_manager: Any
    holdings_reliable: bool
    warnings: list[str]


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (list, tuple)):
        return _to_float(value[0]) if value else None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    parsed: datetime | None = None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.min)
    elif isinstance(value, (int, float)):
        try:
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(value).strip()
        if not text:
            return None
        candidate = text.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            for fmt in (
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S.%f",
                "%Y-%m-%d",
            ):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _candle_date(candle: dict[str, Any]) -> date | None:
    value = candle.get("trade_date") or candle.get("date")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        parsed = _parse_datetime(value)
        return parsed.date() if parsed else None
    return None


def _trigger_gap_pct(cmp: float | None, trigger: float | None) -> float | None:
    if cmp is None or trigger is None or cmp <= 0 or trigger <= 0:
        return None
    return round((cmp - trigger) / cmp * 100, 2)


def _improvement_pct(current: float | None, proposed: float | None) -> float | None:
    if current is None or proposed is None or current <= 0:
        return None
    return round((proposed - current) / current * 100, 2)


def _round_down_to_tick(value: float, tick: float | None) -> float:
    if tick is None or tick <= 0:
        return round(value, 2)
    return round(math.floor(value / tick + 1e-9) * tick, 4)


def _is_tick_aligned(value: float, tick: float | None) -> bool:
    if tick is None or tick <= 0:
        return True
    steps = round(value / tick)
    return abs(value - steps * tick) <= max(1e-4, tick * 1e-4)


def _response_status(response: Any) -> str | None:
    if response is None:
        return None
    if isinstance(response, dict):
        for key in ("status", "order_status", "message"):
            value = response.get(key)
            if value:
                return str(value)
        data = response.get("data")
        if isinstance(data, dict):
            for key in ("status", "order_status", "message"):
                value = data.get(key)
                if value:
                    return str(value)
    return None


def _extract_broker_order_id(response: Any) -> str | None:
    """Best-effort extraction from a broker GTT response."""
    if response is None:
        return None
    if isinstance(response, (str, int)):
        text = str(response).strip()
        return text or None
    if isinstance(response, dict):
        for key in (
            "trigger_id",
            "gtt_order_id",
            "gtt_id",
            "id",
            "order_id",
            "data",
        ):
            value = response.get(key)
            if isinstance(value, dict):
                nested = _extract_broker_order_id(value)
                if nested:
                    return nested
                continue
            if value is None:
                continue
            text = str(value).strip()
            if text:
                return text
    return None


def _gtt_info(gtt: dict[str, Any]) -> GttInfo | None:
    if not isinstance(gtt, dict):
        return None
    condition = gtt.get("condition") if isinstance(gtt.get("condition"), dict) else {}
    orders = gtt.get("orders") if isinstance(gtt.get("orders"), list) else []
    first = orders[0] if orders and isinstance(orders[0], dict) else {}

    transaction_type = str(
        first.get("transaction_type")
        or gtt.get("transaction_type")
        or gtt.get("txn_type")
        or ""
    ).strip().upper()
    symbol = normalize_holding_symbol(
        first.get("tradingsymbol")
        or condition.get("tradingsymbol")
        or gtt.get("tradingsymbol")
        or gtt.get("trading_symbol")
        or gtt.get("symbol")
    )
    exchange = str(
        condition.get("exchange")
        or first.get("exchange")
        or gtt.get("exchange")
        or "NSE"
    ).strip().upper()
    if exchange.endswith("_EQ"):
        exchange = exchange[:-3]

    trigger_values = condition.get("trigger_values") or gtt.get("trigger_values")
    trigger: float | None = None
    if isinstance(trigger_values, (list, tuple)):
        for value in trigger_values:
            parsed = _to_float(value)
            if parsed is not None and parsed > 0:
                trigger = parsed
                break
    else:
        parsed = _to_float(trigger_values)
        if parsed is not None and parsed > 0:
            trigger = parsed

    quantity = _to_int(first.get("quantity"))
    if quantity is None:
        quantity = _to_int(gtt.get("quantity"))
    if quantity is None:
        pending = _to_int(gtt.get("pending_quantity"))
        quantity = pending if pending is not None else 0

    gtt_id = str(
        gtt.get("id")
        or gtt.get("gtt_order_id")
        or condition.get("gtt_order_id")
        or ""
    ).strip()

    return GttInfo(
        gtt_id=gtt_id,
        symbol=symbol,
        exchange=exchange,
        quantity=max(int(quantity or 0), 0),
        trigger=trigger,
        order_price=_to_float(first.get("price")) or _to_float(gtt.get("price")),
        order_type=str(first.get("order_type") or "LIMIT").strip().upper() or "LIMIT",
        product=str(first.get("product") or "CNC").strip().upper() or "CNC",
        transaction_type=transaction_type,
        status=str(gtt.get("status") or "").strip().lower(),
        created_at=gtt.get("created_at"),
        updated_at=gtt.get("updated_at") or gtt.get("created_at"),
        instrument_token=(
            condition.get("instrument_token")
            or gtt.get("instrument_token")
            or first.get("instrument_token")
        ),
        raw=gtt,
    )


def _all_gtt_infos(gtts: list[dict[str, Any]]) -> list[GttInfo]:
    infos: list[GttInfo] = []
    for gtt in gtts or []:
        info = _gtt_info(gtt)
        if info is not None:
            infos.append(info)
    return infos


def _active_sell_gtt_infos(gtts: list[dict[str, Any]]) -> list[GttInfo]:
    return [
        info
        for info in _all_gtt_infos(gtts)
        if info.transaction_type == "SELL" and info.is_active and info.gtt_id
    ]


class ExitRevisionService:
    def __init__(
        self,
        *,
        config: ExitConfig | None = None,
        order_state_service: ExitOrderStateService | None = None,
        evaluator: SwingExitEvaluationService | None = None,
        ohlcv_loader: Callable[..., dict[str, list[dict[str, Any]]]] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config or get_exit_config()
        self._order_state = order_state_service or ExitOrderStateService()
        self._evaluator = evaluator or SwingExitEvaluationService(self.config)
        self._ohlcv_loader = ohlcv_loader or get_ohlcv_multi
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def capability(self, broker_name: str | None) -> RevisionCapability:
        name = str(broker_name or "").strip().lower()
        raw = BROKER_CAPABILITIES.get(name)
        if not raw:
            return RevisionCapability(
                broker_name=name,
                mode=NO_REVISION,
                supports_limit=False,
                tick_size=self.config.tick_size,
            )
        return RevisionCapability(
            broker_name=name,
            mode=str(raw["mode"]),
            supports_limit=bool(raw["supports_limit"]),
            tick_size=_to_float(raw.get("tick_size")) or self.config.tick_size,
        )

    def sell_protection(
        self,
        *,
        context: SessionContext,
        refresh: bool = True,
    ) -> dict[str, Any]:
        """Return active SELL GTT rows with protection and revision state."""
        protection = self._collect(context, refresh=refresh)
        rows = self._build_rows(context, protection)
        warnings = list(protection.warnings)
        for row in rows:
            for code in row.get("revision_reason_codes", []):
                if code in {
                    "gtt_state_unavailable",
                    "order_state_unavailable",
                    "holding_state_unavailable",
                    "holding_not_found",
                    "holding_quantity_mismatch",
                    "sellable_quantity_unverified",
                    "cmp_unavailable",
                    "ohlcv_unavailable",
                    "ohlcv_stale",
                }:
                    message = REASON_MESSAGES.get(code, code)
                    if message not in warnings:
                        warnings.append(message)
        data_quality = "COMPLETE"
        if not protection.state.gtt_state_reliable or not protection.holdings_reliable:
            data_quality = "UNAVAILABLE"
        elif warnings or not protection.state.orders_state_reliable:
            data_quality = "PARTIAL"
        return {
            "session_id": getattr(context, "session_id", ""),
            "broker": getattr(context, "broker_name", None),
            "broker_connection_id": getattr(context, "trading_broker_connection_id", None),
            "generated_at": _iso(protection.now),
            "rows": rows,
            "warnings": warnings,
            "data_quality": data_quality,
        }

    def review(
        self,
        *,
        context: SessionContext,
        request: RevisionRequest,
        refresh: bool = True,
    ) -> dict[str, Any]:
        protection = self._collect(context, refresh=refresh)
        return self._review_from_context(context, protection, request)

    def confirm(
        self,
        *,
        context: SessionContext,
        request: RevisionRequest,
        placement_guard: PlacementGuardService,
        user_id: int,
        idempotency_key: str,
        request_hash_value: str,
        guard_context: dict[str, Any],
    ) -> dict[str, Any]:
        replay = placement_guard.replay_if_completed(
            user_id=user_id,
            idempotency_key=idempotency_key,
            request_hash_value=request_hash_value,
        )
        if replay is not None:
            return self._with_replay(replay)

        lock_key = (int(user_id), str(getattr(context, "session_id", "")), request.gtt_id)
        with self._serialize(lock_key):
            if placement_guard.has_unresolved_placement(
                user_id=user_id,
                session_id=str(getattr(context, "session_id", "")),
                broker_connection_id=getattr(
                    context, "trading_broker_connection_id", None
                ),
            ):
                raise ExitRevisionError(
                    "A previous SELL GTT placement or revision is still in progress or "
                    "returned an uncertain broker response. Verify it in the broker app "
                    "and start a new broker session before revising again. No automatic "
                    "retry is allowed.",
                    error_code="uncertain_operation_requires_reconciliation",
                    http_status=409,
                )

            protection = self._collect(context, refresh=True)
            reviewed = self._review_from_context(context, protection, request)
            if reviewed["status"] != READY:
                codes = reviewed.get("reason_codes") or []
                raise ExitRevisionError(
                    (reviewed.get("reasons") or ["Revision is not available."])[0],
                    error_code=codes[0] if codes else "revision_blocked",
                    http_status=409,
                    review=reviewed,
                )
            proposal = reviewed["proposal"]
            if proposal.get("requires_explicit_approval") and not request.allow_cancel_replace:
                raise ExitRevisionError(
                    REASON_MESSAGES["cancel_replace_approval_required"],
                    error_code="cancel_replace_approval_required",
                    http_status=409,
                    review=reviewed,
                )

            capability = self.capability(getattr(context, "broker_name", None))

            def _operation() -> dict[str, Any]:
                if capability.mode == IN_PLACE:
                    result = self._modify_in_place(context, proposal)
                else:
                    result = self._cancel_and_replace(context, proposal)
                return {"results": [result]}

            executed = placement_guard.execute(
                user_id=user_id,
                idempotency_key=idempotency_key,
                request_hash_value=request_hash_value,
                context=guard_context,
                operation=_operation,
            )
            return self._with_replay(executed)

    # ------------------------------------------------------------------
    # State collection
    # ------------------------------------------------------------------
    def _collect(self, context: SessionContext, *, refresh: bool) -> ProtectionContext:
        now = self._now_fn()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)

        cache = getattr(context, "session_cache", None)
        warnings: list[str] = []
        holdings_reliable = True
        if cache is None:
            holdings_reliable = False
            warnings.append("Session cache is unavailable.")
        elif refresh and hasattr(cache, "refresh_holdings"):
            try:
                cache.refresh_holdings()
            except Exception as exc:  # noqa: BLE001 - broker surface
                holdings_reliable = False
                logger.warning("Revision: holdings refresh failed: %s", exc)
                warnings.append("Holdings could not be refreshed from the broker.")

        holdings: list[dict[str, Any]] = []
        if cache is not None and hasattr(cache, "get_holdings"):
            try:
                holdings = list(cache.get_holdings() or [])
            except Exception as exc:  # noqa: BLE001
                holdings_reliable = False
                logger.warning("Revision: holdings read failed: %s", exc)
                warnings.append("Holdings could not be read.")

        holdings_by_symbol: dict[str, dict[str, Any]] = {}
        for holding in holdings:
            if not isinstance(holding, dict):
                continue
            symbol = normalize_holding_symbol(
                holding.get("tradingsymbol") or holding.get("symbol")
            )
            if symbol:
                holdings_by_symbol[symbol] = holding

        broker = getattr(context, "broker", None)
        state = self._order_state.load_state(broker)
        if not state.gtt_state_reliable:
            warnings.append("The broker GTT list could not be read reliably.")
        if not state.orders_state_reliable:
            warnings.append("The broker order book could not be read reliably.")
        if state.errors:
            warnings.extend(str(error) for error in state.errors)

        sell_gtts = _active_sell_gtt_infos(state.gtts)
        symbols = sorted({info.symbol for info in sell_gtts if info.symbol})
        candles_by_symbol: dict[str, list[dict[str, Any]]] = {}
        if symbols:
            try:
                candles_by_symbol = (
                    self._ohlcv_loader(
                        symbols, days=self.config.candles_lookback_days
                    )
                    or {}
                )
            except Exception as exc:  # noqa: BLE001 - OHLCV store is best-effort
                logger.warning("Revision: OHLCV unavailable: %s", exc)
                warnings.append("OHLCV data could not be loaded.")

        cmp_manager = None
        if cache is not None and hasattr(cache, "get_cmp_manager"):
            try:
                cmp_manager = cache.get_cmp_manager()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Revision: CMP manager unavailable: %s", exc)

        return ProtectionContext(
            now=now,
            state=state,
            holdings_by_symbol=holdings_by_symbol,
            candles_by_symbol=candles_by_symbol,
            cmp_manager=cmp_manager,
            holdings_reliable=holdings_reliable,
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Row construction
    # ------------------------------------------------------------------
    def _build_rows(
        self, context: SessionContext, protection: ProtectionContext
    ) -> list[dict[str, Any]]:
        broker_name = getattr(context, "broker_name", None)
        capability = self.capability(broker_name)
        rows: list[dict[str, Any]] = []
        for info in _active_sell_gtt_infos(protection.state.gtts):
            rows.append(
                self._build_row(
                    context=context,
                    protection=protection,
                    info=info,
                    capability=capability,
                )
            )
        rows.sort(key=lambda row: (row["symbol"], str(row.get("gtt_id") or "")))
        return rows

    def _build_row(
        self,
        *,
        context: SessionContext,
        protection: ProtectionContext,
        info: GttInfo,
        capability: RevisionCapability,
    ) -> dict[str, Any]:
        now = protection.now
        holdings_reliable = protection.holdings_reliable
        holding = protection.holdings_by_symbol.get(info.symbol)
        unknown_codes: list[str] = []
        suggestion_codes: list[str] = []

        if not info.symbol:
            unknown_codes.append("holding_not_found")
        if holding is None:
            holdings_reliable = False
            unknown_codes.append("holding_not_found")
        if not protection.state.gtt_state_reliable:
            unknown_codes.append("gtt_state_unavailable")
        if not protection.state.orders_state_reliable:
            unknown_codes.append("order_state_unavailable")
        if not holdings_reliable:
            unknown_codes.append("holding_state_unavailable")

        holding_quantity = 0
        protected_quantity = info.quantity
        sellable_quantity: int | None = None
        if holding is not None:
            holding_quantity = max(
                int(holding.get("quantity") or 0) + int(holding.get("t1_quantity") or 0),
                0,
            )
            snapshot = self._order_state.snapshot(
                state=protection.state,
                holding=holding,
                broker_name=getattr(context, "broker_name", None),
            )
            protected_quantity = max(int(snapshot.reserved_sell_quantity or 0), 0)
            if snapshot.sellable_quantity_reliable:
                sellable_quantity = snapshot.sellable_quantity
            else:
                unknown_codes.append("sellable_quantity_unverified")
            if holding_quantity <= 0:
                unknown_codes.append("holding_quantity_mismatch")
            if protected_quantity < info.quantity:
                unknown_codes.append("holding_quantity_mismatch")
            if sellable_quantity is not None and info.quantity > sellable_quantity:
                suggestion_codes.append("holding_quantity_reduced")
        unprotected_quantity = max(holding_quantity - protected_quantity, 0)

        cmp_value, _source = self._resolve_cmp(
            holding, info.exchange, info.symbol, protection.cmp_manager
        )
        if cmp_value is None:
            unknown_codes.append("cmp_unavailable")

        candles = protection.candles_by_symbol.get(info.symbol.upper()) or []
        atr = None
        if not candles:
            suggestion_codes.append("ohlcv_unavailable")
        else:
            try:
                trend = self._evaluator.classify_trend(candles)
                atr = _to_float((trend.metrics or {}).get("atr"))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Revision: ATR calculation failed for %s: %s", info.symbol, exc)
            if atr is None:
                suggestion_codes.append("atr_unavailable")
            latest = _candle_date(candles[-1])
            if latest is None:
                suggestion_codes.append("ohlcv_stale")
            else:
                age_days = (now.date() - latest).days
                if age_days > max(int(self.config.revision_max_ohlcv_age_days), 0):
                    suggestion_codes.append("ohlcv_stale")

        suggested_trigger = None
        suggested_limit = None
        if info.trigger is None:
            suggestion_codes.append("trigger_unavailable")
        if cmp_value is not None and info.trigger is not None:
            calculation = self._evaluator.calculate_trigger(
                cmp=cmp_value,
                atr=atr,
                tick_size=capability.tick_size,
            )
            suggested_trigger = calculation.trigger
            if suggested_trigger is None:
                suggestion_codes.append("suggestion_unavailable")
            elif suggested_trigger <= info.trigger:
                suggestion_codes.append("trigger_not_above_current")
            else:
                improvement = _improvement_pct(info.trigger, suggested_trigger)
                if (
                    improvement is None
                    or improvement < float(self.config.minimum_trigger_improvement_pct)
                ):
                    suggestion_codes.append("below_minimum_improvement")
            if suggested_trigger is not None:
                suggested_limit = self._suggest_limit(
                    capability, info.order_price, suggested_trigger
                )

        last_revised_at = _parse_datetime(info.updated_at or info.created_at)
        if last_revised_at is None:
            suggestion_codes.append("revision_interval_unverified")
        else:
            minimum_days = max(int(self.config.minimum_revision_interval_days), 0)
            if now - last_revised_at < timedelta(days=minimum_days):
                suggestion_codes.append("revision_interval_not_elapsed")

        if not capability.supported:
            unknown_codes.append("broker_unsupported")
        if info.quantity <= 0:
            unknown_codes.append("invalid_quantity")

        suggestion_codes = self._dedupe(suggestion_codes)
        unknown_codes = self._dedupe(unknown_codes)
        revision_codes = self._dedupe(unknown_codes + suggestion_codes)
        revision_available = not revision_codes

        if unknown_codes:
            protection_status = STATUS_UNKNOWN
        elif revision_available:
            protection_status = REVISION_AVAILABLE
        elif unprotected_quantity > 0:
            protection_status = UNPROTECTED
        else:
            protection_status = PROTECTED

        current_gap = _trigger_gap_pct(cmp_value, info.trigger)
        suggested_gap = _trigger_gap_pct(cmp_value, suggested_trigger)
        first_code = revision_codes[0] if revision_codes else None
        reason = REASON_MESSAGES.get(first_code or "", None)

        return {
            "gtt_id": info.gtt_id,
            "symbol": info.symbol,
            "exchange": info.exchange,
            "broker": getattr(context, "broker_name", None),
            "quantity": info.quantity,
            "cmp": round(cmp_value, 2) if cmp_value is not None else None,
            "current_trigger": round(info.trigger, 2) if info.trigger is not None else None,
            "trigger_gap_pct": current_gap,
            "suggested_trigger": (
                round(suggested_trigger, 2) if suggested_trigger is not None else None
            ),
            "suggested_gap_pct": suggested_gap,
            "suggested_limit_price": (
                round(suggested_limit, 2) if suggested_limit is not None else None
            ),
            "improvement_pct": _improvement_pct(info.trigger, suggested_trigger),
            "atr": round(atr, 4) if atr is not None else None,
            "order_price": (
                round(info.order_price, 2) if info.order_price is not None else None
            ),
            "protection_status": protection_status,
            "protected_quantity": protected_quantity,
            "holding_quantity": holding_quantity,
            "unprotected_quantity": unprotected_quantity,
            "sellable_quantity": sellable_quantity,
            "revision_available": revision_available,
            "revision_mode": capability.mode,
            "revision_reason": reason,
            "revision_reason_code": first_code,
            "revision_reason_codes": revision_codes,
            "requires_explicit_approval": capability.requires_explicit_approval,
            "broker_status": info.status,
            "last_revised_at": _iso(last_revised_at),
            "created_at": _iso(_parse_datetime(info.created_at)),
            "updated_at": _iso(_parse_datetime(info.updated_at)),
        }

    # ------------------------------------------------------------------
    # Review and validation
    # ------------------------------------------------------------------
    def _review_from_context(
        self,
        context: SessionContext,
        protection: ProtectionContext,
        request: RevisionRequest,
    ) -> dict[str, Any]:
        capability = self.capability(getattr(context, "broker_name", None))
        gtt_id = str(request.gtt_id or "").strip()
        all_infos = _all_gtt_infos(protection.state.gtts)
        info = next((item for item in all_infos if item.gtt_id == gtt_id), None)
        if info is None:
            return self._blocked_review(
                context,
                request,
                capability,
                ["order_not_found"],
                info=None,
            )
        if info.transaction_type != "SELL":
            return self._blocked_review(
                context,
                request,
                capability,
                ["active_order_required"],
                info=info,
            )
        row = self._build_row(
            context=context,
            protection=protection,
            info=info,
            capability=capability,
        )
        if not info.is_active:
            return self._blocked_review(
                context,
                request,
                capability,
                ["order_not_active"],
                info=info,
                row=row,
            )

        proposal, codes = self._validate_proposal(context, row, capability, request)
        status = READY
        if capability.mode == NO_REVISION:
            status = UNSUPPORTED
        elif any(code in {
            "gtt_state_unavailable",
            "order_state_unavailable",
            "holding_state_unavailable",
            "holding_not_found",
            "holding_quantity_mismatch",
            "sellable_quantity_unverified",
            "cmp_unavailable",
            "trigger_unavailable",
            "invalid_quantity",
        } for code in codes):
            status = STATUS_UNKNOWN
        elif codes:
            status = BLOCKED
        reasons = [REASON_MESSAGES.get(code, code) for code in codes]
        return {
            "status": status,
            "proposal": proposal,
            "reasons": reasons,
            "reason_codes": codes,
        }

    def _blocked_review(
        self,
        context: SessionContext,
        request: RevisionRequest,
        capability: RevisionCapability,
        codes: list[str],
        *,
        info: GttInfo | None,
        row: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        proposal = self._empty_proposal(context, capability, request, info, row)
        status = UNSUPPORTED if capability.mode == NO_REVISION else BLOCKED
        return {
            "status": status,
            "proposal": proposal,
            "reasons": [REASON_MESSAGES.get(code, code) for code in codes],
            "reason_codes": codes,
        }

    def _empty_proposal(
        self,
        context: SessionContext,
        capability: RevisionCapability,
        request: RevisionRequest,
        info: GttInfo | None,
        row: dict[str, Any] | None,
    ) -> dict[str, Any]:
        row = row or {}
        current_trigger = row.get("current_trigger")
        if current_trigger is None and info is not None and info.trigger is not None:
            current_trigger = round(info.trigger, 2)
        current_limit = row.get("order_price")
        if current_limit is None and info is not None and info.order_price is not None:
            current_limit = round(info.order_price, 2)
        cmp_value = row.get("cmp")
        proposed = request.proposed_trigger
        if proposed is None:
            proposed = row.get("suggested_trigger")
        if proposed is None and info is not None and info.trigger is not None:
            proposed = info.trigger
        proposed_limit = request.proposed_limit_price
        if proposed_limit is None:
            proposed_limit = row.get("suggested_limit_price")
        return {
            "gtt_id": request.gtt_id,
            "symbol": row.get("symbol") or (info.symbol if info else ""),
            "exchange": row.get("exchange") or (info.exchange if info else None),
            "broker": getattr(context, "broker_name", None),
            "quantity": row.get("quantity") or (info.quantity if info else 0),
            "cmp": cmp_value,
            "current_trigger": current_trigger,
            "current_limit_price": current_limit,
            "proposed_trigger": round(proposed, 2) if proposed is not None else None,
            "proposed_limit_price": (
                round(proposed_limit, 2) if proposed_limit is not None else None
            ),
            "suggested_trigger": row.get("suggested_trigger"),
            "atr": row.get("atr"),
            "current_gap_pct": row.get("trigger_gap_pct"),
            "proposed_gap_pct": _trigger_gap_pct(cmp_value, proposed),
            "improvement_pct": _improvement_pct(current_trigger, proposed),
            "tick_size": capability.tick_size,
            "revision_mode": capability.mode,
            "requires_explicit_approval": capability.requires_explicit_approval,
            "last_revised_at": row.get("last_revised_at"),
            "holding_quantity": row.get("holding_quantity", 0),
            "sellable_quantity": row.get("sellable_quantity"),
            "protected_quantity": row.get("protected_quantity", 0),
            "unprotected_quantity": row.get("unprotected_quantity", 0),
            "protection_status": row.get("protection_status", STATUS_UNKNOWN),
        }

    def _validate_proposal(
        self,
        context: SessionContext,
        row: dict[str, Any],
        capability: RevisionCapability,
        request: RevisionRequest,
    ) -> tuple[dict[str, Any], list[str]]:
        codes: list[str] = []
        base_codes = [
            code
            for code in row.get("revision_reason_codes", [])
            if code not in SUGGESTION_ONLY_CODES
        ]
        if base_codes:
            codes.extend(base_codes)

        current_trigger = row.get("current_trigger")
        cmp_value = row.get("cmp")
        quantity = int(row.get("quantity") or 0)
        manual = request.proposed_trigger is not None
        proposed = request.proposed_trigger
        if proposed is None:
            proposed = row.get("suggested_trigger")
        if proposed is None:
            if not manual:
                payload = self._empty_proposal(
                    context, capability, request, None, row
                )
                return payload, self._dedupe(codes + ["proposed_trigger_required"])
            codes.append("proposed_trigger_required")

        proposed_limit = request.proposed_limit_price
        if proposed_limit is None:
            proposed_limit = row.get("suggested_limit_price")
        if capability.supports_limit and proposed_limit is None and proposed is not None:
            current_limit = row.get("order_price")
            proposed_limit = self._suggest_limit(
                capability,
                current_limit,
                float(proposed),
            )

        if not manual:
            codes.extend(
                code
                for code in row.get("revision_reason_codes", [])
                if code in SUGGESTION_ONLY_CODES
            )

        if current_trigger is None or proposed is None:
            codes.append("trigger_unavailable")
        else:
            if float(proposed) <= float(current_trigger):
                codes.append("proposed_trigger_not_above_current")
            if cmp_value is None or float(proposed) >= float(cmp_value):
                codes.append("proposed_trigger_not_below_cmp")
            if not _is_tick_aligned(float(proposed), capability.tick_size):
                codes.append("invalid_tick_size")

        if quantity <= 0:
            codes.append("invalid_quantity")
        sellable_quantity = row.get("sellable_quantity")
        if sellable_quantity is not None and quantity > int(sellable_quantity):
            codes.append("holding_quantity_reduced")

        if not capability.supported:
            codes.append("broker_unsupported")
        if capability.supports_limit:
            if proposed_limit is None:
                codes.append("invalid_limit_price")
            else:
                if float(proposed_limit) <= 0:
                    codes.append("invalid_limit_price")
                if proposed is not None and float(proposed_limit) > float(proposed):
                    codes.append("limit_above_trigger")
                if not _is_tick_aligned(float(proposed_limit), capability.tick_size):
                    codes.append("invalid_tick_size")
        else:
            if request.proposed_limit_price is not None:
                codes.append("unsupported_limit_price")
            proposed_limit = None

        codes = self._dedupe(codes)
        payload = {
            "gtt_id": row.get("gtt_id") or request.gtt_id,
            "symbol": row.get("symbol"),
            "exchange": row.get("exchange"),
            "broker": getattr(context, "broker_name", None),
            "quantity": quantity,
            "cmp": cmp_value,
            "current_trigger": current_trigger,
            "current_limit_price": row.get("order_price"),
            "proposed_trigger": round(float(proposed), 2) if proposed is not None else None,
            "proposed_limit_price": (
                round(float(proposed_limit), 2) if proposed_limit is not None else None
            ),
            "suggested_trigger": row.get("suggested_trigger"),
            "atr": row.get("atr"),
            "current_gap_pct": row.get("trigger_gap_pct"),
            "proposed_gap_pct": _trigger_gap_pct(
                cmp_value, float(proposed) if proposed is not None else None
            ),
            "improvement_pct": _improvement_pct(
                current_trigger, float(proposed) if proposed is not None else None
            ),
            "tick_size": capability.tick_size,
            "revision_mode": capability.mode,
            "requires_explicit_approval": capability.requires_explicit_approval,
            "last_revised_at": row.get("last_revised_at"),
            "holding_quantity": row.get("holding_quantity", 0),
            "sellable_quantity": row.get("sellable_quantity"),
            "protected_quantity": row.get("protected_quantity", 0),
            "unprotected_quantity": row.get("unprotected_quantity", 0),
            "protection_status": row.get("protection_status", STATUS_UNKNOWN),
        }
        return payload, codes

    # ------------------------------------------------------------------
    # Broker execution
    # ------------------------------------------------------------------
    def _modify_in_place(
        self, context: SessionContext, proposal: dict[str, Any]
    ) -> dict[str, Any]:
        broker = getattr(context, "broker", None)
        result = self._base_result(context, proposal)
        result["revision_mode"] = IN_PLACE
        gtt_id = str(proposal.get("gtt_id") or "")
        info = self._find_gtt_info(context, gtt_id)
        if info is None:
            result.update(
                status=FAILED,
                protection_status=STATUS_UNKNOWN,
                message="The SELL GTT could not be found before modification. No broker write was attempted.",
            )
            return result
        modify = getattr(broker, "modify_gtt", None) if broker is not None else None
        if not callable(modify):
            result.update(
                status=UNSUPPORTED,
                message="In-place GTT modification is not available for this broker.",
            )
            return result

        payload = {
            "trigger_id": gtt_id,
            "tradingsymbol": info.symbol,
            "exchange": info.exchange,
            "trigger_values": [float(proposal["proposed_trigger"])],
            "last_price": float(proposal["cmp"]),
            "orders": [
                {
                    "transaction_type": "SELL",
                    "quantity": int(proposal["quantity"]),
                    "order_type": info.order_type or "LIMIT",
                    "product": info.product or "CNC",
                    "price": float(proposal["proposed_limit_price"]),
                }
            ],
        }
        try:
            response = modify(payload)
        except Exception as exc:  # noqa: BLE001 - broker surface
            classification = classify_broker_error(exc)
            if classification == "Uncertain":
                result.update(
                    status=UNCERTAIN,
                    broker_status="UNCERTAIN",
                    protection_status=STATUS_UNKNOWN,
                    protection_lost=False,
                    message=(
                        "The broker returned an uncertain modification response. "
                        "The trigger may or may not have changed. Verify the GTT in "
                        "the broker app. No automatic retry will be performed."
                    ),
                )
            else:
                result.update(
                    status=FAILED,
                    broker_status="FAILED",
                    protection_status=proposal.get("protection_status", STATUS_UNKNOWN),
                    protection_lost=False,
                    message=(
                        "The broker rejected the trigger modification. The existing "
                        "SELL GTT should remain unchanged."
                    ),
                )
            logger.warning("In-place GTT revision %s for %s: %s", result["status"], info.symbol, exc)
            return result

        result["broker_status"] = _response_status(response) or "accepted"
        verification = self._verify_gtt(
            context,
            expected_gtt_id=gtt_id,
            replacement_gtt_id=None,
            expected_trigger=float(proposal["proposed_trigger"]),
            expected_quantity=int(proposal["quantity"]),
            expected_symbol=info.symbol,
            expected_exchange=info.exchange,
        )
        if verification.verified:
            result.update(
                status=SUCCESS,
                broker_order_id=verification.gtt_id or gtt_id,
                confirmed_trigger=verification.trigger,
                confirmed_quantity=verification.quantity,
                protection_status=PROTECTED,
                protection_lost=False,
                message="SELL GTT trigger revised in place and verified against broker state.",
            )
        elif verification.reason == "not_found":
            result.update(
                status=UNCERTAIN,
                protection_status=UNPROTECTED,
                protection_lost=True,
                message=(
                    "The broker accepted the modification but the GTT is no longer "
                    "visible in the broker GTT list. Protection may have been lost. "
                    "Verify immediately and place a new SELL GTT if needed. No retry "
                    "will be attempted automatically."
                ),
            )
        else:
            result.update(
                status=UNCERTAIN,
                confirmed_trigger=verification.trigger,
                confirmed_quantity=verification.quantity,
                protection_status=STATUS_UNKNOWN,
                protection_lost=False,
                message=(
                    "The broker accepted the modification but the new trigger could "
                    "not be verified yet. Verify the GTT in the broker app. No retry "
                    "will be attempted automatically."
                ),
            )
        return result

    def _cancel_and_replace(
        self, context: SessionContext, proposal: dict[str, Any]
    ) -> dict[str, Any]:
        broker = getattr(context, "broker", None)
        result = self._base_result(context, proposal)
        result["revision_mode"] = CANCEL_REPLACE
        gtt_id = str(proposal.get("gtt_id") or "")
        info = self._find_gtt_info(context, gtt_id)
        if info is None:
            result.update(
                status=FAILED,
                protection_status=STATUS_UNKNOWN,
                message="The SELL GTT could not be found before replacement. No broker write was attempted.",
            )
            return result
        if broker is None:
            result.update(
                status=FAILED,
                protection_status=STATUS_UNKNOWN,
                message="Broker session is unavailable.",
            )
            return result

        cancel = getattr(broker, "cancel_gtt", None)
        if not callable(cancel):
            result.update(
                status=UNSUPPORTED,
                message="GTT cancellation is not available for this broker.",
            )
            return result
        try:
            cancel(gtt_id)
            result["cancellation_status"] = SUCCESS
            result["cancelled_gtt_id"] = gtt_id
        except Exception as exc:  # noqa: BLE001
            classification = classify_broker_error(exc)
            if classification == "Uncertain":
                result.update(
                    status=UNCERTAIN,
                    cancellation_status="UNCERTAIN",
                    broker_status="UNCERTAIN",
                    protection_status=STATUS_UNKNOWN,
                    protection_lost=False,
                    message=(
                        "The cancellation outcome is uncertain. No replacement was "
                        "placed. Verify the old GTT in the broker app immediately. "
                        "No automatic retry will be performed."
                    ),
                )
            else:
                result.update(
                    status=FAILED,
                    cancellation_status=FAILED,
                    broker_status="FAILED",
                    protection_status=proposal.get("protection_status", STATUS_UNKNOWN),
                    protection_lost=False,
                    message=(
                        "The existing SELL GTT could not be cancelled. The old order "
                        "should remain active; no replacement was placed."
                    ),
                )
            logger.warning("Cancel-and-replace cancellation %s for %s: %s", result["status"], info.symbol, exc)
            return result

        place = getattr(broker, "place_gtt", None)
        if not callable(place):
            result.update(
                status=FAILED,
                replacement_status=FAILED,
                protection_status=UNPROTECTED,
                protection_lost=True,
                message=(
                    "The old SELL GTT was cancelled but GTT placement is not available "
                    "for this broker. The holding is currently unprotected."
                ),
            )
            return result

        try:
            response = self._place_replacement(broker, info, proposal)
            result["replacement_status"] = SUCCESS
            replacement_id = _extract_broker_order_id(response)
            result["replacement_gtt_id"] = replacement_id
            result["broker_order_id"] = replacement_id or gtt_id
            result["broker_status"] = _response_status(response) or "accepted"
        except Exception as exc:  # noqa: BLE001
            classification = classify_broker_error(exc)
            if classification == "Uncertain":
                result.update(
                    status=UNCERTAIN,
                    replacement_status="UNCERTAIN",
                    broker_status="UNCERTAIN",
                    protection_status=STATUS_UNKNOWN,
                    protection_lost=False,
                    message=(
                        "The old SELL GTT was cancelled and the replacement returned an "
                        "uncertain response. Verify the new GTT immediately. If it was "
                        "not created, the holding is unprotected. No automatic retry "
                        "will be performed."
                    ),
                )
            else:
                result.update(
                    status=FAILED,
                    replacement_status=FAILED,
                    broker_status="FAILED",
                    protection_status=UNPROTECTED,
                    protection_lost=True,
                    message=(
                        "The old SELL GTT was cancelled but the replacement was rejected. "
                        "The holding is currently unprotected. Place a new SELL GTT "
                        "manually after verifying the broker state."
                    ),
                )
            logger.warning("Cancel-and-replace placement %s for %s: %s", result["status"], info.symbol, exc)
            return result

        verification = self._verify_gtt(
            context,
            expected_gtt_id=gtt_id,
            replacement_gtt_id=result.get("replacement_gtt_id"),
            expected_trigger=float(proposal["proposed_trigger"]),
            expected_quantity=int(proposal["quantity"]),
            expected_symbol=info.symbol,
            expected_exchange=info.exchange,
        )
        if verification.verified:
            result.update(
                status=SUCCESS,
                broker_order_id=verification.gtt_id or result.get("broker_order_id"),
                replacement_gtt_id=verification.gtt_id or result.get("replacement_gtt_id"),
                confirmed_trigger=verification.trigger,
                confirmed_quantity=verification.quantity,
                protection_status=PROTECTED,
                protection_lost=False,
                message="SELL GTT replaced and verified against broker state.",
            )
        else:
            result.update(
                status=UNCERTAIN,
                confirmed_trigger=verification.trigger,
                confirmed_quantity=verification.quantity,
                protection_status=UNPROTECTED,
                protection_lost=True,
                message=(
                    "The old SELL GTT was cancelled but the replacement could not be "
                    "verified in broker state. Protection may be lost. Verify "
                    "immediately and place a new SELL GTT if needed. No automatic retry "
                    "will be performed."
                ),
            )
        return result

    def _place_replacement(
        self,
        broker: Any,
        info: GttInfo,
        proposal: dict[str, Any],
    ) -> Any:
        trigger = float(proposal["proposed_trigger"])
        quantity = int(proposal["quantity"])
        broker_name = str(getattr(broker, "broker_name", "") or "").strip().lower()
        if broker_name == "upstox" and info.instrument_token:
            return broker.place_gtt(
                instrument_token=info.instrument_token,
                transaction_type="SELL",
                quantity=quantity,
                trigger_price=trigger,
            )
        order_payload = {
            "transaction_type": "SELL",
            "quantity": quantity,
            "order_type": info.order_type or "LIMIT",
            "product": info.product or "CNC",
        }
        limit_price = proposal.get("proposed_limit_price")
        if limit_price is not None:
            order_payload["price"] = float(limit_price)
        return broker.place_gtt(
            trigger_type=getattr(broker, "GTT_TYPE_SINGLE", "single"),
            tradingsymbol=info.symbol,
            exchange=info.exchange,
            trigger_values=[trigger],
            last_price=float(proposal["cmp"]),
            orders=[order_payload],
        )

    # ------------------------------------------------------------------
    # Verification / helpers
    # ------------------------------------------------------------------
    def _verify_gtt(
        self,
        context: SessionContext,
        *,
        expected_gtt_id: str,
        replacement_gtt_id: str | None,
        expected_trigger: float,
        expected_quantity: int,
        expected_symbol: str | None = None,
        expected_exchange: str | None = None,
    ) -> GttVerification:
        state = self._order_state.load_state(getattr(context, "broker", None))
        if not state.gtt_state_reliable:
            return GttVerification(False, "gtt_state_unavailable")
        infos = _active_sell_gtt_infos(state.gtts)
        info: GttInfo | None = None
        if replacement_gtt_id:
            info = next((item for item in infos if item.gtt_id == replacement_gtt_id), None)
        if info is None and expected_gtt_id:
            info = next((item for item in infos if item.gtt_id == expected_gtt_id), None)
        if info is None:
            # Some brokers return the replacement under a different id. Match on
            # symbol, exchange, quantity and trigger only as a last resort.
            normalized_symbol = str(expected_symbol or "").strip().upper()
            normalized_exchange = str(expected_exchange or "").strip().upper()
            info = next(
                (
                    item
                    for item in infos
                    if item.trigger is not None
                    and item.quantity == expected_quantity
                    and abs(item.trigger - expected_trigger) <= 0.011
                    and (not normalized_symbol or item.symbol == normalized_symbol)
                    and (
                        not normalized_exchange
                        or not item.exchange
                        or item.exchange == normalized_exchange
                    )
                ),
                None,
            )
        if info is None:
            return GttVerification(False, "not_found")
        if info.quantity != expected_quantity:
            return GttVerification(
                False,
                "quantity_mismatch",
                trigger=info.trigger,
                quantity=info.quantity,
                gtt_id=info.gtt_id,
            )
        if info.trigger is None or abs(info.trigger - expected_trigger) > 0.011:
            return GttVerification(
                False,
                "trigger_mismatch",
                trigger=info.trigger,
                quantity=info.quantity,
                gtt_id=info.gtt_id,
            )
        return GttVerification(
            True,
            None,
            trigger=info.trigger,
            quantity=info.quantity,
            gtt_id=info.gtt_id,
        )

    def _find_gtt_info(self, context: SessionContext, gtt_id: str) -> GttInfo | None:
        state = self._order_state.load_state(getattr(context, "broker", None))
        if not state.gtt_state_reliable:
            return None
        return next(
            (
                item
                for item in _active_sell_gtt_infos(state.gtts)
                if item.gtt_id == gtt_id
            ),
            None,
        )

    def _resolve_cmp(
        self,
        holding: dict[str, Any] | None,
        exchange: str,
        symbol: str,
        cmp_manager: Any,
    ) -> tuple[float | None, str | None]:
        if holding:
            last_price = _to_float(holding.get("last_price"))
            if last_price is not None and last_price > 0:
                return last_price, "holding"
        if cmp_manager is not None and hasattr(cmp_manager, "get_cmp"):
            try:
                value = _to_float(cmp_manager.get_cmp(exchange, symbol))
                if value is not None and value > 0:
                    return value, "cmp_manager"
            except Exception as exc:  # noqa: BLE001
                logger.warning("Revision: CMP lookup failed for %s: %s", symbol, exc)
        return None, None

    def _suggest_limit(
        self,
        capability: RevisionCapability,
        current_limit: float | None,
        suggested_trigger: float,
    ) -> float | None:
        if not capability.supports_limit:
            return None
        limit = suggested_trigger
        if current_limit is not None and current_limit > 0:
            # Preserve an existing lower limit; never raise it implicitly.
            limit = min(limit, current_limit)
        return _round_down_to_tick(limit, capability.tick_size)

    def _base_result(
        self, context: SessionContext, proposal: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "status": FAILED,
            "symbol": proposal.get("symbol") or "",
            "exchange": proposal.get("exchange"),
            "broker": getattr(context, "broker_name", None),
            "gtt_id": proposal.get("gtt_id"),
            "quantity": proposal.get("quantity") or 0,
            "cmp": proposal.get("cmp"),
            "previous_trigger": proposal.get("current_trigger"),
            "requested_trigger": proposal.get("proposed_trigger"),
            "confirmed_trigger": None,
            "confirmed_quantity": None,
            "previous_limit_price": proposal.get("current_limit_price"),
            "requested_limit_price": proposal.get("proposed_limit_price"),
            "suggested_trigger": proposal.get("suggested_trigger"),
            "atr": proposal.get("atr"),
            "revision_mode": proposal.get("revision_mode") or NO_REVISION,
            "broker_order_id": proposal.get("gtt_id"),
            "broker_status": None,
            "protection_status": proposal.get("protection_status") or STATUS_UNKNOWN,
            "protection_lost": False,
            "cancellation_status": None,
            "replacement_status": None,
            "cancelled_gtt_id": None,
            "replacement_gtt_id": None,
            "message": "",
        }

    @staticmethod
    def _dedupe(values: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for value in values:
            if value and value not in seen:
                seen.add(value)
                out.append(value)
        return out

    def _with_replay(self, executed: dict[str, Any]) -> dict[str, Any]:
        results = executed.get("results") or []
        if not results:
            return {
                "status": FAILED,
                "message": "The revision operation did not return a result.",
                "replayed": bool(executed.get("replayed")),
                "placement_status": executed.get("placement_status"),
            }
        result = dict(results[0])
        result["replayed"] = bool(executed.get("replayed"))
        result["placement_status"] = executed.get("placement_status")
        return result

    # ------------------------------------------------------------------
    # Concurrency guard
    # ------------------------------------------------------------------
    _locks_guard = threading.Lock()
    _locks: dict[tuple[int, str, str], threading.Lock] = {}

    @classmethod
    @contextmanager
    def _serialize(cls, key: tuple[int, str, str]) -> Iterator[None]:
        with cls._locks_guard:
            lock = cls._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                cls._locks[key] = lock
        if not lock.acquire(blocking=False):
            raise ExitRevisionError(
                "Another revision for this SELL GTT is already in progress. "
                "Wait for it to finish before retrying.",
                error_code="revision_in_progress",
                http_status=409,
            )
        try:
            yield
        finally:
            lock.release()
