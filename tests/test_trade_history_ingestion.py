"""Phase 2: broker-account trade history ingestion and retrieval."""

from __future__ import annotations

from core.services.trade_history_ingestion import (
    load_trades_for_account,
    persist_trades,
    query_trades_for_account,
)
from core.services.trade_history_normalization import (
    IDENTITY_AMBIGUOUS,
    IDENTITY_BROKER_EXECUTION,
    IDENTITY_FINGERPRINT,
    OWNERSHIP_LEGACY_UNVERIFIED,
)
from core.services.trade_history_parsers import (
    map_zerodha_trades,
    parse_zerodha_tradebook_csv,
)
from db.models import BrokerConnection, UserTrade

USER_ID = 90210


def make_trade(**overrides):
    trade = {
        "row_number": 2,
        "symbol": "INFY",
        "trade_date": "2025-01-02",
        "side": "BUY",
        "quantity": 10,
        "price": 1500.0,
        "trade_id": "T1",
        "order_id": "O1",
        "order_execution_time": "2025-01-02T10:00:00",
        "source": "zerodha_csv",
    }
    trade.update(overrides)
    return trade


def ingest(
    db_session,
    trades,
    *,
    account="ACC1",
    broker="zerodha",
    source="zerodha_csv",
    parser_errors=None,
):
    return persist_trades(
        db_session,
        user_id=USER_ID,
        broker=broker,
        broker_account_id=account,
        trades=trades,
        source=source,
        parser_errors=parser_errors,
    )


class TestExecutionIdentity:
    def test_broker_trade_id_is_preferred(self, db_session):
        result = ingest(db_session, [make_trade()])
        db_session.flush()

        row = db_session.query(UserTrade).one()
        assert result["records_inserted"] == 1
        assert row.execution_identity == "bid:T1"
        assert row.identity_confidence == IDENTITY_BROKER_EXECUTION
        assert row.ownership_status == "VERIFIED"
        assert row.broker_account_id == "ACC1"

    def test_fingerprint_fallback_is_stable_and_flagged(self, db_session):
        trade = make_trade(trade_id=None, order_id=None)
        result = ingest(db_session, [trade, dict(trade)])
        db_session.flush()

        row = db_session.query(UserTrade).one()
        assert row.execution_identity.startswith("fp:")
        assert row.identity_confidence == IDENTITY_AMBIGUOUS
        assert result["records_inserted"] == 1
        assert result["records_duplicate"] == 1
        assert result["records_ambiguous"] == 1
        assert any(
            "ambiguous_execution_identity" in warning
            for warning in result["warnings"]
        )

    def test_fingerprint_is_deterministic(self, db_session):
        first = ingest(db_session, [make_trade(trade_id=None)], account="ACC1")
        second = ingest(
            db_session,
            [make_trade(trade_id=None)],
            account="ACC1",
        )
        db_session.flush()

        assert first["records_inserted"] == 1
        assert second["records_inserted"] == 0
        assert second["records_duplicate"] == 1
        assert second["records_ambiguous"] == 0
        assert db_session.query(UserTrade).count() == 1

    def test_multiple_fills_under_one_order_are_retained(self, db_session):
        result = ingest(
            db_session,
            [
                make_trade(trade_id="FILL1", quantity=4),
                make_trade(trade_id="FILL2", quantity=6),
            ],
        )
        db_session.flush()

        assert result["records_inserted"] == 2
        assert db_session.query(UserTrade).count() == 2

    def test_multiple_same_day_trades_are_retained(self, db_session):
        result = ingest(
            db_session,
            [
                make_trade(trade_id="FILL1", quantity=4, price=1500.0),
                make_trade(trade_id="FILL2", quantity=6, price=1501.0),
            ],
        )
        db_session.flush()

        assert result["records_inserted"] == 2


