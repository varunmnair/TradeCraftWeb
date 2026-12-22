"""Trades repository for persisting normalized trade data."""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from core.services.trade_history_ingestion import (
    load_trades_for_account,
    persist_trades,
)
from db.database import SessionLocal
from db.models import UserTrade

LOGGER = logging.getLogger("tradecraftx.trades")


class TradesRepository:
    def __init__(self, db: Session):
        self._db = db

    def upsert_trades(
        self,
        trades: List[Dict],
        *,
        broker_account_id: Optional[str] = None,
    ) -> int:
        """Persist trades through the common ingestion path.

        Returns the number of candidate records processed, preserving the
        historical return contract used by callers.
        """
        grouped: Dict[tuple, List[Dict]] = {}
        for trade in trades:
            key = (
                trade.get("user_id"),
                trade.get("broker"),
                broker_account_id or trade.get("broker_account_id"),
            )
            grouped.setdefault(key, []).append(trade)

        processed = 0
        for (user_id, broker, account), records in grouped.items():
            if not user_id or not broker:
                LOGGER.warning("Skipping trades without user_id/broker: %d", len(records))
                continue
            result = persist_trades(
                self._db,
                user_id=user_id,
                broker=broker,
                broker_account_id=account,
                trades=records,
                source=records[0].get("source", "unknown"),
            )
            processed += result["records_received"]
        self._db.commit()
        return processed

    def ingest_trades(
        self,
        *,
        user_id: int,
        broker: str,
        broker_account_id: Optional[str],
        trades: List[Dict],
        source: str,
        skipped_symbols: Optional[List[str]] = None,
        parser_errors: Optional[List[str]] = None,
    ) -> Dict:
        """Persist a batch and return the structured import result."""
        result = persist_trades(
            self._db,
            user_id=user_id,
            broker=broker,
            broker_account_id=broker_account_id,
            trades=trades,
            source=source,
            skipped_symbols=skipped_symbols,
            parser_errors=parser_errors,
        )
        self._db.commit()
        return result

    def get_trades_for_user(
        self,
        user_id: int,
        broker: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        symbols: Optional[List[str]] = None,
        broker_account_id: Optional[str] = None,
    ) -> List[Dict]:
        trades = load_trades_for_account(
            self._db,
            user_id=user_id,
            broker=broker,
            broker_account_id=broker_account_id,
            symbols=symbols,
            descending=False,
        )
        if from_date:
            trades = [t for t in trades if (t.get("trade_date") or "") >= from_date]
        if to_date:
            trades = [t for t in trades if (t.get("trade_date") or "") <= to_date]
        return trades

    def get_trade_count(
        self,
        user_id: int,
        broker: str,
        from_date: Optional[str] = None,
        broker_account_id: Optional[str] = None,
    ) -> int:
        from core.services.trade_history_ingestion import query_trades_for_account

        query = query_trades_for_account(
            self._db,
            user_id=user_id,
            broker=broker,
            broker_account_id=broker_account_id,
        )
        if from_date:
            query = query.filter(UserTrade.trade_date >= from_date)
        return query.count()

    def get_latest_trade_date(
        self,
        user_id: int,
        broker: str,
        broker_account_id: Optional[str] = None,
    ) -> Optional[str]:
        from core.services.trade_history_ingestion import query_trades_for_account

        query = query_trades_for_account(
            self._db,
            user_id=user_id,
            broker=broker,
            broker_account_id=broker_account_id,
        )
        return query.with_entities(func.max(UserTrade.trade_date)).scalar()

    def get_symbols_with_trades(
        self,
        user_id: int,
        broker: str,
        broker_account_id: Optional[str] = None,
    ) -> List[str]:
        from core.services.trade_history_ingestion import query_trades_for_account

        query = query_trades_for_account(
            self._db,
            user_id=user_id,
            broker=broker,
            broker_account_id=broker_account_id,
        )
        return [row[0] for row in query.with_entities(UserTrade.symbol).distinct().all()]


def get_repository() -> TradesRepository:
    db = SessionLocal()
    return TradesRepository(db)
