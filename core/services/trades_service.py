"""Trades service for managing user trades and readiness checks."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Dict, List, Optional

from core.services.market_data_repository import (
    MarketDataRepository,
)
from core.services.market_data_repository import (
    get_repository as get_market_repo,
)
from core.services.trade_history_parsers import (
    map_upstox_trades,
    parse_zerodha_tradebook_csv,
)
from core.services.trades_repository import TradesRepository, get_repository

LOGGER = logging.getLogger("tradecraftx.trades_service")


class TradesService:
    def __init__(
        self,
        repo: Optional[TradesRepository] = None,
        market_repo: Optional[MarketDataRepository] = None,
    ):
        self._repo = repo or get_repository()
        self._market_repo = market_repo or get_market_repo()

    def get_readiness(
        self,
        user_id: int,
        broker: str,
        holdings_symbols: List[str],
        broker_account_id: Optional[str] = None,
    ) -> Dict:
        market_data_ready = True
        trades_ready = True
        blocking_reason: Optional[str] = None

        missing_cmp = []
        missing_candles = []
        missing_trades = []

        if holdings_symbols:
            quotes = self._market_repo.get_quotes_for_symbols(holdings_symbols)
            for sym in holdings_symbols:
                quote = quotes.get(sym)
                if not quote or quote.get("cmp") is None:
                    missing_cmp.append(sym)

            from core.market_data.ohlcv_store import ensure_ohlcv
            ensure_ohlcv(holdings_symbols, days=200)
            candles = self._market_repo.get_candles_for_symbols(
                holdings_symbols, days=200
            )
            for sym in holdings_symbols:
                if not candles.get(sym) or len(candles.get(sym, [])) < 200:
                    missing_candles.append(sym)

        from_date = (date.today() - timedelta(days=400)).strftime("%Y-%m-%d")
        trade_count = self._repo.get_trade_count(
            user_id,
            broker,
            from_date,
            broker_account_id=broker_account_id,
        )

        if trade_count == 0:
            trades_ready = False
            missing_trades = holdings_symbols
            if broker == "upstox":
                blocking_reason = "TRADES_SYNC_REQUIRED"
            else:
                blocking_reason = "TRADEBOOK_NOT_UPLOADED"

        if missing_cmp or missing_candles:
            market_data_ready = False
            if not blocking_reason:
                blocking_reason = "MARKET_DATA_MISSING"

        ready_to_analyze = market_data_ready and trades_ready

        return {
            "broker": broker,
            "market_data_ready": market_data_ready,
            "trades_ready": trades_ready,
            "ready_to_analyze": ready_to_analyze,
            "blocking_reason": blocking_reason,
            "missing": {
                "cmp": missing_cmp,
                "candles": missing_candles,
                "trades": missing_trades,
            },
        }

    def sync_upstox_trades(
        self,
        user_id: int,
        broker,
        days: int = 400,
        broker_account_id: Optional[str] = None,
    ) -> Dict:
        account = broker_account_id or getattr(broker, "broker_user_id", None)
        broker_trades = broker.trades(days=days) or []
        batch = map_upstox_trades(
            broker_trades,
            broker_account_id=account,
            source="upstox_api",
            source_days=days,
        )
        result = self._repo.ingest_trades(
            user_id=user_id,
            broker="upstox",
            broker_account_id=account,
            trades=batch.records,
            source="upstox_api",
            skipped_symbols=batch.skipped_symbols,
            parser_errors=batch.errors,
        )
        symbols_covered = len(
            {t["symbol"] for t in batch.records if t.get("symbol")}
        )
        return {
            "rows_ingested": result["records_valid"],
            "symbols_covered": symbols_covered,
            "errors": result["errors"],
            **result,
        }

    def upload_zerodha_tradebook(
        self,
        user_id: int,
        file_content: str,
        broker_account_id: Optional[str] = None,
    ) -> Dict:
        batch = parse_zerodha_tradebook_csv(
            file_content,
            broker_account_id=broker_account_id,
        )
        if batch.missing_columns:
            return {
                "rows_ingested": 0,
                "symbols_covered": 0,
                "errors": batch.errors,
                "records_received": 0,
                "records_valid": 0,
                "records_inserted": 0,
                "records_updated": 0,
                "records_duplicate": 0,
                "records_rejected": 0,
                "records_ambiguous": 0,
                "warnings": [],
                "skipped_symbols": [],
                "source": "zerodha_csv",
                "broker_account": broker_account_id,
            }

        result = self._repo.ingest_trades(
            user_id=user_id,
            broker="zerodha",
            broker_account_id=broker_account_id,
            trades=batch.records,
            source="zerodha_csv",
            skipped_symbols=batch.skipped_symbols,
            parser_errors=batch.errors,
        )
        symbols_covered = len(
            {t["symbol"] for t in batch.records if t.get("symbol")}
        )
        return {
            "rows_ingested": result["records_valid"],
            "symbols_covered": symbols_covered,
            "errors": result["errors"],
            **result,
        }

    def get_trades_for_symbols(
        self,
        user_id: int,
        broker: str,
        symbols: List[str],
        broker_account_id: Optional[str] = None,
    ) -> List[Dict]:
        from_date = (date.today() - timedelta(days=400)).strftime("%Y-%m-%d")
        return self._repo.get_trades_for_user(
            user_id,
            broker,
            from_date,
            symbols=symbols,
            broker_account_id=broker_account_id,
        )


def get_trades_service() -> TradesService:
    return TradesService()