class TestIdempotency:
    def test_reingesting_same_batch_creates_no_rows(self, db_session):
        batch = [make_trade(), make_trade(trade_id="T2", quantity=5)]
        first = ingest(db_session, batch)
        second = ingest(db_session, batch)
        db_session.flush()

        assert first["records_inserted"] == 2
        assert second["records_inserted"] == 0
        assert second["records_updated"] == 0
        assert second["records_duplicate"] == 2
        assert db_session.query(UserTrade).count() == 2

    def test_overlapping_fetch_windows_only_insert_new_executions(self, db_session):
        ingest(db_session, [make_trade(trade_id="T1"), make_trade(trade_id="T2")])
        second = ingest(
            db_session,
            [make_trade(trade_id="T2"), make_trade(trade_id="T3")],
        )
        db_session.flush()

        assert second["records_inserted"] == 1
        assert second["records_duplicate"] == 1
        assert db_session.query(UserTrade).count() == 3

    def test_csv_after_api_with_same_execution_id_dedupes(self, db_session):
        csv_batch = parse_zerodha_tradebook_csv(
            "symbol,trade_date,trade_type,quantity,price,trade_id,order_id,"
            "order_execution_time\n"
            "INFY,2025-01-02,BUY,10,1500,T1,O1,2025-01-02 10:00:00\n",
            broker_account_id="ACC1",
        )
        assert csv_batch.records
        ingest(db_session, csv_batch.records)

        api_batch = map_zerodha_trades(
            [
                {
                    "tradingsymbol": "INFY",
                    "trade_id": "T1",
                    "order_id": "O1",
                    "exchange": "NSE",
                    "transaction_type": "BUY",
                    "quantity": 10,
                    "average_price": 1500,
                    "order_execution_time": "2025-01-02 10:00:00",
                }
            ],
            broker_account_id="ACC1",
        )
        result = ingest(
            db_session,
            api_batch.records,
            source="zerodha_api",
        )
        db_session.flush()

        assert result["records_inserted"] == 0
        assert result["records_duplicate"] == 1
        assert db_session.query(UserTrade).count() == 1

    def test_incomplete_source_does_not_overwrite_reliable_data(self, db_session):
        ingest(db_session, [make_trade(order_execution_time="2025-01-02T10:00:00")])
        result = ingest(db_session, [make_trade(order_execution_time=None)])
        db_session.flush()

        row = db_session.query(UserTrade).one()
        assert row.order_execution_time == "2025-01-02T10:00:00"
        assert result["records_updated"] == 0

    def test_later_source_can_fill_missing_fields(self, db_session):
        ingest(db_session, [make_trade(order_execution_time=None)])
        result = ingest(
            db_session,
            [make_trade(order_execution_time="2025-01-02T10:00:00")],
        )
        db_session.flush()

        row = db_session.query(UserTrade).one()
        assert row.order_execution_time == "2025-01-02T10:00:00"
        assert result["records_updated"] == 1


class TestValidationAndImportResult:
    def test_import_result_contains_required_fields(self, db_session):
        result = ingest(db_session, [make_trade()])

        required = {
            "records_received",
            "records_valid",
            "records_inserted",
            "records_updated",
            "records_duplicate",
            "records_rejected",
            "errors",
            "warnings",
            "source",
            "broker_account",
            "imported_at",
        }
        assert required <= set(result)
        assert result["source"] == "zerodha_csv"
        assert result["broker_account"] == "ACC1"

    def test_invalid_rows_are_rejected_with_reasons(self, db_session):
        result = ingest(
            db_session,
            [
                make_trade(trade_id="BAD1", quantity=0),
                make_trade(trade_id="BAD2", side="HOLD"),
                make_trade(trade_id="BAD3", trade_date="2025-13-40"),
                make_trade(trade_id="BAD4", symbol=""),
                make_trade(trade_id="BAD5", price=-1),
            ],
        )

        assert result["records_rejected"] == 5
        assert result["records_inserted"] == 0
        assert len(result["errors"]) == 5
        assert all(error.startswith("Row ") for error in result["errors"])

    def test_valid_and_invalid_rows_are_counted_separately(self, db_session):
        result = ingest(
            db_session,
            [
                make_trade(trade_id="OK"),
                make_trade(trade_id="BAD", quantity=0),
            ],
        )
        db_session.flush()

        assert result["records_received"] == 2
        assert result["records_valid"] == 1
        assert result["records_rejected"] == 1
        assert result["records_inserted"] == 1

    def test_parser_errors_are_reported_without_skewing_record_counts(
        self, db_session
    ):
        result = ingest(
            db_session,
            [make_trade()],
            parser_errors=["Missing columns: trade_type"],
        )

        assert result["records_received"] == 1
        assert result["records_valid"] == 1
        assert result["records_rejected"] == 0
        assert result["records_inserted"] == 1
        assert result["errors"] == ["Missing columns: trade_type"]


