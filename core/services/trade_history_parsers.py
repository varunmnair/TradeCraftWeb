"""Source adapters that turn broker trade payloads into normalized candidates.

The adapters only translate; validation, identity and persistence all live in
:mod:`core.services.trade_history_ingestion`. This keeps every ingestion
method (Zerodha CSV, Upstox API and future AI-extracted trades) on one
persistence path.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from core.services.trade_history_normalization import (
    coerce_trade_date,
    normalize_account_id,
    normalize_price,
    normalize_quantity,
    normalize_side,
    normalize_symbol,
)

ZERODHA_REQUIRED_COLUMNS = ("symbol", "trade_date", "trade_type", "quantity", "price")


@dataclass
class ParsedTradeBatch:
    records: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    skipped_symbols: List[str] = field(default_factory=list)
    missing_columns: List[str] = field(default_factory=list)
    source: str = ""
    source_days: Optional[int] = None


def _add_skipped(batch: ParsedTradeBatch, symbol: str) -> None:
    if symbol and symbol not in batch.skipped_symbols:
        batch.skipped_symbols.append(symbol)


def parse_zerodha_tradebook_csv(
    content: str,
    *,
    broker_account_id: Optional[str] = None,
    source: str = "zerodha_csv",
) -> ParsedTradeBatch:
    """Parse a Zerodha tradebook CSV into candidate executions.

    Column names are matched case-insensitively. Only the columns that are
    genuinely required are mandatory; ``trade_id`` is optional and falls back
    to a deterministic fingerprint in the ingestion service.
    """
    batch = ParsedTradeBatch(source=source)
    if not content or not content.strip():
        batch.errors.append("Empty file")
        return batch

    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
    fieldnames = [str(name).strip().lower() for name in (reader.fieldnames or [])]
    batch.missing_columns = [
        column for column in ZERODHA_REQUIRED_COLUMNS if column not in fieldnames
    ]
    if batch.missing_columns:
        batch.errors.append(
            f"Missing columns: {', '.join(batch.missing_columns)}"
        )
        return batch

    for row_number, row in enumerate(reader, start=2):
        normalized_row = {
            str(key).strip().lower(): value for key, value in row.items() if key
        }
        symbol = sanitize_export_symbol(normalized_row.get("symbol"))
        try:
            trade_type = normalize_side(normalized_row.get("trade_type"))
            quantity = normalize_quantity(normalized_row.get("quantity"))
            price = normalize_price(normalized_row.get("price"))
            trade_date = coerce_trade_date(normalized_row.get("trade_date"))

            if not symbol:
                batch.errors.append(f"Row {row_number}: empty symbol")
                continue
            if trade_type is None:
                batch.errors.append(
                    f"Row {row_number}: invalid trade_type "
                    f"'{normalized_row.get('trade_type', '')}'"
                )
                _add_skipped(batch, symbol)
                continue
            if quantity is None:
                batch.errors.append(f"Row {row_number}: quantity must be > 0")
                _add_skipped(batch, symbol)
                continue
            if price is None:
                batch.errors.append(f"Row {row_number}: invalid price")
                _add_skipped(batch, symbol)
                continue
            if trade_date is None:
                batch.errors.append(f"Row {row_number}: unparseable trade_date")
                _add_skipped(batch, symbol)
                continue

            batch.records.append(
                {
                    "row_number": row_number,
                    "user_id": None,  # filled by the ingestion caller
                    "broker": "zerodha",
                    "broker_account_id": normalize_account_id(broker_account_id),
                    "symbol": symbol,
                    "isin": (normalized_row.get("isin") or "").strip() or None,
                    "trade_date": trade_date,
                    "exchange": (normalized_row.get("exchange") or "NSE").strip().upper(),
                    "segment": (normalized_row.get("segment") or "EQ").strip().upper(),
                    "series": (normalized_row.get("series") or "EQ").strip().upper(),
                    "side": trade_type,
                    "quantity": quantity,
                    "price": price,
                    "trade_id": (normalized_row.get("trade_id") or "").strip() or None,
                    "order_id": (normalized_row.get("order_id") or "").strip() or None,
                    "order_execution_time": (
                        normalized_row.get("order_execution_time") or ""
                    ).strip()
                    or None,
                    "source": source,
                }
            )
        except Exception as exc:  # noqa: BLE001 - surface the row, keep parsing
            batch.errors.append(f"Row {row_number}: {exc}")
            _add_skipped(batch, symbol)

    return batch


def map_upstox_trades(
    trades: List[Dict[str, Any]],
    *,
    broker_account_id: Optional[str] = None,
    source: str = "upstox_api",
    source_days: Optional[int] = None,
) -> ParsedTradeBatch:
    """Map Upstox API trade/order payloads into candidate executions.

    Upstox historical trades expose ``trade_id`` per execution but no order id
    and only a date (no intraday execution time). Those gaps are preserved so
    the ingestion service can decide between a broker id and a fingerprint.
    """
    batch = ParsedTradeBatch(source=source, source_days=source_days)
    for row_number, trade in enumerate(trades or [], start=1):
        if not isinstance(trade, dict):
            batch.errors.append(f"Row {row_number}: invalid trade payload")
            continue

        symbol = normalize_symbol(
            trade.get("tradingsymbol") or trade.get("symbol") or ""
        )
        if symbol.endswith("-EQ"):
            symbol = symbol[:-3]
        if symbol.endswith("-BE"):
            symbol = symbol[:-3]

        raw_time = (
            trade.get("fill_timestamp")
            or trade.get("order_execution_time")
            or trade.get("trade_timestamp")
            or trade.get("exchange_timestamp")
            or trade.get("order_timestamp")
            or trade.get("trade_date")
        )
        trade_date = coerce_trade_date(
            trade.get("trade_date") or raw_time
        )
        execution_time = None
        if isinstance(raw_time, datetime):
            execution_time = raw_time.isoformat()
        elif isinstance(raw_time, date):
            execution_time = raw_time.isoformat()
        elif raw_time:
            raw_text = str(raw_time).strip()
            execution_time = None if raw_text.upper() == "NA" else raw_text

        account_id = normalize_account_id(
            broker_account_id
            or trade.get("account_id")
            or trade.get("broker_account_id")
        )

        batch.records.append(
            {
                "row_number": row_number,
                "user_id": None,
                "broker": "upstox",
                "broker_account_id": account_id,
                "symbol": symbol,
                "isin": trade.get("isin"),
                "trade_date": trade_date,
                "exchange": (trade.get("exchange") or "NSE"),
                "segment": "EQ",
                "series": "EQ",
                "side": normalize_side(trade.get("transaction_type")),
                "quantity": normalize_quantity(trade.get("quantity")),
                "price": normalize_price(
                    trade.get("average_price")
                    if trade.get("average_price") is not None
                    else trade.get("price")
                ),
                "trade_id": str(trade.get("trade_id") or "").strip() or None,
                "order_id": str(trade.get("order_id") or "").strip() or None,
                "order_execution_time": execution_time,
                "source": source,
            }
        )
    return batch


def map_zerodha_trades(
    trades: List[Dict[str, Any]],
    *,
    broker_account_id: Optional[str] = None,
    source: str = "zerodha_api",
) -> ParsedTradeBatch:
    """Map Kite ``trades()`` output into candidate executions.

    Kite's trade payload exposes one row per fill with a stable ``trade_id``
    and an ``order_id`` that may group several fills. It does not include an
    execution timestamp, so the date is taken from the payload when present.
    """
    batch = ParsedTradeBatch(source=source)
    for row_number, trade in enumerate(trades or [], start=1):
        if not isinstance(trade, dict):
            batch.errors.append(f"Row {row_number}: invalid trade payload")
            continue
        raw_time = (
            trade.get("order_execution_time")
            or trade.get("fill_timestamp")
            or trade.get("exchange_timestamp")
            or trade.get("trade_date")
        )
        batch.records.append(
            {
                "row_number": row_number,
                "user_id": None,
                "broker": "zerodha",
                "broker_account_id": normalize_account_id(
                    broker_account_id or trade.get("account_id")
                ),
                "symbol": sanitize_export_symbol(
                    trade.get("tradingsymbol") or trade.get("symbol")
                ),
                "isin": trade.get("isin"),
                "trade_date": coerce_trade_date(raw_time),
                "exchange": trade.get("exchange") or "NSE",
                "segment": trade.get("segment") or "EQ",
                "series": trade.get("series") or "EQ",
                "side": normalize_side(trade.get("transaction_type") or trade.get("side")),
                "quantity": normalize_quantity(trade.get("quantity")),
                "price": normalize_price(
                    trade.get("average_price")
                    if trade.get("average_price") is not None
                    else trade.get("price")
                ),
                "trade_id": str(trade.get("trade_id") or "").strip() or None,
                "order_id": str(trade.get("order_id") or "").strip() or None,
                "order_execution_time": (
                    raw_time.isoformat()
                    if isinstance(raw_time, (datetime, date))
                    else (str(raw_time).strip() if raw_time else None)
                ),
                "source": source,
            }
        )
    return batch


def sanitize_export_symbol(value: Any) -> str:
    """Normalize a CSV symbol but keep broker suffixes intact.

    Zerodha tradebook exports use the plain trading symbol, but older exports
    occasionally include ``-BE``/``-EQ``. Stripping those keeps CSV and API
    ingestion comparable while remaining case-insensitive.
    """
    symbol = normalize_symbol(value)
    for suffix in ("-EQ", "-BE"):
        if symbol.endswith(suffix):
            return symbol[: -len(suffix)]
    return symbol
