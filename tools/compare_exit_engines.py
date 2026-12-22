"""Offline baseline-vs-refined exit engine comparison.

Uses only persisted OHLCV and trade history in the configured SQLite database.
No synthetic performance statistics are generated and no broker orders are
touched. Each symbol is evaluated chronologically up to ``--as-of``.

Example:
    python -m tools.compare_exit_engines --as-of 2026-12-17 \
        --spec AFFLE:6:1634:9804 \
        --user-id 1 --broker zerodha --broker-account-id NM9165
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Any

from core.exit_candidates import ExitTradingType
from core.exit_config import get_exit_config
from core.market_data.ohlcv_store import get_ohlcv_multi
from core.services.exit_candidate_service import ExitCandidateService
from core.services.swing_exit_evaluation import (
    ExitEvaluationInput,
    SwingExitEvaluationService,
)
from core.services.trade_history_ingestion import load_trades_for_account
from core.services.trade_history_normalization import parse_trade_date
from db.database import SessionLocal


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    quantity: int
    average_price: float
    allocation: float | None = None


def _parse_spec(raw: str) -> SymbolSpec:
    parts = raw.split(":")
    if len(parts) not in {3, 4}:
        raise argparse.ArgumentTypeError("spec must be SYMBOL:QUANTITY:AVERAGE_PRICE[:ALLOCATION]")
    try:
        return SymbolSpec(
            symbol=parts[0].strip().upper(),
            quantity=int(parts[1]),
            average_price=float(parts[2]),
            allocation=float(parts[3]) if len(parts) == 4 else None,
        )
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid numeric value in spec: {exc}") from exc


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--spec", type=_parse_spec, action="append", default=[])
    # Backward-compatible single-symbol form.
    parser.add_argument("--symbol")
    parser.add_argument("--quantity", type=int)
    parser.add_argument("--average-price", type=float)
    parser.add_argument("--allocation", type=float, default=None)
    parser.add_argument("--thesis-break-price", type=float, default=None)
    parser.add_argument("--hard-risk-limit-price", type=float, default=None)
    parser.add_argument("--user-id", type=int, default=None)
    parser.add_argument("--broker", default=None)
    parser.add_argument("--broker-account-id", default=None)
    parser.add_argument("--exchange", default="NSE")
    args = parser.parse_args()

    specs = list(args.spec)
    if args.symbol:
        if args.quantity is None or args.average_price is None:
            parser.error("--quantity and --average-price are required with --symbol")
        specs.append(
            SymbolSpec(args.symbol.upper(), args.quantity, args.average_price, args.allocation)
        )
    if not specs:
        parser.error("provide at least one --spec or --symbol")
    return args


def _load_trades(args: argparse.Namespace, symbols: list[str]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {symbol: [] for symbol in symbols}
    if not args.user_id or not args.broker:
        return grouped
    with SessionLocal() as db:
        trades = load_trades_for_account(
            db,
            user_id=args.user_id,
            broker=args.broker,
            broker_account_id=args.broker_account_id,
            symbols=symbols,
            descending=False,
        )
    for trade in trades:
        trade_date = parse_trade_date(trade.get("trade_date"))
        if trade_date is None or trade_date > args.as_of:
            continue
        symbol = str(trade.get("symbol") or "").upper()
        if symbol in grouped:
            grouped[symbol].append(
                {
                    "side": str(trade.get("side") or "").upper(),
                    "quantity": int(trade.get("quantity") or 0),
                    "trade_date": trade_date,
                }
            )
    return grouped


def _comparison_input(
    *,
    spec: SymbolSpec,
    args: argparse.Namespace,
    candles: list[dict[str, Any]],
    trades: list[dict[str, Any]],
) -> ExitEvaluationInput:
    closed = [c for c in candles if c.get("trade_date") and c["trade_date"] < args.as_of]
    if not closed:
        closed = [c for c in candles if c.get("trade_date") and c["trade_date"] <= args.as_of]
    cmp = float(closed[-1]["close"]) if closed else None
    age, age_reliable, age_reason = ExitCandidateService._holding_age(trades, spec.quantity)
    da = ExitCandidateService._da_context(trades, bool(trades))
    evaluated_at = datetime.combine(args.as_of, datetime.min.time(), tzinfo=timezone.utc)
    return ExitEvaluationInput(
        symbol=spec.symbol,
        exchange=args.exchange,
        broker_connection_id=None,
        trading_type=ExitTradingType.SWING,
        quantity=spec.quantity,
        average_price=spec.average_price,
        cmp=cmp,
        candles=closed,
        holding_age_days=age,
        holding_age_reliable=age_reliable,
        holding_age_reason=age_reason,
        allocation=spec.allocation,
        thesis_break_price=args.thesis_break_price,
        hard_risk_limit_price=args.hard_risk_limit_price,
        trade_history_reliable=bool(trades),
        da_participation=da["participation"],
        da_buy_count=da["buy_count"],
        da_sell_count=da["sell_count"],
        da_last_buy_date=da["last_buy_date"],
        da_last_sell_date=da["last_sell_date"],
        evaluated_at=evaluated_at,
    )


def main() -> None:
    args = _parse_args()
    specs = list(args.spec)
    if args.symbol:
        specs.append(
            SymbolSpec(args.symbol.upper(), args.quantity, args.average_price, args.allocation)
        )
    symbols = [spec.symbol for spec in specs]

    base_config = get_exit_config()
    baseline_config = replace(
        base_config,
        refined_trend_enabled=False,
        refined_capital_protection_enabled=False,
        refined_hold_protect_enabled=False,
        structure_aware_trigger_enabled=False,
    )
    candles_by_symbol = get_ohlcv_multi(symbols, days=base_config.candles_lookback_days)
    trades_by_symbol = _load_trades(args, symbols)

    rows: list[dict[str, Any]] = []
    for spec in specs:
        item = _comparison_input(
            spec=spec,
            args=args,
            candles=candles_by_symbol.get(spec.symbol, []),
            trades=trades_by_symbol.get(spec.symbol, []),
        )
        baseline = SwingExitEvaluationService(baseline_config).evaluate(item)
        refined = SwingExitEvaluationService(base_config).evaluate(item)
        rows.append(
            {
                "symbol": spec.symbol,
                "candles_available": len(item.candles),
                "trade_history_reliable": item.trade_history_reliable,
                "baseline": {
                    "trend": baseline.trend.value,
                    "action": baseline.exit_action.value,
                    "strategy": baseline.exit_strategy.value,
                    "urgency": baseline.urgency.value,
                },
                "refined": {
                    "trend": refined.trend.value,
                    "action": refined.exit_action.value,
                    "strategy": refined.exit_strategy.value,
                    "urgency": refined.urgency.value,
                    "primary_rule": refined.supporting_metrics.get("decision_trace", {}).get(
                        "primary_rule"
                    ),
                },
                "changed": (
                    baseline.exit_action != refined.exit_action
                    or baseline.exit_strategy != refined.exit_strategy
                    or baseline.trend != refined.trend
                ),
            }
        )

    payload = {
        "as_of": args.as_of.isoformat(),
        "note": "Offline rule comparison only. No realized performance statistics are available.",
        "rows": rows,
    }
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