class TestAccountScoping:
    def test_same_trade_id_in_different_accounts_is_kept_separate(self, db_session):
        ingest(db_session, [make_trade(trade_id="SAME")], account="ACC1")
        ingest(db_session, [make_trade(trade_id="SAME")], account="ACC2")
        db_session.flush()

        assert db_session.query(UserTrade).count() == 2
        acc1 = load_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
        )
        acc2 = load_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC2",
        )
        assert [t["broker_account"] for t in acc1] == ["ACC1"]
        assert [t["broker_account"] for t in acc2] == ["ACC2"]

    def test_legacy_null_account_is_visible_for_single_account(self, db_session):
        db_session.add(
            UserTrade(
                user_id=USER_ID,
                broker="zerodha",
                broker_account_id=None,
                symbol="INFY",
                trade_date="2025-01-02",
                side="BUY",
                quantity=10,
                price=1500,
                trade_id="LEGACY",
                execution_identity="bid:LEGACY",
                identity_confidence=IDENTITY_BROKER_EXECUTION,
                ownership_status=OWNERSHIP_LEGACY_UNVERIFIED,
                source="zerodha_csv",
            )
        )
        db_session.flush()

        trades = load_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
        )
        assert len(trades) == 1
        assert trades[0]["ownership_status"] == OWNERSHIP_LEGACY_UNVERIFIED

    def test_legacy_null_account_is_hidden_when_multiple_accounts_exist(
        self, db_session
    ):
        ingest(db_session, [make_trade(trade_id="A1")], account="ACC1")
        ingest(db_session, [make_trade(trade_id="A2")], account="ACC2")
        db_session.add(
            UserTrade(
                user_id=USER_ID,
                broker="zerodha",
                broker_account_id=None,
                symbol="TCS",
                trade_date="2025-01-02",
                side="BUY",
                quantity=1,
                price=100,
                trade_id="LEGACY",
                execution_identity="bid:LEGACY",
                identity_confidence=IDENTITY_BROKER_EXECUTION,
                ownership_status=OWNERSHIP_LEGACY_UNVERIFIED,
                source="zerodha_csv",
            )
        )
        db_session.flush()

        trades = load_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
        )
        assert [t["symbol"] for t in trades] == ["INFY"]

    def test_known_single_connection_allows_legacy_visible(self, db_session):
        db_session.add(
            BrokerConnection(
                user_id=USER_ID,
                broker_name="zerodha",
                broker_user_id="ACC1",
            )
        )
        db_session.add(
            UserTrade(
                user_id=USER_ID,
                broker="zerodha",
                broker_account_id=None,
                symbol="INFY",
                trade_date="2025-01-02",
                side="BUY",
                quantity=10,
                price=1500,
                trade_id="LEGACY",
                execution_identity="bid:LEGACY",
                identity_confidence=IDENTITY_BROKER_EXECUTION,
                ownership_status=OWNERSHIP_LEGACY_UNVERIFIED,
                source="zerodha_csv",
            )
        )
        db_session.flush()

        query = query_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
        )
        assert query.count() == 1

    def test_legacy_row_is_adopted_only_when_ingestion_has_an_account(
        self, db_session
    ):
        db_session.add(
            UserTrade(
                user_id=USER_ID,
                broker="zerodha",
                broker_account_id=None,
                symbol="INFY",
                trade_date="2025-01-02",
                side="BUY",
                quantity=10,
                price=1500,
                trade_id="ADOPT",
                execution_identity="bid:ADOPT",
                identity_confidence=IDENTITY_BROKER_EXECUTION,
                ownership_status=OWNERSHIP_LEGACY_UNVERIFIED,
                source="zerodha_csv",
            )
        )
        db_session.flush()

        result = ingest(db_session, [make_trade(trade_id="ADOPT")], account="ACC1")
        db_session.flush()

        rows = db_session.query(UserTrade).all()
        assert len(rows) == 1
        assert rows[0].broker_account_id == "ACC1"
        assert rows[0].ownership_status == "VERIFIED"
        assert result["records_updated"] == 1
        assert result["records_inserted"] == 0


class TestSessionIndependentRetrieval:
    def test_history_is_returned_regardless_of_session_id(self, db_session):
        db_session.add(
            UserTrade(
                user_id=USER_ID,
                session_id="OLD_SESSION",
                broker="zerodha",
                broker_account_id="ACC1",
                symbol="INFY",
                trade_date="2025-01-02",
                side="BUY",
                quantity=10,
                price=1500,
                trade_id="T1",
                execution_identity="bid:T1",
                identity_confidence=IDENTITY_BROKER_EXECUTION,
                ownership_status="VERIFIED",
                source="zerodha_csv",
            )
        )
        db_session.flush()

        trades = load_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
        )
        assert len(trades) == 1

        row = db_session.query(UserTrade).one()
        assert row.session_id == "OLD_SESSION"

    def test_retrieval_is_sorted_newest_first_with_tie_break(self, db_session):
        ingest(
            db_session,
            [
                make_trade(trade_id="T1", trade_date="2025-01-02"),
                make_trade(trade_id="T2", trade_date="2025-01-03"),
                make_trade(
                    trade_id="T3",
                    trade_date="2025-01-03",
                    order_execution_time="2025-01-03T15:00:00",
                ),
            ],
        )
        trades = load_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
        )
        assert [t["trade_id"] for t in trades][:2] == ["T3", "T2"]

    def test_symbol_only_search_returns_matching_executions(self, db_session):
        ingest(
            db_session,
            [
                make_trade(trade_id="T1", symbol="INFY"),
                make_trade(trade_id="T2", symbol="TCS"),
            ],
        )
        trades = load_trades_for_account(
            db_session,
            user_id=USER_ID,
            broker="zerodha",
            broker_account_id="ACC1",
            symbols=["tcs"],
        )
        assert [t["symbol"] for t in trades] == ["TCS"]

    def test_identity_confidence_values_are_persisted(self, db_session):
        ingest(db_session, [make_trade(trade_id=None)])
        db_session.flush()
        row = db_session.query(UserTrade).one()
        assert row.identity_confidence == IDENTITY_FINGERPRINT
