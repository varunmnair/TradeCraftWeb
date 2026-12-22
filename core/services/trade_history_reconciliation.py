"""Broker-account trade history reconciliation.

Reconciliation is read-only with respect to ``user_trades``. It compares the
current holdings snapshot with the net quantity implied by all validated
executions stored for the same broker account, and reports quantity status and
data reliability separately.

Quantity match and data reliability are deliberately independent: matching
quantities do not prove that the acquisition history is complete.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from core.services.trade_history_ingestion import load_trades_for_account
from core.services.trade_history_normalization import (
    IDENTITY_AMBIGUOUS,
    IDENTITY_FINGERPRINT,
    IDENTITY_LEGACY,
    OWNERSHIP_LEGACY_UNVERIFIED,
    normalize_side,
    normalize_symbol,
    sanitize_symbol,
)
from db.database import SessionLocal

LOGGER = logging.getLogger("tradecraftx.trade_history.reconciliation")

STATUS_MATCHED = "MATCHED"
STATUS_MISMATCHED = "MISMATCHED"
STATUS_MISSING = "MISSING"
STATUS_NOT_VERIFIED = "NOT_VERIFIED"

RELIABILITY_VERIFIED = "VERIFIED"
RELIABILITY_NOT_VERIFIED = "NOT_VERIFIED"
RELIABILITY_REVIEW_REQUIRED = "REVIEW_REQUIRED"

OVERALL_COMPLETE = "COMPLETE"
OVERALL_PARTIAL = "PARTIAL"
OVERALL_EMPTY = "EMPTY"
OVERALL_NOT_VERIFIED = "NOT_VERIFIED"


def _clean_symbol(value: Any) -> str:
    symbol = sanitize_symbol(normalize_symbol(value))
    for suffix in ("-EQ", "-BE"):
        if symbol.endswith(suffix):
            return symbol[: -len(suffix)]
    return symbol


def _as_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _holding_quantities(holding: Dict[str, Any]) -> Tuple[int, int, int]:
    """Return ``(settled, t1, total)`` without double-counting T1.

    ``quantity`` is the settled/broker quantity. ``t1_quantity`` is added only
    when the broker exposes it explicitly; when it is absent it is treated as
    zero rather than guessed.
    """
    settled = _as_int(
        holding.get("quantity")
        if holding.get("quantity") is not None
        else holding.get("settled_quantity")
    )
    t1_raw = holding.get("t1_quantity")
    t1 = _as_int(t1_raw) if t1_raw is not None else 0
    return settled, t1, settled + t1


def _trade_net(trades: Iterable[Dict[str, Any]]) -> Tuple[int, int, int]:
    buy = 0
    sell = 0
    for trade in trades:
        side = normalize_side(trade.get("side"))
        quantity = _as_int(trade.get("quantity"))
        if side == "BUY":
            buy += quantity
        elif side == "SELL":
            sell += quantity
    return buy, sell, buy - sell


def _trade_identity_issues(trades: List[Dict[str, Any]]) -> List[str]:
    issues: List[str] = []
    for trade in trades:
        confidence = trade.get("identity_confidence")
        ownership = trade.get("ownership_status")
        if confidence == IDENTITY_AMBIGUOUS:
            issues.append("ambiguous_execution_identity")
        elif confidence in (None, IDENTITY_LEGACY):
            issues.append("missing_execution_identity")
        elif confidence == IDENTITY_FINGERPRINT:
            issues.append("fingerprint_execution_identity")
        if ownership == OWNERSHIP_LEGACY_UNVERIFIED:
            issues.append("legacy_unverified_ownership")
    return list(dict.fromkeys(issues))


def _sell_before_buy(trades: List[Dict[str, Any]]) -> bool:
    ordered = sorted(
        trades,
        key=lambda t: (
            str(t.get("trade_date") or ""),
            str(t.get("order_execution_time") or ""),
            str(t.get("execution_identity") or ""),
        ),
    )
    running = 0
    for trade in ordered:
        side = normalize_side(trade.get("side"))
        quantity = _as_int(trade.get("quantity"))
        if side == "BUY":
            running += quantity
        elif side == "SELL":
            running -= quantity
            if running < 0:
                return True
    return False


class TradeHistoryReconciliationService:
    """Compare holdings with persisted broker-account executions."""

    def reconcile(
        self,
        *,
        user_id: int,
        broker: str,
        broker_account_id: Optional[str],
        holdings: Optional[List[Dict[str, Any]]],
        trades: Optional[List[Dict[str, Any]]] = None,
        session_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> Dict[str, Any]:
        if trades is None:
            if db is not None:
                trades = load_trades_for_account(
                    db,
                    user_id=user_id,
                    broker=broker,
                    broker_account_id=broker_account_id,
                )
            else:
                with SessionLocal() as session:
                    trades = load_trades_for_account(
                        session,
                        user_id=user_id,
                        broker=broker,
                        broker_account_id=broker_account_id,
                    )

        if holdings is None:
            return self._result(
                session_id=session_id,
                broker=broker,
                broker_account_id=broker_account_id,
                symbols=[],
                trades=trades or [],
                overall_status=OVERALL_NOT_VERIFIED,
                reliability=RELIABILITY_NOT_VERIFIED,
                warnings=["holdings_unavailable"],
            )

        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for trade in trades or []:
            symbol = _clean_symbol(trade.get("symbol"))
            if symbol:
                grouped.setdefault(symbol, []).append(trade)

        symbol_results: List[Dict[str, Any]] = []
        warnings: List[str] = []
        matched = 0
        mismatched = 0
        missing = 0
        not_verified = 0
        verified_symbols = 0

        seen_holdings: set[str] = set()
        for holding in holdings:
            symbol = _clean_symbol(
                holding.get("symbol") or holding.get("tradingsymbol")
            )
            if not symbol or symbol in seen_holdings:
                continue
            seen_holdings.add(symbol)
            settled, t1, target_quantity = _holding_quantities(holding)
            symbol_trades = grouped.get(symbol, [])
            identity_issues = _trade_identity_issues(symbol_trades)

            entry: Dict[str, Any] = {
                "symbol": symbol,
                "exchange": (holding.get("exchange") or "NSE"),
                "holding_quantity": target_quantity,
                "settled_quantity": settled,
                "t1_quantity": t1,
                "historical_net_quantity": 0,
                "quantity_difference": target_quantity,
                "trade_count": len(symbol_trades),
                "status": STATUS_MISSING,
                "reason": "no_trade_history_for_symbol",
                "reliability": RELIABILITY_NOT_VERIFIED,
                "warnings": identity_issues,
            }

            if not symbol_trades:
                missing += 1
                warnings.append(f"missing_trade_history:{symbol}")
                symbol_results.append(entry)
                continue

            buy_qty, sell_qty, net_qty = _trade_net(symbol_trades)
            entry["historical_net_quantity"] = net_qty
            entry["quantity_difference"] = target_quantity - net_qty
            entry["buy_quantity"] = buy_qty
            entry["sell_quantity"] = sell_qty

            if identity_issues:
                entry["status"] = STATUS_NOT_VERIFIED
                entry["reason"] = ",".join(identity_issues)
                not_verified += 1
                warnings.extend(
                    f"{issue}:{symbol}" for issue in identity_issues
                )
                symbol_results.append(entry)
                continue

            if net_qty == target_quantity:
                entry["status"] = STATUS_MATCHED
                entry["reason"] = None
                matched += 1
                if _sell_before_buy(symbol_trades):
                    entry["warnings"].append("sell_exceeds_buy_quantity")
                    warnings.append(f"sell_exceeds_buy_quantity:{symbol}")
                    entry["reliability"] = RELIABILITY_REVIEW_REQUIRED
                else:
                    entry["reliability"] = RELIABILITY_VERIFIED
                    verified_symbols += 1
            else:
                entry["status"] = STATUS_MISMATCHED
                entry["reason"] = "quantity_difference"
                mismatched += 1
                entry["reliability"] = RELIABILITY_REVIEW_REQUIRED
                warnings.append(
                    f"quantity_mismatch:{symbol} "
                    f"(holding={target_quantity}, history={net_qty})"
                )
                if _sell_before_buy(symbol_trades):
                    entry["warnings"].append("sell_exceeds_buy_quantity")
                    warnings.append(f"sell_exceeds_buy_quantity:{symbol}")
                if sell_qty == 0 and net_qty > target_quantity:
                    entry["warnings"].append("possible_corporate_action_or_transfer")
                    warnings.append(
                        f"possible_corporate_action_or_transfer:{symbol}"
                    )

            symbol_results.append(entry)

        extra_symbols = sorted(set(grouped) - seen_holdings)
        for symbol in extra_symbols:
            if grouped.get(symbol):
                warnings.append(f"trade_history_without_current_holding:{symbol}")

        total = len(symbol_results)
        if total == 0:
            overall_status = OVERALL_EMPTY
            reliability = RELIABILITY_NOT_VERIFIED
            warnings.append("no_holdings")
        elif not trades:
            overall_status = OVERALL_EMPTY
            reliability = RELIABILITY_NOT_VERIFIED
        elif matched == total and verified_symbols == total:
            overall_status = OVERALL_COMPLETE
            reliability = RELIABILITY_VERIFIED
        else:
            overall_status = OVERALL_PARTIAL
            reliability = (
                RELIABILITY_VERIFIED
                if verified_symbols == total
                else RELIABILITY_REVIEW_REQUIRED
            )

        return self._result(
            session_id=session_id,
            broker=broker,
            broker_account_id=broker_account_id,
            symbols=symbol_results,
            trades=trades or [],
            overall_status=overall_status,
            reliability=reliability,
            warnings=warnings,
            matched=matched,
            mismatched=mismatched,
            missing=missing,
            not_verified=not_verified,
            extra_symbols=extra_symbols,
        )

    def _result(
        self,
        *,
        session_id: Optional[str],
        broker: str,
        broker_account_id: Optional[str],
        symbols: List[Dict[str, Any]],
        trades: List[Dict[str, Any]],
        overall_status: str,
        reliability: str,
        warnings: List[str],
        matched: int = 0,
        mismatched: int = 0,
        missing: int = 0,
        not_verified: int = 0,
        extra_symbols: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        total = len(symbols)
        coverage_pct = round((matched / total) * 100, 1) if total else 0.0
        return {
            "session_id": session_id,
            "broker": broker,
            "broker_account": broker_account_id,
            "reconciled_at": datetime.now(timezone.utc).isoformat(),
            "total_holdings": total,
            "matched_holdings": matched,
            "mismatched_holdings": mismatched,
            "missing_holdings": missing,
            "not_verified_holdings": not_verified,
            "coverage_pct": coverage_pct,
            "overall_status": overall_status,
            "reliability": reliability,
            "warnings": list(dict.fromkeys(warnings)),
            "trade_count": len(trades),
            "symbols": symbols,
            "extra_trade_symbols": extra_symbols or [],
        }


def get_trade_history_reconciliation_service() -> TradeHistoryReconciliationService:
    return TradeHistoryReconciliationService()
