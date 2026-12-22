"""Phase 2: durable persistence, cache consistency and source adapters."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import db.database as database
from core.runtime.session_registry import SessionRegistry
from core.services.trade_history_ingestion import (
    load_trades_for_account,
    persist_trades,
)
from core.services.trade_history_parsers import (
    map_upstox_trades,
    parse_zerodha_tradebook_csv,
)
from core.services.trades_repository import TradesRepository
from core.services.trades_service import TradesService
from db.database import Base
from db.models import UserTrade

USER_ID = 90500


def _file_factory(tmp_path):
    db_path = tmp_path / "persistent_trades.db"
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def _seed_trade(factory, *, account="ACC1", trade_id="T1", session_id=None):
    with factory() as db:
        result = persist_trades(
            db,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id=account,
            trades=[
                {
                    "row_number": 2,
                    "symbol": "INFY",
                    "trade_date": "2025-01-02",
                    "side": "BUY",
                    "quantity": 10,
                    "price": 1500.0,
                    "trade_id": trade_id,
                    "order_id": "O1",
                    "order_execution_time": "2025-01-02 10:00:00",
                    "source": "zerodha_csv",
                }
            ],
            source="zerodha_csv",
            session_id=session_id,
        )
        db.commit()
        return result


class FakeCache:
    def __init__(self):
        self.trades = None
        self.source = None

    def set_order_history(self, trades, source=None):
        self.trades = trades
        self.source = source


class FakeRegistry:
    def __init__(self):
        self.calls = []

    def refresh_trade_history_for_account(self, **kwargs):
        self.calls.append(kwargs)
        return 0


class TestDurability:
    def test_trade_survives_application_restart(self, tmp_path):
        engine, factory = _file_factory(tmp_path)
        first = _seed_trade(factory, session_id="OLD_SESSION")
        assert first["records_inserted"] == 1

        # Simulate a process restart: drop every in-memory object, reopen the
        # same on-disk database through a brand new engine and session factory.
        engine.dispose()
        reopened_engine, reopened_factory = _file_factory(tmp_path)
        with reopened_factory() as db:
            trades = load_trades_for_account(
                db,
                user_id=USER_ID,
                broker="zerodha",
                broker_account_id="ACC1",
            )
            stored_session_id = db.query(UserTrade.session_id).scalar()

        assert len(trades) == 1
        assert trades[0]["trade_id"] == "T1"
        assert stored_session_id == "OLD_SESSION"
        reopened_engine.dispose()

    def test_new_session_reads_history_without_rewriting_ownership(self, tmp_path):
        engine, factory = _file_factory(tmp_path)
        _seed_trade(factory, session_id="ORIGINAL_SESSION")

        with factory() as db:
            trades = load_trades_for_account(
                db,
                user_id=USER_ID,
                broker="zerodha",
                broker_account_id="ACC1",
            )
            row = db.query(UserTrade).one()

        assert trades[0]["symbol"] == "INFY"
        # Reading through a recreated session must never reassign the row.
        assert row.session_id == "ORIGINAL_SESSION"
        assert row.broker_account_id == "ACC1"
        engine.dispose()

    def test_broker_account_isolation_survives_restart(self, tmp_path):
        engine, factory = _file_factory(tmp_path)
        _seed_trade(factory, account="ACC1", trade_id="SAME")
        _seed_trade(factory, account="ACC2", trade_id="SAME")
        engine.dispose()

        reopened_engine, reopened_factory = _file_factory(tmp_path)
        with reopened_factory() as db:
            acc1 = load_trades_for_account(
                db, user_id=USER_ID, broker="zerodha", broker_account_id="ACC1"
            )
            acc2 = load_trades_for_account(
                db, user_id=USER_ID, broker="zerodha", broker_account_id="ACC2"
            )

        assert [trade["broker_account"] for trade in acc1] == ["ACC1"]
        assert [trade["broker_account"] for trade in acc2] == ["ACC2"]
        reopened_engine.dispose()


class TestCacheConsistency:
    def test_refresh_updates_only_the_ingested_broker_account(self, tmp_path, monkeypatch):
        engine, factory = _file_factory(tmp_path)
        _seed_trade(factory, account="ACC1", trade_id="T1")
        monkeypatch.setattr(database, "SessionLocal", factory)

        registry = SessionRegistry(
            session_factory=factory, session_manager=MagicMock()
        )
        matching_cache = FakeCache()
        other_account_cache = FakeCache()
        other_broker_cache = FakeCache()
        registry._records = {
            "S_MATCH": SimpleNamespace(
                session_id="S_MATCH",
                user_record_id=USER_ID,
                broker_name="zerodha",
                broker_user_id="ACC1",
                session_cache=matching_cache,
            ),
            "S_OTHER_ACCOUNT": SimpleNamespace(
                session_id="S_OTHER_ACCOUNT",
                user_record_id=USER_ID,
                broker_name="zerodha",
                broker_user_id="ACC2",
                session_cache=other_account_cache,
            ),
            "S_OTHER_BROKER": SimpleNamespace(
                session_id="S_OTHER_BROKER",
                user_record_id=USER_ID,
                broker_name="upstox",
                broker_user_id="ACC1",
                session_cache=other_broker_cache,
            ),
        }

        refreshed = registry.refresh_trade_history_for_account(
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
        )

        assert refreshed == 1
        assert [trade["trade_id"] for trade in matching_cache.trades] == ["T1"]
        assert other_account_cache.trades is None
        assert other_broker_cache.trades is None
        engine.dispose()


class TestSourceAdapters:
    def test_valid_zerodha_csv_maps_execution_fields(self):
        batch = parse_zerodha_tradebook_csv(
            "symbol,isin,trade_date,exchange,segment,series,trade_type,quantity,"
            "price,trade_id,order_id,order_execution_time\n"
            "INFY-EQ,INE009A01021,2025-01-02,NSE,EQ,EQ,buy,10,1500.25,T1,O1,"
            "2025-01-02 10:00:00\n",
            broker_account_id="ACC1",
        )

        assert not batch.errors
        record = batch.records[0]
        assert record["symbol"] == "INFY"
        assert record["side"] == "BUY"
        assert record["quantity"] == 10
        assert record["price"] == 1500.25
        assert record["trade_date"] == "2025-01-02"
        assert record["trade_id"] == "T1"
        assert record["order_execution_time"] == "2025-01-02 10:00:00"

    def test_invalid_zerodha_csv_rows_are_reported_not_converted(self):
        batch = parse_zerodha_tradebook_csv(
            "symbol,trade_date,trade_type,quantity,price,trade_id\n"
            "INFY,2025-01-02,BUY,0,1500,T1\n"
            "TCS,not-a-date,BUY,5,3000,T2\n"
            "SBIN,2025-01-02,HOLD,5,800,T3\n"
            "RELIANCE,2025-01-02,SELL,5,-1,T4\n",
            broker_account_id="ACC1",
        )

        assert batch.records == []
        assert len(batch.errors) == 4
        assert batch.skipped_symbols == ["INFY", "TCS", "SBIN", "RELIANCE"]
        assert all(error.startswith("Row ") for error in batch.errors)

    def test_missing_zerodha_columns_is_a_batch_error(self):
        batch = parse_zerodha_tradebook_csv("symbol,quantity,price\nINFY,10,1500")

        assert batch.records == []
        assert batch.missing_columns
        assert any("Missing columns" in error for error in batch.errors)

    def test_upstox_api_trades_are_mapped_to_normalized_executions(self):
        batch = map_upstox_trades(
            [
                {
                    "trade_id": "U1",
                    "tradingsymbol": "INFY-EQ",
                    "transaction_type": "buy",
                    "quantity": 10,
                    "price": 1500.5,
                    "trade_date": "2025-01-02",
                    "exchange": "NSE",
                    "isin": "INE009A01021",
                }
            ],
            broker_account_id="UACC",
            source_days=100,
        )

        assert not batch.errors
        record = batch.records[0]
        assert record["broker"] == "upstox"
        assert record["broker_account_id"] == "UACC"
        assert record["symbol"] == "INFY"
        assert record["side"] == "BUY"
        assert record["quantity"] == 10
        assert record["price"] == 1500.5
        assert record["trade_date"] == "2025-01-02"
        assert record["trade_id"] == "U1"
        assert record["order_id"] is None
        assert record["order_execution_time"] == "2025-01-02"

    def test_upstox_service_fetch_is_idempotent_and_uses_common_ingestion(
        self, db_session
    ):
        class FakeBroker:
            broker_user_id = "UACC"

            def trades(self, days=400):
                return [
                    {
                        "trade_id": "U1",
                        "tradingsymbol": "INFY-EQ",
                        "transaction_type": "BUY",
                        "quantity": 10,
                        "price": 1500.0,
                        "trade_date": "2025-01-02",
                        "exchange": "NSE",
                    }
                ]

        service = TradesService(TradesRepository(db_session))
        first = service.sync_upstox_trades(USER_ID, FakeBroker(), days=100)
        second = service.sync_upstox_trades(USER_ID, FakeBroker(), days=100)
        db_session.flush()

        assert first["rows_ingested"] == 1
        assert first["records_inserted"] == 1
        assert second["rows_ingested"] == 1
        assert second["records_inserted"] == 0
        assert second["records_duplicate"] == 1
        assert db_session.query(UserTrade).count() == 1
        assert db_session.query(UserTrade).one().broker_account_id == "UACC"


class TestExistingAnalyticsUnchanged:
    def test_holdings_age_and_weighted_roi_are_unchanged_for_scoped_history(
        self, tmp_path, monkeypatch
    ):
        import core.holdings as holdings_module

        engine, factory = _file_factory(tmp_path)
        today = date.today()
        ten_days_ago = today - timedelta(days=10)
        trade_date = ten_days_ago.strftime("%Y-%m-%d")

        # The selected account owns the only acquisition that matters.
        _seed_custom_trade(
            factory,
            account="ACC1",
            symbol="INFY",
            trade_date=trade_date,
            quantity=10,
            price=100.0,
        )
        # A different account must not influence this account's analytics.
        _seed_custom_trade(
            factory,
            account="ACC2",
            symbol="INFY",
            trade_date=(today - timedelta(days=30)).strftime("%Y-%m-%d"),
            quantity=10,
            price=100.0,
        )
        monkeypatch.setattr(holdings_module, "SessionLocal", factory)

        class FakeBroker:
            def get_holdings(self):
                return [
                    {
                        "tradingsymbol": "INFY",
                        "exchange": "NSE",
                        "quantity": 10,
                        "t1_quantity": 0,
                        "average_price": 100.0,
                        "last_price": 110.0,
                    }
                ]

        class FakeCmpManager:
            def get_cmp(self, exchange, symbol):
                return 110.0

        analyzer = holdings_module.HoldingsAnalyzer("ACC1", "zerodha", USER_ID)
        results = analyzer.analyze_holdings(FakeBroker(), FakeCmpManager())

        assert len(results) == 1
        row = results[0]
        assert row["invested"] == 1000.0
        assert row["profit"] == 100.0
        assert row["profit_pct"] == 10.0
        assert row["age"] == 10
        assert row["roi_per_day"] == 1.0
        assert row["profit_per_day"] == 10.0
        assert row["weighted_roi"] == 1.0
        assert row["age_reason"] is None
        engine.dispose()


def _seed_custom_trade(
    factory,
    *,
    account,
    symbol,
    trade_date,
    quantity,
    price,
):
    with factory() as db:
        persist_trades(
            db,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id=account,
            trades=[
                {
                    "symbol": symbol,
                    "trade_date": trade_date,
                    "side": "BUY",
                    "quantity": quantity,
                    "price": price,
                    "trade_id": f"{account}-{symbol}-{trade_date}",
                    "source": "zerodha_csv",
                }
            ],
            source="zerodha_csv",
        )
        db.commit()


@pytest.mark.parametrize("trade_id", [None, "T1"])
def test_fingerprint_and_broker_identity_are_both_stable(db_session, trade_id):
    first = persist_trades(
        db_session,
        user_id=USER_ID,
        broker="zerodha",
        broker_account_id="ACC1",
        trades=[
            {
                "symbol": "INFY",
                "trade_date": "2025-01-02",
                "side": "BUY",
                "quantity": 10,
                "price": 1500.0,
                "trade_id": trade_id,
                "source": "zerodha_csv",
            }
        ],
        source="zerodha_csv",
    )
    second = persist_trades(
        db_session,
        user_id=USER_ID,
        broker="zerodha",
        broker_account_id="ACC1",
        trades=[
            {
                "symbol": "INFY",
                "trade_date": "2025-01-02",
                "side": "BUY",
                "quantity": 10,
                "price": 1500.0,
                "trade_id": trade_id,
                "source": "zerodha_api",
            }
        ],
        source="zerodha_api",
    )

    assert first["records_inserted"] == 1
    assert second["records_inserted"] == 0
    assert second["records_duplicate"] == 1
