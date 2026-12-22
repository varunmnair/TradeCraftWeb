"""Server-side SELL GTT placement for Swing Exit Candidates (Phase 3).

This service validates the selected exit candidate against the latest persisted
result, revalidates live broker/session state, enforces sellable quantity and
order-conflict checks, then places a protective SELL GTT through the existing
idempotent placement guard.

It never places orders during candidate generation and never auto-retries an
uncertain broker response.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from core.exit_candidates import ExitAction, ExitTradingType
from core.runtime.session_registry import SessionContext
from core.services.exit_order_state import ExitOrderStateService, normalize_holding_symbol
from core.services.placement_guard import PlacementGuardService, classify_broker_error

logger = logging.getLogger(__name__)


class ExitSellPlacementError(Exception):
    def __init__(
        self, message: str, *, error_code: str = "invalid_exit_order", http_status: int = 400
    ):
        super().__init__(message)
        self.error_code = error_code
        self.http_status = http_status


@dataclass
class SellOrderRequest:
    candidate_id: str
    quantity: int
    trigger_price: float
    limit_price: float | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _broker_name(context: SessionContext) -> str:
    return str(getattr(context, "broker_name", "") or "").strip().lower()


def _extract_broker_order_id(response: Any) -> str | None:
    if response is None:
        return None
    if isinstance(response, (str, int)):
        text = str(response).strip()
        return text or None
    if isinstance(response, dict):
        for key in ("trigger_id", "gtt_order_id", "gtt_id", "id", "order_id", "data"):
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


class ExitSellPlacementService:
    def __init__(self, *, order_state_service: ExitOrderStateService | None = None):
        self._order_state = order_state_service or ExitOrderStateService()

    def place_sell_gtt_orders(
        self,
        *,
        context: SessionContext,
        latest_result: dict[str, Any],
        orders: list[SellOrderRequest],
        evaluated_at: str,
        placement_guard: PlacementGuardService,
        user_id: int,
        idempotency_key: str,
        request_hash_value: str,
        guard_context: dict[str, Any],
    ) -> dict[str, Any]:
        if not orders:
            raise ExitSellPlacementError(
                "No SELL orders were selected.", error_code="invalid_exit_order"
            )
        if str(latest_result.get("trading_type") or "").upper() != ExitTradingType.SWING.value:
            raise ExitSellPlacementError(
                "Only SWING exit candidates can be placed in Phase 3.",
                error_code="unsupported_trading_type",
            )
        if str(latest_result.get("status") or "").upper() == "NOT_EVALUATED":
            raise ExitSellPlacementError(
                "Exit candidates are not evaluated. Generate SWING exit candidates first.",
                error_code="stale_exit_candidate",
            )
        result_evaluated_at = str(latest_result.get("evaluated_at") or "")
        if not evaluated_at or evaluated_at != result_evaluated_at:
            raise ExitSellPlacementError(
                "Exit candidates are stale or were regenerated. Review the latest candidates before placing SELL orders.",
                error_code="stale_exit_candidate",
                http_status=409,
            )

        context_connection_id = getattr(context, "trading_broker_connection_id", None)
        result_connection_id = latest_result.get("broker_connection_id")
        if (
            context_connection_id is not None
            and result_connection_id is not None
            and int(result_connection_id) != int(context_connection_id)
        ):
            raise ExitSellPlacementError(
                "Exit candidates belong to a different broker connection. Review the current session's candidates.",
                error_code="broker_scope_mismatch",
                http_status=409,
            )
        result_session_id = str(latest_result.get("session_id") or "")
        if result_session_id and result_session_id != str(getattr(context, "session_id", "")):
            raise ExitSellPlacementError(
                "Exit candidates belong to a different trading session. Review the current session's candidates.",
                error_code="stale_exit_candidate",
                http_status=409,
            )
        result_broker = str(latest_result.get("broker") or "").strip().lower()
        if result_broker and result_broker != _broker_name(context):
            raise ExitSellPlacementError(
                "Exit candidates belong to a different broker. Review the current session's candidates.",
                error_code="broker_scope_mismatch",
                http_status=409,
            )

        candidates = latest_result.get("candidates") or []
        by_id = {str(c.get("candidate_id") or ""): c for c in candidates if isinstance(c, dict)}
        seen: set[str] = set()
        selected: list[tuple[SellOrderRequest, dict[str, Any]]] = []
        for req in orders:
            cid = str(req.candidate_id or "").strip()
            if not cid:
                raise ExitSellPlacementError(
                    "Candidate identifier is required.", error_code="invalid_exit_order"
                )
            if cid in seen:
                raise ExitSellPlacementError(
                    "Duplicate candidate selection detected. Review the selected orders and try again.",
                    error_code="duplicate_exit_candidate",
                    http_status=409,
                )
            seen.add(cid)
            candidate = by_id.get(cid)
            if candidate is None:
                raise ExitSellPlacementError(
                    "Selected candidate was not found in the latest exit result.",
                    error_code="stale_exit_candidate",
                    http_status=409,
                )
            selected.append((req, candidate))

        replayed = placement_guard.replay_if_completed(
            user_id=user_id,
            idempotency_key=idempotency_key,
            request_hash_value=request_hash_value,
        )
        if replayed is not None:
            replayed.setdefault("evaluated_at", result_evaluated_at)
            return replayed

        if placement_guard.has_unresolved_placement(
            user_id=user_id,
            session_id=str(getattr(context, "session_id", "")),
            broker_connection_id=getattr(context, "trading_broker_connection_id", None),
        ):
            raise ExitSellPlacementError(
                "A previous SELL GTT placement is still in progress or returned an uncertain "
                "broker response. Verify it in the broker app and start a new broker session "
                "before placing again. No automatic retry is allowed.",
                error_code="uncertain_placement_requires_reconciliation",
                http_status=409,
            )

        # Revalidate and build broker payloads before claiming the placement key.
        prepared = self._prepare_orders(
            context=context,
            selected=selected,
            latest_evaluated_at=result_evaluated_at,
        )

        def _operation() -> dict[str, Any]:
            results = []
            for item in prepared:
                results.append(self._place_one(context=context, item=item))
            return {
                "results": results,
                "evaluated_at": result_evaluated_at,
                "placed_at": _now_iso(),
            }

        return placement_guard.execute(
            user_id=user_id,
            idempotency_key=idempotency_key,
            request_hash_value=request_hash_value,
            context=guard_context,
            operation=_operation,
        )

    def _prepare_orders(
        self,
        *,
        context: SessionContext,
        selected: list[tuple[SellOrderRequest, dict[str, Any]]],
        latest_evaluated_at: str,
    ) -> list[dict[str, Any]]:
        broker_name = _broker_name(context)
        if broker_name not in {"zerodha", "upstox"}:
            raise ExitSellPlacementError(
                f"SELL GTT placement is not supported for broker '{broker_name or 'unknown'}'.",
                error_code="unsupported_broker_operation",
                http_status=409,
            )

        # Refresh live holdings/GTT state before validating sellable quantity.
        cache = getattr(context, "session_cache", None)
        if cache is not None:
            try:
                if hasattr(cache, "refresh_holdings"):
                    cache.refresh_holdings()
            except Exception as exc:  # noqa: BLE001
                raise ExitSellPlacementError(
                    "Unable to refresh holdings before SELL placement. Please retry after reconnecting.",
                    error_code="sell_state_unavailable",
                    http_status=409,
                ) from exc
            try:
                if hasattr(cache, "refresh_gtt_cache"):
                    cache.refresh_gtt_cache()
            except Exception as exc:  # noqa: BLE001
                raise ExitSellPlacementError(
                    "Unable to refresh GTT state before SELL placement. Please retry.",
                    error_code="sell_state_unavailable",
                    http_status=409,
                ) from exc

        holdings = []
        if cache is not None and hasattr(cache, "get_holdings"):
            try:
                holdings = cache.get_holdings() or []
            except Exception as exc:  # noqa: BLE001
                raise ExitSellPlacementError(
                    "Unable to load holdings for SELL placement validation.",
                    error_code="sell_state_unavailable",
                    http_status=409,
                ) from exc
        holdings_by_symbol = {
            normalize_holding_symbol(h.get("tradingsymbol") or h.get("symbol")): h
            for h in holdings
            if isinstance(h, dict)
        }

        broker = getattr(context, "broker", None)
        state = self._order_state.load_state(broker)
        if not state.gtt_state_reliable or not state.orders_state_reliable:
            raise ExitSellPlacementError(
                "Existing SELL order state could not be verified. SELL placement was blocked for safety.",
                error_code="sell_order_state_unavailable",
                http_status=409,
            )

        cmp_manager = None
        if cache is not None and hasattr(cache, "get_cmp_manager"):
            cmp_manager = cache.get_cmp_manager()

        prepared: list[dict[str, Any]] = []
        used_available: dict[str, int] = {}

        for req, candidate in selected:
            self._validate_candidate(candidate)
            candidate_connection_id = candidate.get("broker_connection_id")
            context_connection_id = getattr(context, "trading_broker_connection_id", None)
            if (
                candidate_connection_id is not None
                and context_connection_id is not None
                and int(candidate_connection_id) != int(context_connection_id)
            ):
                raise ExitSellPlacementError(
                    "Selected candidate belongs to a different broker connection.",
                    error_code="broker_scope_mismatch",
                    http_status=409,
                )
            candidate_evaluated_at = str(candidate.get("evaluated_at") or "")
            if candidate_evaluated_at and candidate_evaluated_at != latest_evaluated_at:
                raise ExitSellPlacementError(
                    "Selected candidate is stale. Review the latest exit candidates before placing SELL orders.",
                    error_code="stale_exit_candidate",
                    http_status=409,
                )
            symbol = str(candidate.get("symbol") or "").strip().upper()
            exchange = str(candidate.get("exchange") or "NSE").strip().upper() or "NSE"
            norm = normalize_holding_symbol(symbol)
            holding = holdings_by_symbol.get(norm)
            if holding is None:
                raise ExitSellPlacementError(
                    f"{symbol}: holding is no longer available for this broker account.",
                    error_code="holding_not_found",
                    http_status=409,
                )

            snapshot = self._order_state.snapshot(
                state=state, holding=holding, broker_name=broker_name
            )
            if not snapshot.sellable_quantity_reliable or snapshot.sellable_quantity is None:
                raise ExitSellPlacementError(
                    f"{symbol}: confirmed sellable quantity could not be verified.",
                    error_code="sell_quantity_unverified",
                    http_status=409,
                )
            if not snapshot.order_state_reliable:
                raise ExitSellPlacementError(
                    f"{symbol}: existing SELL order state could not be verified.",
                    error_code="sell_order_state_unavailable",
                    http_status=409,
                )

            available = max(
                int(snapshot.sellable_quantity)
                - int(snapshot.reserved_sell_quantity)
                - used_available.get(norm, 0),
                0,
            )
            if snapshot.reserved_sell_quantity > 0:
                details = snapshot.details or {}
                gtt_reserved = int(details.get("reserved_by_gtt") or 0)
                regular_reserved = int(details.get("reserved_by_regular_orders") or 0)
                if gtt_reserved > 0:
                    raise ExitSellPlacementError(
                        f"{symbol}: an active SELL GTT already exists for this symbol. Cancel or reconcile it before placing another SELL GTT.",
                        error_code="existing_sell_gtt_conflict",
                        http_status=409,
                    )
                if regular_reserved > 0:
                    raise ExitSellPlacementError(
                        f"{symbol}: an existing open SELL order already reserves quantity. Reconcile it before placing a SELL GTT.",
                        error_code="existing_sell_order_conflict",
                        http_status=409,
                    )
                raise ExitSellPlacementError(
                    f"{symbol}: existing SELL commitments were detected. SELL placement was blocked for safety.",
                    error_code="existing_sell_order_conflict",
                    http_status=409,
                )
            if available <= 0:
                raise ExitSellPlacementError(
                    f"{symbol}: no confirmed sellable quantity is currently available.",
                    error_code="sell_quantity_unavailable",
                    http_status=409,
                )

            qty = int(req.quantity)
            if qty <= 0:
                raise ExitSellPlacementError(
                    f"{symbol}: quantity must be greater than zero.", error_code="invalid_quantity"
                )
            if qty > available:
                raise ExitSellPlacementError(
                    f"{symbol}: quantity {qty} exceeds confirmed sellable quantity {available}.",
                    error_code="quantity_exceeds_sellable",
                    http_status=409,
                )

            cmp_value = self._resolve_cmp(cmp_manager, exchange, symbol, candidate)
            if cmp_value is None or cmp_value <= 0:
                raise ExitSellPlacementError(
                    f"{symbol}: current market price is unavailable. SELL placement was blocked.",
                    error_code="cmp_unavailable",
                    http_status=409,
                )

            trigger = float(req.trigger_price)
            if trigger <= 0:
                raise ExitSellPlacementError(
                    f"{symbol}: trigger price must be greater than zero.",
                    error_code="invalid_trigger",
                )
            if trigger >= cmp_value:
                raise ExitSellPlacementError(
                    f"{symbol}: trigger price must be below current market price for a protective SELL GTT.",
                    error_code="invalid_trigger",
                    http_status=409,
                )

            limit_price = float(req.limit_price) if req.limit_price is not None else None
            if broker_name == "upstox":
                # Upstox v3 single GTT exposes only a trigger price. The existing
                # adapter ignores limit/order prices, so a requested limit cannot
                # be honoured and must be reported rather than silently dropped.
                if limit_price is not None:
                    raise ExitSellPlacementError(
                        f"{symbol}: Upstox SELL GTT does not support a separate limit price. Trigger-only placement is supported.",
                        error_code="unsupported_broker_operation",
                        http_status=409,
                    )
                self._validate_upstox_sell(trigger=trigger, qty=qty)
            else:
                if limit_price is None:
                    limit_price = trigger
                if limit_price <= 0:
                    raise ExitSellPlacementError(
                        f"{symbol}: limit price must be greater than zero.",
                        error_code="invalid_limit_price",
                    )
                if limit_price > trigger:
                    raise ExitSellPlacementError(
                        f"{symbol}: limit price cannot be above the trigger price for this SELL GTT.",
                        error_code="invalid_limit_price",
                    )
                self._validate_zerodha_sell(trigger=trigger, limit_price=limit_price, qty=qty)

            used_available[norm] = used_available.get(norm, 0) + qty
            prepared.append(
                {
                    "candidate_id": candidate.get("candidate_id"),
                    "symbol": symbol,
                    "exchange": exchange,
                    "quantity": qty,
                    "trigger_price": round(trigger, 2),
                    "limit_price": round(limit_price, 2) if limit_price is not None else None,
                    "cmp": round(cmp_value, 2),
                    "broker_name": broker_name,
                    "holding": holding,
                    "estimated_proceeds": round(qty * trigger, 2),
                }
            )

        return prepared

    @staticmethod
    def _validate_candidate(candidate: dict[str, Any]) -> None:
        symbol = str(candidate.get("symbol") or "").strip().upper() or "(unknown)"
        if str(candidate.get("trading_type") or "").upper() != ExitTradingType.SWING.value:
            raise ExitSellPlacementError(
                f"{symbol}: only SWING exit candidates can be placed.",
                error_code="unsupported_trading_type",
                http_status=409,
            )
        action = str(candidate.get("exit_action") or "").upper()
        if action not in {ExitAction.FULL.value, ExitAction.PARTIAL.value}:
            raise ExitSellPlacementError(
                f"{symbol}: candidate is not a placeable FULL/PARTIAL exit action.",
                error_code="candidate_not_placeable",
                http_status=409,
            )
        if not bool(candidate.get("is_selectable")):
            raise ExitSellPlacementError(
                f"{symbol}: candidate is not selectable/executable.",
                error_code="candidate_not_executable",
                http_status=409,
            )

    @staticmethod
    def _validate_zerodha_sell(*, trigger: float, limit_price: float, qty: int) -> None:
        if qty <= 0:
            raise ExitSellPlacementError(
                "Quantity must be positive.", error_code="invalid_quantity"
            )
        # Zerodha prices use 0.05 tick; enforce a basic tick sanity check.
        for label, value in (("trigger", trigger), ("limit price", limit_price)):
            cents = round(value * 100)
            if cents % 5 != 0:
                raise ExitSellPlacementError(
                    f"Zerodha {label} must align to a valid tick size (0.05).",
                    error_code="invalid_tick_size",
                )

    @staticmethod
    def _validate_upstox_sell(*, trigger: float, qty: int) -> None:
        if qty <= 0:
            raise ExitSellPlacementError(
                "Quantity must be positive.", error_code="invalid_quantity"
            )
        # UpstoxBroker.place_gtt rounds the trigger to the nearest rupee.
        if abs(trigger - round(trigger)) > 0.005:
            raise ExitSellPlacementError(
                "Upstox SELL GTT trigger price must be a whole rupee value.",
                error_code="invalid_tick_size",
            )

    @staticmethod
    def _resolve_cmp(
        cmp_manager: Any, exchange: str, symbol: str, candidate: dict[str, Any]
    ) -> float | None:
        cmp_value = None
        if cmp_manager is not None and hasattr(cmp_manager, "get_cmp"):
            try:
                cmp_value = _to_float(cmp_manager.get_cmp(exchange, symbol))
            except Exception:
                cmp_value = None
        if cmp_value is None:
            cmp_value = _to_float(candidate.get("cmp"))
        return cmp_value

    def _place_one(self, *, context: SessionContext, item: dict[str, Any]) -> dict[str, Any]:
        broker = getattr(context, "broker", None)
        symbol = item["symbol"]
        exchange = item["exchange"]
        qty = int(item["quantity"])
        trigger = float(item["trigger_price"])
        limit_price = item.get("limit_price")
        limit_price = float(limit_price) if limit_price is not None else None
        cmp_value = float(item["cmp"])

        result: dict[str, Any] = {
            "candidate_id": item.get("candidate_id"),
            "symbol": symbol,
            "exchange": exchange,
            "quantity": qty,
            "trigger_price": trigger,
            "limit_price": limit_price,
            "cmp": cmp_value,
            "estimated_proceeds": item.get("estimated_proceeds"),
            "status": "Failed",
            "broker_order_id": None,
            "message": "",
        }

        if broker is None:
            result["message"] = "Broker session is unavailable."
            return result

        try:
            order_payload = {
                "transaction_type": getattr(broker, "TRANSACTION_TYPE_SELL", "SELL"),
                "quantity": qty,
                "order_type": getattr(broker, "ORDER_TYPE_LIMIT", "LIMIT"),
                "product": getattr(broker, "PRODUCT_CNC", "CNC"),
            }
            if limit_price is not None:
                order_payload["price"] = limit_price
            response = broker.place_gtt(
                trigger_type=getattr(broker, "GTT_TYPE_SINGLE", "single"),
                tradingsymbol=symbol,
                exchange=exchange,
                trigger_values=[trigger],
                last_price=cmp_value,
                orders=[order_payload],
            )
            result["status"] = "Success"
            result["broker_order_id"] = _extract_broker_order_id(response)
            result["message"] = "SELL GTT placed successfully."
            return result
        except Exception as exc:  # noqa: BLE001
            status = classify_broker_error(exc)
            result["status"] = "Uncertain" if status == "Uncertain" else "Failed"
            result["message"] = str(exc)
            logger.warning("SELL GTT placement %s for %s: %s", result["status"], symbol, exc)
            return result
