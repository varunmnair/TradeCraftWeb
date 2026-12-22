"""Trading capital exposure calculation service.

Phase 3: read-only capital/deployment calculations. No trading/order mutations.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from db.database import SessionLocal
from db.models import UserTradingSettings

logger = logging.getLogger("tradecraftx.capital")

TWOPLACES = Decimal("0.01")


def _d(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal("0")


def _money(value: Any) -> Decimal:
    return _d(value).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def _normalize_symbol(symbol: Any) -> str:
    return str(symbol or "").replace("-BE", "").replace("#", "").strip().upper()


@dataclass
class CapitalSummary:
    trading_capital: Decimal
    safety_reserve_pct: Decimal
    deployment_limit: Decimal
    holdings_invested: Decimal
    outstanding_buy_commitment: Decimal
    committed_capital: Decimal
    raw_headroom: Decimal
    deployment_headroom: Decimal
    data_quality: str
    warnings: list[str] = field(default_factory=list)
    missing_sources: list[str] = field(default_factory=list)
    calculated_at: str = ""
    broker_connection_id: int | None = None
    broker_name: str | None = None
    breakdown: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trading_capital": self.trading_capital,
            "safety_reserve_pct": self.safety_reserve_pct,
            "deployment_limit": self.deployment_limit,
            "holdings_invested": self.holdings_invested,
            "outstanding_buy_commitment": self.outstanding_buy_commitment,
            "committed_capital": self.committed_capital,
            "raw_headroom": self.raw_headroom,
            "deployment_headroom": self.deployment_headroom,
            "data_quality": self.data_quality,
            "warnings": list(self.warnings),
            "missing_sources": list(self.missing_sources),
            "calculated_at": self.calculated_at,
            "broker_connection_id": self.broker_connection_id,
            "broker_name": self.broker_name,
            "breakdown": dict(self.breakdown),
        }


class TradingCapitalService:
    """Read-only capital exposure calculation for a selected broker-account scope."""

    def __init__(self, session_factory=SessionLocal):
        self._session_factory = session_factory

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_user_settings(self, user_id: int) -> dict[str, Decimal | int]:
        db = self._session_factory()
        try:
            row = (
                db.query(UserTradingSettings)
                .filter(UserTradingSettings.user_id == user_id)
                .first()
            )
            if row is None:
                return {
                    "trading_capital": Decimal("1000000"),
                    "safety_reserve_pct": Decimal("30"),
                    "active_opportunity_review_days": 60,
                }
            return {
                "trading_capital": _d(row.trading_capital),
                "safety_reserve_pct": _d(row.safety_reserve_pct),
                "active_opportunity_review_days": int(row.active_opportunity_review_days or 60),
            }
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Holdings exposure
    # ------------------------------------------------------------------
    def calculate_holdings_invested(self, holdings: list[dict[str, Any]] | None) -> tuple[Decimal, list[dict[str, Any]], list[str]]:
        warnings: list[str] = []
        items: list[dict[str, Any]] = []
        total = Decimal("0")
        seen: set[str] = set()

        for h in holdings or []:
            if not isinstance(h, dict):
                continue
            symbol = _normalize_symbol(h.get("symbol") or h.get("tradingsymbol") or h.get("Symbol"))
            qty_raw = h.get("quantity") if h.get("quantity") is not None else h.get("qty")
            qty = _d(qty_raw)
            # Codebase convention: total holding qty = quantity + t1_quantity.
            # Add t1 only when explicitly present to avoid double-counting normalized totals.
            if "t1_quantity" in h or "t1_qty" in h:
                qty = qty + _d(h.get("t1_quantity") if h.get("t1_quantity") is not None else h.get("t1_qty"))
            avg = _d(h.get("average_price") if h.get("average_price") is not None else h.get("avg_price"))
            if not symbol:
                continue
            # Avoid double-counting identical symbol rows in the same snapshot.
            key = symbol
            if key in seen:
                warnings.append(f"Duplicate holding row ignored for {symbol}")
                continue
            seen.add(key)
            if qty <= 0:
                continue
            invested = _money(qty * avg)
            total += invested
            items.append({"symbol": symbol, "quantity": str(qty), "average_price": str(avg), "invested": str(invested)})
        return _money(total), items, warnings

    # ------------------------------------------------------------------
    # GTT BUY commitments
    # ------------------------------------------------------------------
    def _parse_gtt(self, g: Any, broker: Any = None) -> dict[str, Any]:
        # Best-effort parse; supports raw broker dicts and already-parsed dicts.
        if isinstance(g, dict):
            # Already parsed by GTTManager._parse_gtt
            if "transaction_type" in g and "status" in g and "symbol" in g:
                return {
                    "id": g.get("id"),
                    "status": str(g.get("status") or "").lower(),
                    "transaction_type": str(g.get("transaction_type") or "").upper(),
                    "symbol": _normalize_symbol(g.get("symbol")),
                    "trigger": g.get("trigger"),
                    "price": g.get("price"),
                    "qty": g.get("qty"),
                    "raw": g,
                }
            # Raw Zerodha/upstox-like shape
            condition = g.get("condition") or {}
            orders = g.get("orders") or []
            first = orders[0] if orders else {}
            symbol = _normalize_symbol(condition.get("tradingsymbol") or g.get("symbol") or g.get("tradingsymbol"))
            return {
                "id": g.get("id") or g.get("gtt_id"),
                "status": str(g.get("status") or "").lower(),
                "transaction_type": str(first.get("transaction_type") or g.get("transaction_type") or "").upper(),
                "symbol": symbol,
                "trigger": condition.get("trigger_values", [None])[0] if condition.get("trigger_values") else g.get("trigger"),
                "price": first.get("price") if first.get("price") is not None else g.get("price"),
                "qty": first.get("quantity") if first.get("quantity") is not None else first.get("qty") if first.get("qty") is not None else g.get("qty"),
                "raw": g,
            }
        return {"status": "", "transaction_type": "", "symbol": "", "qty": None, "price": None, "raw": g}

    def calculate_gtt_buy_commitment(self, gtt_cache: list[Any] | None) -> tuple[Decimal, list[dict[str, Any]], list[str], bool]:
        warnings: list[str] = []
        items: list[dict[str, Any]] = []
        total = Decimal("0")
        partial = False
        seen_ids: set[str] = set()

        for g in gtt_cache or []:
            p = self._parse_gtt(g)
            status = p["status"]
            txn = p["transaction_type"]
            symbol = p["symbol"]
            if status != "active" or txn != "BUY" or not symbol:
                continue
            gid = str(p.get("id") or "")
            if gid and gid in seen_ids:
                warnings.append(f"Duplicate GTT id ignored: {gid}")
                continue
            if gid:
                seen_ids.add(gid)
            qty = _d(p.get("qty"))
            price = _d(p.get("price") if p.get("price") is not None else p.get("trigger"))
            if qty <= 0 or price <= 0:
                partial = True
                warnings.append(f"GTT BUY commitment for {symbol} missing qty/price; marked partial")
                continue
            amt = _money(qty * price)
            total += amt
            items.append({"symbol": symbol, "qty": str(qty), "price": str(price), "commitment": str(amt), "gtt_id": gid})
        return _money(total), items, warnings, partial

    # ------------------------------------------------------------------
    # Regular outstanding BUY orders
    # ------------------------------------------------------------------
    def _fetch_regular_orders(self, broker: Any) -> tuple[list[dict[str, Any]] | None, str | None]:
        if broker is None:
            return None, "broker_unavailable"
        for method_name in ("get_orders", "orders", "get_open_orders"):
            method = getattr(broker, method_name, None)
            if not callable(method):
                continue
            try:
                orders = method()
                if orders is None:
                    return [], None
                if isinstance(orders, list):
                    return [o for o in orders if isinstance(o, dict)], None
                return [], None
            except Exception as e:
                logger.warning("Regular order fetch failed via %s: %s", method_name, e)
                return None, f"{method_name}_failed"
        return None, "unsupported"

    def calculate_regular_buy_commitment(
        self,
        orders: list[dict[str, Any]] | None,
        *,
        known_gtt_ids: set[str] | None = None,
    ) -> tuple[Decimal, list[dict[str, Any]], list[str], bool]:
        warnings: list[str] = []
        items: list[dict[str, Any]] = []
        total = Decimal("0")
        partial = False
        seen: set[str] = set()
        known_gtt_ids = known_gtt_ids or set()

        open_statuses = {
            "open", "pending", "trigger pending", "put order req received",
            "validation pending", "modify pending", "cancel pending",
            "after market order req received", "amo req received", "open pending",
        }
        terminal = {"cancelled", "canceled", "rejected", "expired", "complete", "completed", "filled", "executed"}

        for o in orders or []:
            status = str(o.get("status") or "").lower().strip()
            txn = str(o.get("transaction_type") or o.get("side") or "").upper().strip()
            if txn != "BUY":
                continue
            if status in terminal:
                # Completed/cancelled/rejected/expired BUYs excluded.
                continue
            if status not in open_statuses:
                # Unknown order state: cannot confirm remaining commitment.
                partial = True
                sym = _normalize_symbol(o.get("tradingsymbol") or o.get("symbol"))
                oid = str(o.get("order_id") or o.get("id") or "")
                warnings.append(
                    f"BUY order {oid or sym or '<unknown>'} has unknown status '{status}'; exposure not confirmed"
                )
                continue

            symbol = _normalize_symbol(o.get("tradingsymbol") or o.get("symbol"))
            if not symbol:
                continue

            # Dedup by broker order id when present.
            oid = str(o.get("order_id") or o.get("id") or "")
            gtt_id = str(o.get("gtt_id") or o.get("parent_gtt_id") or "")
            dedup_key = oid or f"{symbol}:{status}:{o.get('price')}:{o.get('quantity')}"
            if dedup_key in seen:
                continue
            if gtt_id and gtt_id in known_gtt_ids:
                warnings.append(f"Regular order {oid or symbol} linked to active GTT {gtt_id}; deduped")
                continue
            seen.add(dedup_key)

            qty = _d(o.get("quantity") if o.get("quantity") is not None else o.get("qty"))
            filled = _d(o.get("filled_quantity") if o.get("filled_quantity") is not None else o.get("filled_qty"))
            pending = _d(o.get("pending_quantity") if o.get("pending_quantity") is not None else o.get("pending_qty"))
            if pending > 0:
                remaining = pending
            elif qty > 0 and filled >= 0:
                remaining = qty - filled
            else:
                remaining = qty
            if remaining < 0:
                remaining = Decimal("0")

            price = _d(o.get("price") if o.get("price") is not None else o.get("average_price"))
            if remaining <= 0:
                continue
            if price <= 0:
                partial = True
                warnings.append(f"Outstanding BUY order for {symbol} missing price; marked partial")
                continue

            amt = _money(remaining * price)
            total += amt
            items.append({
                "symbol": symbol,
                "order_id": oid,
                "remaining_qty": str(remaining),
                "price": str(price),
                "commitment": str(amt),
            })
        return _money(total), items, warnings, partial

    # ------------------------------------------------------------------
    # Main summary
    # ------------------------------------------------------------------
    def get_summary(
        self,
        *,
        user_id: int,
        session_cache: Any = None,
        broker: Any = None,
        broker_connection_id: int | None = None,
        broker_name: str | None = None,
    ) -> CapitalSummary:
        settings = self.get_user_settings(user_id)
        trading_capital = _money(settings["trading_capital"])
        safety_reserve_pct = _d(settings["safety_reserve_pct"])
        deployment_limit = _money(trading_capital * (Decimal("1") - (safety_reserve_pct / Decimal("100"))))

        warnings: list[str] = []
        missing_sources: list[str] = []
        quality = "COMPLETE"
        breakdown: dict[str, Any] = {}

        # Holdings
        holdings: list[dict[str, Any]] | None = None
        holdings_freshness = "unknown"
        if session_cache is not None:
            try:
                stale = bool(session_cache.is_stale()) if hasattr(session_cache, "is_stale") else True
                holdings_freshness = "stale" if stale else "fresh"
                holdings = session_cache.get_holdings() if hasattr(session_cache, "get_holdings") else getattr(session_cache, "holdings", [])
                if stale:
                    quality = "PARTIAL"
                    warnings.append("Holdings data may be stale")
            except Exception as e:
                logger.warning("Holdings fetch failed: %s", e)
                holdings = None
                holdings_freshness = "unavailable"
        else:
            holdings_freshness = "unavailable"

        if holdings is None:
            holdings_invested = Decimal("0")
            holdings_items: list[dict[str, Any]] = []
            quality = "UNAVAILABLE"
            missing_sources.append("holdings")
            warnings.append("Holdings data unavailable; capital summary is not confirmed")
        else:
            holdings_invested, holdings_items, h_warnings = self.calculate_holdings_invested(holdings)
            warnings.extend(h_warnings)

        # GTT active BUY commitments
        gtt_cache = None
        gtt_freshness = "unknown"
        if session_cache is not None:
            try:
                gtt_cache = session_cache.get_gtt_cache() if hasattr(session_cache, "get_gtt_cache") else getattr(session_cache, "gtt_cache", [])
                stale = bool(session_cache.is_stale()) if hasattr(session_cache, "is_stale") else False
                gtt_freshness = "stale" if stale else "fresh"
                if stale and quality == "COMPLETE":
                    quality = "PARTIAL"
                    warnings.append("GTT data may be stale")
            except Exception as e:
                logger.warning("GTT fetch failed: %s", e)
                gtt_cache = None
                gtt_freshness = "unavailable"
        else:
            gtt_freshness = "unavailable"

        if gtt_cache is None:
            gtt_commitment = Decimal("0")
            gtt_items = []
            gtt_partial = True
            missing_sources.append("gtt_orders")
            if quality != "UNAVAILABLE":
                quality = "PARTIAL"
            warnings.append("Active GTT data unavailable; buy commitment may be incomplete")
        else:
            gtt_commitment, gtt_items, g_warnings, gtt_partial = self.calculate_gtt_buy_commitment(gtt_cache)
            warnings.extend(g_warnings)
            if gtt_partial and quality == "COMPLETE":
                quality = "PARTIAL"

        known_gtt_ids = {str(i.get("gtt_id")) for i in gtt_items if i.get("gtt_id")}

        # Regular BUY orders
        regular_orders, regular_err = self._fetch_regular_orders(broker)
        regular_freshness = "fresh" if regular_orders is not None else "unavailable"
        if regular_orders is None:
            regular_commitment = Decimal("0")
            regular_items = []
            regular_partial = True
            missing_sources.append("regular_orders")
            if quality != "UNAVAILABLE":
                quality = "PARTIAL"
            if regular_err == "unsupported":
                warnings.append("Broker regular-order API unavailable; outstanding BUY commitments may be incomplete")
            else:
                warnings.append("Regular BUY order data unavailable; buy commitment may be incomplete")
        else:
            regular_commitment, regular_items, r_warnings, regular_partial = self.calculate_regular_buy_commitment(
                regular_orders, known_gtt_ids=known_gtt_ids
            )
            warnings.extend(r_warnings)
            if regular_partial and quality == "COMPLETE":
                quality = "PARTIAL"

        outstanding_buy_commitment = _money(gtt_commitment + regular_commitment)
        committed_capital = _money(holdings_invested + outstanding_buy_commitment)
        raw_headroom = _money(deployment_limit - committed_capital)
        deployment_headroom = _money(raw_headroom if raw_headroom > 0 else Decimal("0"))

        # Data quality: if holdings unavailable, it's UNAVAILABLE (can't confirm exposure)
        if holdings is None:
            # Provisional values only with explicit limitation.
            pass

        breakdown = {
            "holdings_freshness": holdings_freshness,
            "gtt_freshness": gtt_freshness,
            "regular_orders_freshness": regular_freshness,
            "holdings_count": len(holdings_items),
            "gtt_buy_count": len(gtt_items),
            "regular_buy_count": len(regular_items),
            "holdings_items": holdings_items,
            "gtt_buy_items": gtt_items,
            "regular_buy_items": regular_items,
            "gtt_commitment": str(_money(gtt_commitment)),
            "regular_buy_commitment": str(_money(regular_commitment)),
            "raw_headroom": str(raw_headroom),
        }

        return CapitalSummary(
            trading_capital=trading_capital,
            safety_reserve_pct=safety_reserve_pct,
            deployment_limit=deployment_limit,
            holdings_invested=holdings_invested,
            outstanding_buy_commitment=outstanding_buy_commitment,
            committed_capital=committed_capital,
            raw_headroom=raw_headroom,
            deployment_headroom=deployment_headroom,
            data_quality=quality,
            warnings=warnings,
            missing_sources=missing_sources,
            calculated_at=datetime.now(timezone.utc).isoformat(),
            broker_connection_id=broker_connection_id,
            broker_name=broker_name,
            breakdown=breakdown,
        )
