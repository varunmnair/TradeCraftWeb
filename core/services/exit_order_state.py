"""Read-only broker order state for Swing Exit evaluation.

The exit engine must never assume that a holding's full quantity is sellable:
some shares may already be reserved by an active SELL GTT or a regular open
SELL order, and a T+1/pledged quantity cannot be sold.  This module inspects
that state without placing, modifying, or cancelling anything.

Every lookup fails closed.  When the broker order book or GTT list cannot be
read reliably the snapshot is marked unavailable and the evaluation service
will not produce a selectable recommendation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

from core.services.trade_history_normalization import normalize_symbol

logger = logging.getLogger(__name__)

# Statuses that still reserve quantity.  The list intentionally mirrors the
# conservative status handling used elsewhere in the codebase.
OPEN_ORDER_STATUSES = {
    "open",
    "pending",
    "open pending",
    "trigger pending",
    "put order req received",
    "validation pending",
    "modify pending",
    "cancel pending",
    "after market order req received",
    "amo req received",
}

TERMINAL_ORDER_STATUSES = {
    "cancelled",
    "canceled",
    "rejected",
    "expired",
    "complete",
    "completed",
    "filled",
    "executed",
}

ACTIVE_GTT_STATUSES = {"active", "scheduled", "open", "gtt active"}
TERMINAL_GTT_STATUSES = {
    "triggered",
    "cancelled",
    "canceled",
    "expired",
    "deleted",
    "rejected",
    "disabled",
    "inactive",
}


@dataclass
class BrokerSellState:
    """Broker-wide state fetched once per exit generation run."""

    gtts: list[dict[str, Any]] = field(default_factory=list)
    gtt_state_reliable: bool = False
    orders: list[dict[str, Any]] | None = None
    orders_state_reliable: bool = False
    errors: list[str] = field(default_factory=list)


@dataclass
class SellOrderSnapshot:
    """Per-holding sellable / reservation snapshot."""

    sellable_quantity: int | None
    sellable_quantity_reliable: bool
    reserved_sell_quantity: int
    order_state_reliable: bool
    existing_sell_trigger: float | None
    details: dict[str, Any] = field(default_factory=dict)


def normalize_holding_symbol(value: Any) -> str:
    return normalize_symbol(value).replace("#", "").replace("-BE", "").strip()


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (list, tuple)):
        return _to_float(value[0]) if value else None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result


def _as_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    for method_name in ("model_dump", "to_dict", "dict"):
        method = getattr(value, method_name, None)
        if callable(method):
            try:
                mapped = method()
                if isinstance(mapped, dict):
                    return mapped
            except Exception:  # noqa: BLE001 - best-effort broker SDK conversion
                continue
    if hasattr(value, "__dict__"):
        return {key: item for key, item in vars(value).items() if not str(key).startswith("_")}
    return {}


def _as_items(value: Any) -> list[dict[str, Any]]:
    """Normalize a broker SDK response into a list of dictionaries."""
    if value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in (_as_mapping(entry) for entry in value) if item]
    data = getattr(value, "data", None)
    if isinstance(data, list):
        return [item for item in (_as_mapping(entry) for entry in data) if item]
    if isinstance(data, dict):
        return [data]
    mapped = _as_mapping(value)
    return [mapped] if mapped else []


def derive_sellable_quantity(
    holding: dict[str, Any], broker_name: str | None
) -> tuple[int | None, bool, dict[str, Any]]:
    """Return ``(sellable_quantity, reliable, details)`` for one holding.

    An explicit broker-provided ``sellable_quantity`` always wins.  Otherwise:

    * Upstox exposes ``authorised_quantity`` and ``used_quantity``; the
      authorised quantity is the demat quantity that may be sold.
    * Zerodha's ``quantity`` is already the settled sellable quantity; the
      separate ``t1_quantity`` is not sellable until settlement.
    """
    quantity = _to_int(holding.get("quantity"))
    t1_quantity = _to_int(holding.get("t1_quantity")) or 0
    used_quantity = _to_int(holding.get("used_quantity")) or 0
    collateral_quantity = _to_int(holding.get("collateral_quantity")) or 0
    explicit = _to_int(holding.get("sellable_quantity"))

    details: dict[str, Any] = {
        "quantity": quantity,
        "t1_quantity": t1_quantity,
        "used_quantity": used_quantity,
        "collateral_quantity": collateral_quantity,
        "source": None,
    }

    if explicit is not None:
        sellable = max(explicit, 0)
        details["source"] = "broker_sellable_quantity"
        return sellable, True, details

    if quantity is None:
        details["source"] = "quantity_missing"
        return None, False, details

    broker = str(broker_name or "").strip().lower()
    authorised = _to_int(holding.get("authorised_quantity"))
    if broker == "upstox" or authorised is not None:
        if authorised is not None and authorised > 0:
            sellable = min(quantity, authorised) - used_quantity - collateral_quantity
            details["source"] = "upstox_authorised_quantity"
        else:
            sellable = quantity - t1_quantity - used_quantity - collateral_quantity
            details["source"] = "upstox_quantity_minus_unsellable"
    else:
        # Zerodha (and generic brokers): ``quantity`` is the settled quantity.
        sellable = quantity - used_quantity - collateral_quantity
        details["source"] = "settled_quantity"

    sellable = max(sellable, 0)
    details["computed_sellable_quantity"] = sellable
    return sellable, True, details


def _is_active_gtt(gtt: dict[str, Any]) -> bool:
    status = str(gtt.get("status") or "").strip().lower()
    if status in TERMINAL_GTT_STATUSES:
        return False
    if status in ACTIVE_GTT_STATUSES:
        return True
    # Unknown status: reserve conservatively rather than allowing a double sell.
    return status not in TERMINAL_GTT_STATUSES


def _is_open_order(order: dict[str, Any]) -> bool:
    status = str(order.get("status") or "").strip().lower()
    if status in TERMINAL_ORDER_STATUSES:
        return False
    if status in OPEN_ORDER_STATUSES:
        return True
    # Unknown status is treated as still reserving quantity (fail closed).
    return status not in TERMINAL_ORDER_STATUSES


def _order_pending_quantity(order: dict[str, Any]) -> int:
    pending = _to_int(order.get("pending_quantity"))
    if pending is not None:
        return max(pending, 0)
    quantity = _to_int(order.get("quantity")) or 0
    filled = _to_int(order.get("filled_quantity")) or 0
    return max(quantity - filled, 0)


def _order_symbol(order: dict[str, Any]) -> str:
    return normalize_holding_symbol(
        order.get("tradingsymbol") or order.get("trading_symbol") or order.get("symbol")
    )


def _order_side(order: dict[str, Any]) -> str:
    return (
        str(order.get("transaction_type") or order.get("side") or order.get("txn_type") or "")
        .strip()
        .upper()
    )


def _order_id(order: dict[str, Any]) -> str:
    return str(order.get("order_id") or order.get("id") or "").strip()


class ExitOrderStateService:
    """Reads active SELL GTTs and regular SELL orders exactly once per run."""

    def load_state(self, broker: Any) -> BrokerSellState:
        state = BrokerSellState()
        gtts, gtt_reliable, gtt_error = self._fetch_gtts(broker)
        orders, orders_reliable, orders_error = self._fetch_regular_orders(broker)
        state.gtts = gtts
        state.gtt_state_reliable = gtt_reliable
        state.orders = orders
        state.orders_state_reliable = orders_reliable
        for error in (gtt_error, orders_error):
            if error:
                state.errors.append(error)
        return state

    # ------------------------------------------------------------------
    # Broker reads
    # ------------------------------------------------------------------
    @staticmethod
    def _fetch_gtts(broker: Any) -> tuple[list[dict[str, Any]], bool, str | None]:
        method = getattr(broker, "get_gtt_orders", None)
        if not callable(method):
            return [], False, "gtt_api_unavailable"
        try:
            raw = method()
        except Exception as exc:  # noqa: BLE001 - broker SDK surface
            logger.warning("Exit order state: GTT fetch failed: %s", exc)
            return [], False, f"gtt_fetch_failed:{exc}"
        if raw is None:
            return [], True, None
        return _as_items(raw), True, None

    @staticmethod
    def _fetch_regular_orders(broker: Any) -> tuple[list[dict[str, Any]] | None, bool, str | None]:
        if broker is None:
            return None, False, "broker_unavailable"

        candidates: list[Any] = [broker]
        for attr in (
            "kite",
            "client",
            "_client",
            "api",
            "upstox",
            "order_api",
            "order",
        ):
            candidate = getattr(broker, attr, None)
            if candidate is not None:
                candidates.append(candidate)

        errors: list[str] = []
        for candidate in candidates:
            for method_name in (
                "get_orders",
                "orders",
                "get_open_orders",
                "get_order_book",
                "order_book",
            ):
                method = getattr(candidate, method_name, None)
                if not callable(method):
                    continue
                try:
                    raw = method()
                except TypeError:
                    # Upstox OrderApi.get_order_book requires an API version.
                    try:
                        raw = method("v2")
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{type(candidate).__name__}.{method_name}:{exc}")
                        continue
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{type(candidate).__name__}.{method_name}:{exc}")
                    continue
                if raw is None:
                    return [], True, None
                return _as_items(raw), True, None

        logger.warning("Exit order state: no regular order API available (%s)", "; ".join(errors))
        return None, False, "order_api_unavailable"

    # ------------------------------------------------------------------
    # Per-holding snapshot
    # ------------------------------------------------------------------
    def snapshot(
        self,
        *,
        state: BrokerSellState,
        holding: dict[str, Any],
        broker_name: str | None,
    ) -> SellOrderSnapshot:
        symbol = normalize_holding_symbol(holding.get("tradingsymbol") or holding.get("symbol"))
        exchange = str(holding.get("exchange") or "").strip().upper()

        sellable, sellable_reliable, sellable_details = derive_sellable_quantity(
            holding, broker_name
        )

        gtt_quantity, gtt_triggers, gtt_ids = self._gtt_reservations(
            state.gtts, symbol=symbol, exchange=exchange
        )
        regular_quantity, regular_triggers = self._regular_order_reservations(
            state.orders or [],
            symbol=symbol,
            exchange=exchange,
            exclude_ids=gtt_ids,
        )

        reserved = max(gtt_quantity, 0) + max(regular_quantity, 0)
        order_state_reliable = bool(state.gtt_state_reliable and state.orders_state_reliable)
        triggers = gtt_triggers + regular_triggers
        existing_trigger = max(triggers) if triggers else None

        details = {
            "symbol": symbol,
            "exchange": exchange,
            **sellable_details,
            "gtt_state_reliable": state.gtt_state_reliable,
            "regular_order_state_reliable": state.orders_state_reliable,
            "reserved_by_gtt": gtt_quantity,
            "reserved_by_regular_orders": regular_quantity,
            "errors": list(state.errors),
        }

        return SellOrderSnapshot(
            sellable_quantity=sellable,
            sellable_quantity_reliable=sellable_reliable,
            reserved_sell_quantity=reserved,
            order_state_reliable=order_state_reliable,
            existing_sell_trigger=existing_trigger,
            details=details,
        )

    @staticmethod
    def _gtt_reservations(
        gtts: Iterable[dict[str, Any]],
        *,
        symbol: str,
        exchange: str,
    ) -> tuple[int, list[float], set[str]]:
        quantity = 0
        triggers: list[float] = []
        ids: set[str] = set()
        for gtt in gtts or []:
            if not _is_active_gtt(gtt):
                continue
            gtt_symbol = _order_symbol(gtt)
            if not gtt_symbol and isinstance(gtt.get("condition"), dict):
                gtt_symbol = normalize_holding_symbol(gtt["condition"].get("tradingsymbol"))
            if gtt_symbol != symbol:
                continue
            condition = gtt.get("condition") if isinstance(gtt.get("condition"), dict) else {}
            gtt_exchange = str(condition.get("exchange") or gtt.get("exchange") or "").upper()
            if exchange and gtt_exchange and gtt_exchange != exchange:
                continue

            gtt_id = str(gtt.get("id") or gtt.get("gtt_order_id") or "").strip()
            if gtt_id:
                ids.add(gtt_id)

            trigger_values = condition.get("trigger_values") or gtt.get("trigger_values")
            if isinstance(trigger_values, (list, tuple)):
                for value in trigger_values:
                    parsed = _to_float(value)
                    if parsed is not None and parsed > 0:
                        triggers.append(parsed)
            else:
                parsed = _to_float(trigger_values)
                if parsed is not None and parsed > 0:
                    triggers.append(parsed)

            orders = gtt.get("orders") if isinstance(gtt.get("orders"), list) else []
            matched_order = False
            for order in orders:
                mapped = _as_mapping(order)
                if not mapped or _order_side(mapped) != "SELL":
                    continue
                matched_order = True
                quantity += _order_pending_quantity(mapped)
                order_id = _order_id(mapped)
                if order_id:
                    ids.add(order_id)
            if not matched_order and _order_side(gtt) == "SELL":
                quantity += _order_pending_quantity(gtt)
        return quantity, triggers, ids

    @staticmethod
    def _regular_order_reservations(
        orders: Iterable[dict[str, Any]],
        *,
        symbol: str,
        exchange: str,
        exclude_ids: set[str],
    ) -> tuple[int, list[float]]:
        quantity = 0
        triggers: list[float] = []
        seen_ids: set[str] = set()
        for order in orders or []:
            if not isinstance(order, dict):
                continue
            if _order_side(order) != "SELL" or not _is_open_order(order):
                continue
            if _order_symbol(order) != symbol:
                continue
            order_exchange = str(order.get("exchange") or "").upper()
            if exchange and order_exchange and order_exchange != exchange:
                continue
            order_id = _order_id(order)
            if order_id and (order_id in exclude_ids or order_id in seen_ids):
                continue
            if order_id:
                seen_ids.add(order_id)
            quantity += _order_pending_quantity(order)
            trigger = _to_float(order.get("trigger_price"))
            if trigger is not None and trigger > 0:
                triggers.append(trigger)
        return quantity, triggers
