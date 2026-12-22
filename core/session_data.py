"""Session data management framework for unified data loading/storing/purging."""

from __future__ import annotations

import csv
import io
import json
import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from db.database import SessionLocal
from db.models import EntryLevel, EntryStrategy, SessionHolding

if TYPE_CHECKING:
    from core.runtime.session_registry import SessionContext

logger = logging.getLogger("tradecraftx.session_data")


class SessionDataManager:
    """
    Unified manager for session-scoped data (holdings, order history, entry strategies).
    
    Data flow:
    - First page visit: Fetch from broker → Store in DB
    - Subsequent visits: Load from DB (fast)
    - Refresh button: Fetch from broker → Store in DB (upsert)
    - Session close: Purge from DB
    """

    def __init__(self, context: "SessionContext"):
        self.context = context

    @property
    def user_id(self) -> Optional[int]:
        return getattr(self.context, 'user_record_id', None)

    @property
    def session_id(self) -> Optional[str]:
        return getattr(self.context, 'session_id', None)

    @property
    def broker_name(self) -> Optional[str]:
        return getattr(self.context, 'broker_name', None)

    @property
    def broker_user_id(self) -> Optional[str]:
        return getattr(self.context, 'broker_user_id', None)

    def has_broker(self) -> bool:
        return getattr(self.context, 'broker', None) is not None

    def get_broker(self):
        return getattr(self.context, 'broker', None)

    def get_session_cache(self):
        return getattr(self.context, 'session_cache', None)

    # ==================== Holdings ====================

    def load_holdings(self) -> List[Dict[str, Any]]:
        """Load holdings from DB. Returns empty list if none found."""
        if not self.session_id:
            return []
        
        db = SessionLocal()
        try:
            holdings = db.query(SessionHolding).filter(
                SessionHolding.session_id == self.session_id
            ).all()
            
            return [
                {
                    "symbol": h.symbol,
                    "exchange": h.exchange,
                    "quantity": h.quantity,
                    "average_price": h.average_price,
                    "last_price": h.last_price,
                    "invested": h.invested,
                    "pnl": h.pnl,
                    "pnl_pct": h.pnl_pct,
                    "quality": h.quality,
                    "isin": h.isin,
                    "fetched_at": h.fetched_at.isoformat() if h.fetched_at else None,
                }
                for h in holdings
            ]
        finally:
            db.close()

    def store_holdings(self, holdings: List[Dict[str, Any]]) -> int:
        """Store holdings to DB (upsert). Returns count of stored holdings."""
        if not self.session_id or not self.user_id:
            return 0
        
        db = SessionLocal()
        try:
            db.query(SessionHolding).filter(
                SessionHolding.session_id == self.session_id
            ).delete()
            
            for h in holdings:
                symbol = (h.get("symbol") or "").strip().upper()
                if not symbol:
                    continue
                db.add(SessionHolding(
                    user_id=self.user_id,
                    session_id=self.session_id,
                    symbol=symbol,
                    exchange=h.get("exchange", "NSE"),
                    quantity=h.get("quantity", 0),
                    average_price=h.get("average_price", 0.0),
                    last_price=h.get("last_price"),
                    invested=h.get("invested"),
                    pnl=h.get("pnl"),
                    pnl_pct=h.get("pnl_pct"),
                    quality=h.get("quality"),
                    isin=h.get("isin"),
                ))
            
            db.commit()
            logger.info(f"Stored {len(holdings)} holdings for session {self.session_id}")
            return len(holdings)
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to store holdings: {e}")
            raise
        finally:
            db.close()

    def fetch_holdings(self) -> List[Dict[str, Any]]:
        """Fetch holdings from broker. Returns raw broker response."""
        if not self.has_broker():
            return []
        return self.get_broker().get_holdings() or []

    def refresh_holdings(self) -> List[Dict[str, Any]]:
        """Fetch from broker and store in DB. Returns refreshed holdings."""
        holdings = self.fetch_holdings()
        if holdings:
            self.store_holdings(holdings)
            cache = self.get_session_cache()
            if cache:
                cache.holdings = holdings
        return holdings

    def load_or_refresh_holdings(self) -> List[Dict[str, Any]]:
        """Load from DB if available, otherwise fetch from broker."""
        cached = self.load_holdings()
        if cached:
            cache = self.get_session_cache()
            if cache:
                cache.holdings = cached
            return cached
        return self.refresh_holdings()

    def purge_holdings(self) -> int:
        """Delete holdings from DB for this session."""
        if not self.session_id:
            return 0
        
        db = SessionLocal()
        try:
            count = db.query(SessionHolding).filter(
                SessionHolding.session_id == self.session_id
            ).delete()
            db.commit()
            logger.info(f"Purged {count} holdings for session {self.session_id}")
            return count
        finally:
            db.close()

    # ==================== Order History ====================

    def load_order_history(self) -> List[Dict[str, Any]]:
        """Load broker-account order history from DB."""
        if not self.user_id:
            return []

        from core.services.trade_history_ingestion import load_trades_for_account

        db = SessionLocal()
        try:
            result = load_trades_for_account(
                db,
                user_id=self.user_id,
                broker=self.broker_name,
                broker_account_id=self.broker_user_id,
                descending=False,
            )

            if result:
                source = result[0].get("source", "unknown")
                cache = self.get_session_cache()
                if cache:
                    cache.set_order_history(result, source=source)

            return result
        finally:
            db.close()

    def store_order_history(self, trades: List[Dict[str, Any]], source: str) -> int:
        """Persist order history through the common account-scoped ingestion path."""
        if not self.user_id or not self.broker_name:
            return 0

        from core.services.trade_history_ingestion import persist_trades

        db = SessionLocal()
        try:
            result = persist_trades(
                db,
                user_id=self.user_id,
                broker=self.broker_name,
                broker_account_id=self.broker_user_id,
                trades=trades,
                source=source,
                session_id=self.session_id,
            )
            db.commit()
            logger.info(
                "Stored %d trades for account %s (inserted=%d, duplicate=%d)",
                result["records_valid"],
                self.broker_user_id,
                result["records_inserted"],
                result["records_duplicate"],
            )
            return result["records_valid"]
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to store order history: {e}")
            raise
        finally:
            db.close()

    def fetch_order_history(self) -> tuple[List[Dict[str, Any]], str]:
        """Fetch order history from broker. Returns (trades, source)."""
        if not self.has_broker():
            return [], "none"

        from core.services.trade_history_parsers import (
            map_upstox_trades,
            map_zerodha_trades,
            parse_zerodha_tradebook_csv,
        )

        broker = self.get_broker()
        if self.broker_name == "upstox":
            batch = map_upstox_trades(
                broker.trades() or [],
                broker_account_id=self.broker_user_id,
                source="upstox_api",
            )
            return batch.records, "upstox_api"

        elif self.broker_name == "zerodha":
            raw = None
            if hasattr(broker, "trades"):
                raw = broker.trades()
            if isinstance(raw, str):
                batch = parse_zerodha_tradebook_csv(
                    raw,
                    broker_account_id=self.broker_user_id,
                    source="zerodha_api",
                )
            elif raw:
                batch = map_zerodha_trades(
                    raw,
                    broker_account_id=self.broker_user_id,
                    source="zerodha_api",
                )
            else:
                return [], "none"
            return batch.records, "zerodha_api"

        return [], "none"

    def store_order_history_differential(self, trades: List[Dict[str, Any]], source: str) -> int:
        """Store new order history entries. Differential mode is now idempotent.

        Kept for backwards compatibility; the common ingestion service already
        deduplicates at execution level, so a differential insert and a full
        upsert are the same operation.
        """
        return self.store_order_history(trades, source)

    def refresh_order_history(self, differential: bool = False) -> tuple[List[Dict[str, Any]], str]:
        """Fetch from broker and store in DB. Returns (trades, source)."""
        trades, source = self.fetch_order_history()
        if trades:
            if differential:
                self.store_order_history_differential(trades, source)
            else:
                self.store_order_history(trades, source)
            # Reload the full account history so partial fetch windows never
            # hide executions already stored for the same broker account.
            self.load_order_history()
        return trades, source

    def purge_order_history(self) -> int:
        """Retain persisted trade history.

        Trade history is owned by the stable broker account and must survive
        session eviction. Only the in-memory cache is cleared here; no
        historical execution is deleted.
        """
        cache = self.get_session_cache()
        if cache:
            cache.clear_order_history()
        logger.info(
            "Order history purge skipped for session %s: persisted broker-account "
            "trade history is retained",
            self.session_id,
        )
        return 0

    # ==================== Entry Strategies ====================

    def load_entry_strategies(self) -> List[Dict[str, Any]]:
        """Load entry strategies from DB."""
        if not self.user_id:
            return []
        
        db = SessionLocal()
        try:
            strategies = db.query(EntryStrategy).filter(
                EntryStrategy.user_id == self.user_id,
                EntryStrategy.broker == self.broker_name,
            )
            if self.broker_user_id:
                strategies = strategies.filter(EntryStrategy.broker_user_id == self.broker_user_id)
            
            strategies = strategies.all()
            
            result = []
            for s in strategies:
                levels = db.query(EntryLevel).filter(
                    EntryLevel.strategy_id == s.id
                ).order_by(EntryLevel.level_no).all()
                
                result.append({
                    "id": s.id,
                    "symbol": s.symbol,
                    "exchange": s.exchange,
                    "allocated": s.allocated,
                    "quality": s.quality,
                    "dynamic_averaging_enabled": s.dynamic_averaging_enabled,
                    "averaging_rules": self._parse_json(s.averaging_rules_json),
                    "levels": [
                        {
                            "level_no": l.level_no,
                            "price": l.price,
                            "is_active": l.is_active,
                        }
                        for l in levels
                    ],
                    "created_at": s.created_at.isoformat() if s.created_at else None,
                    "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                })
            
            cache = self.get_session_cache()
            if cache:
                cache.entry_levels = result
            
            return result
        finally:
            db.close()

    def store_entry_strategies(self, strategies: List[Dict[str, Any]]) -> int:
        """Store entry strategies to DB (upsert)."""
        if not self.user_id:
            return 0
        
        db = SessionLocal()
        try:
            existing = db.query(EntryStrategy).filter(
                EntryStrategy.user_id == self.user_id,
                EntryStrategy.broker == self.broker_name,
            )
            if self.broker_user_id:
                existing = existing.filter(EntryStrategy.broker_user_id == self.broker_user_id)
            
            existing_strategies = existing.all()
            existing_ids = [s.id for s in existing_strategies]
            
            if existing_ids:
                db.query(EntryLevel).filter(
                    EntryLevel.strategy_id.in_(existing_ids)
                ).delete(synchronize_session=False)
                db.query(EntryStrategy).filter(
                    EntryStrategy.id.in_(existing_ids)
                ).delete(synchronize_session=False)
            
            for strat in strategies:
                strategy = EntryStrategy(
                    user_id=self.user_id,
                    symbol=strat.get("symbol", "").upper(),
                    exchange=strat.get("exchange", "NSE"),
                    broker=self.broker_name,
                    broker_user_id=self.broker_user_id,
                    allocated=strat.get("allocated"),
                    quality=strat.get("quality"),
                    dynamic_averaging_enabled=strat.get("dynamic_averaging_enabled", False),
                    averaging_rules_json=json.dumps(strat.get("averaging_rules", {})) if strat.get("averaging_rules") else None,
                )
                db.add(strategy)
                db.flush()
                
                for level in strat.get("levels", []):
                    db.add(EntryLevel(
                        strategy_id=strategy.id,
                        level_no=level.get("level_no", 1),
                        price=level.get("price", 0),
                        is_active=level.get("is_active", True),
                    ))
            
            db.commit()
            logger.info(f"Stored {len(strategies)} entry strategies for session {self.session_id}")
            return len(strategies)
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to store entry strategies: {e}")
            raise
        finally:
            db.close()

    def export_strategies_csv(self) -> str:
        """Export entry strategies to CSV format."""
        strategies = self.load_entry_strategies()
        
        output = io.StringIO()
        writer = csv.writer(output)
        
        writer.writerow([
            "symbol", "exchange", "allocated", "quality", "dynamic_averaging",
            "level_1_price", "level_1_active", "level_2_price", "level_2_active",
            "level_3_price", "level_3_active", "level_4_price", "level_4_active",
            "level_5_price", "level_5_active",
        ])
        
        for s in strategies:
            levels = s.get("levels", [])
            row = [
                s.get("symbol", ""),
                s.get("exchange", "NSE"),
                s.get("allocated", ""),
                s.get("quality", ""),
                "Y" if s.get("dynamic_averaging_enabled") else "N",
            ]
            
            for i in range(1, 6):
                level = next((l for l in levels if l.get("level_no") == i), None)
                if level:
                    row.append(level.get("price", ""))
                    row.append("Y" if level.get("is_active", True) else "N")
                else:
                    row.extend(["", ""])
            
            writer.writerow(row)
        
        return output.getvalue()

    def purge_entry_strategies(self) -> int:
        """Delete entry strategies from DB for this session scope."""
        if not self.user_id:
            return 0
        
        db = SessionLocal()
        try:
            strategies = db.query(EntryStrategy).filter(
                EntryStrategy.user_id == self.user_id,
                EntryStrategy.broker == self.broker_name,
            )
            if self.broker_user_id:
                strategies = strategies.filter(EntryStrategy.broker_user_id == self.broker_user_id)
            
            strategies = strategies.all()
            count = len(strategies)
            
            if strategies:
                strategy_ids = [s.id for s in strategies]
                db.query(EntryLevel).filter(
                    EntryLevel.strategy_id.in_(strategy_ids)
                ).delete(synchronize_session=False)
                db.query(EntryStrategy).filter(
                    EntryStrategy.id.in_(strategy_ids)
                ).delete(synchronize_session=False)
                db.commit()
            
            logger.info(f"Purged {count} entry strategies for session {self.session_id}")
            return count
        finally:
            db.close()

    # ==================== Bulk Operations ====================

    def purge_all(self) -> Dict[str, int]:
        """Purge all session data from DB. Returns counts of purged records."""
        return {
            "holdings": self.purge_holdings(),
            "order_history": self.purge_order_history(),
            "entry_strategies": self.purge_entry_strategies(),
        }

    def load_all(self) -> Dict[str, Any]:
        """Load all session data from DB."""
        return {
            "holdings": self.load_holdings(),
            "order_history": self.load_order_history(),
            "entry_strategies": self.load_entry_strategies(),
        }

    @staticmethod
    def _parse_json(value: Optional[str]) -> Optional[Dict]:
        """Parse JSON string to dict."""
        if not value:
            return None
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return None
