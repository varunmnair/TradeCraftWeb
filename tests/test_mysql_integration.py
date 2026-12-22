from __future__ import annotations

import os
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

from db.database import Base, create_database_engine, normalize_database_url
from db.models import (
    AuditEvent,
    BrokerConnection,
    EntryStrategy,
    EntryStrategyVersion,
    Job,
    OhlcvDaily,
    OrderPlacement,
    User,
    UserIdentity,
    UserTrade,
    UserTradingSettings,
)

MYSQL_TEST_URL = os.getenv("MYSQL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not MYSQL_TEST_URL,
    reason="MYSQL_TEST_DATABASE_URL is not set; skipping real MySQL integration tests",
)


def _assert_safe_test_url(url: str) -> None:
    normalized = normalize_database_url(url)
    assert normalized.startswith("mysql+pymysql://")
    db_name = (normalized.rsplit("/", 1)[-1] or "").split("?", 1)[0].lower()
    assert "test" in db_name, "MySQL integration tests require a dedicated test database name"
    assert db_name != "tradecraftweb"


@pytest.fixture(scope="session")
def mysql_engine():
    _assert_safe_test_url(MYSQL_TEST_URL)
    engine = create_database_engine(MYSQL_TEST_URL)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def mysql_session(mysql_engine):
    # Fresh schema is created by Alembic before tests. Clean rows, not schema.
    Session = sessionmaker(bind=mysql_engine, autoflush=False, autocommit=False)
    with Session() as session:
        for table in reversed(Base.metadata.sorted_tables):
            session.execute(table.delete())
        session.commit()

    with Session() as session:
        try:
            yield session
            session.commit()
        finally:
            session.close()


def _make_user(session, email="user@example.com", role="user") -> User:
    user = User(email=email, role=role, trading_enabled=True, is_premium=False)
    session.add(user)
    session.flush()
    return user


def test_mysql_connection_and_select_one(mysql_engine):
    with mysql_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1


def test_mysql_schema_contains_expected_tables(mysql_engine):
    inspector = inspect(mysql_engine)
    tables = set(inspector.get_table_names())
    expected = set(Base.metadata.tables.keys())
    # Ensure Alembic-created schema includes all model tables.
    missing = expected - tables
    assert not missing, f"Missing tables: {sorted(missing)}"
    # A few critical tables explicitly.
    for name in ("ohlcv_config", "ohlcv_metadata", "user_trades", "order_placements", "broker_connections"):
        assert name in tables


def test_mysql_foreign_keys_and_unique_constraints_present(mysql_engine):
    inspector = inspect(mysql_engine)
    fks = {fk["referred_table"] for fk in inspector.get_foreign_keys("broker_connections")}
    assert "users" in fks

    uniques = {u["name"] for u in inspector.get_unique_constraints("broker_connections")}
    assert "uq_user_broker_broker_user_id" in uniques

    trade_uniques = {u["name"] for u in inspector.get_unique_constraints("user_trades")}
    assert "uq_user_broker_account_execution" in trade_uniques


def test_mysql_storage_types_and_collations(mysql_engine):
    with mysql_engine.connect() as conn:
        column_types = {
            (row[0], row[1]): row[2].lower()
            for row in conn.execute(
                text(
                    "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE "
                    "FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE()"
                )
            )
        }
        table_options = list(
            conn.execute(
                text(
                    "SELECT TABLE_NAME, ENGINE, TABLE_COLLATION "
                    "FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = DATABASE()"
                )
            )
        )

    price_type = column_types[("user_trades", "price")]
    assert "double" in price_type or "float(53)" in price_type
    assert "mediumtext" in column_types[("jobs", "result_json")]
    assert "mediumblob" in column_types[("broker_connections", "encrypted_tokens")]
    assert table_options
    for _, engine_name, collation in table_options:
        assert engine_name == "InnoDB"
        assert collation == "utf8mb4_bin"


def test_mysql_datetime_and_decimal_round_trip(mysql_session):
    user = _make_user(mysql_session, email="decimal@example.com")
    settings = UserTradingSettings(
        user_id=user.id,
        trading_capital=123456.78,
        safety_reserve_pct=15.5,
    )
    mysql_session.add(settings)
    mysql_session.flush()
    mysql_session.expire_all()

    loaded = mysql_session.query(UserTradingSettings).filter_by(user_id=user.id).one()
    assert str(loaded.trading_capital) == "123456.78"
    assert str(loaded.safety_reserve_pct) == "15.50"
    assert loaded.created_at is not None
    assert loaded.updated_at is not None


def test_mysql_json_text_round_trip(mysql_session):
    user = _make_user(mysql_session, email="json@example.com")
    job = Job(
        session_id="sess-json",
        job_type="candidate_generate",
        status="completed",
        progress=1.0,
        payload_json='{"symbols":["INFY","TCS"]}',
        result_json='{"ok":true,"count":2}',
    )
    mysql_session.add(job)
    audit = AuditEvent(
        user_id=user.id,
        action="TEST_EVENT",
        resource_type="test",
        metadata_json='{"nested":{"a":1}}',
    )
    mysql_session.add(audit)
    mysql_session.flush()
    mysql_session.expire_all()

    loaded_job = mysql_session.query(Job).filter_by(session_id="sess-json").one()
    loaded_audit = mysql_session.query(AuditEvent).filter_by(user_id=user.id).one()
    assert '"INFY"' in (loaded_job.payload_json or "")
    assert '"ok":true' in (loaded_job.result_json or "")
    assert '"nested"' in (loaded_audit.metadata_json or "")


def test_mysql_user_creation_and_login(mysql_engine):
    from core.services.auth_service import AuthService

    Session = sessionmaker(bind=mysql_engine, autoflush=False, autocommit=False)
    service = AuthService(session_factory=Session)
    created = service.register_user(
        email="login@example.com",
        password="StrongPass123!",
        first_name="Test",
        last_name="User",
    )
    assert created.email == "login@example.com"

    login = service.login(email="login@example.com", password="StrongPass123!")
    assert login.user_id > 0
    assert login.email == "login@example.com"
    assert login.access_token


def test_mysql_broker_connection_and_encrypted_token_round_trip(mysql_engine):
    from core.services.broker_connection_service import BrokerConnectionService
    from core.session_tokens import DbTokenStore

    Session = sessionmaker(bind=mysql_engine, autoflush=False, autocommit=False)
    with Session() as s:
        user = User(email="broker@example.com", role="user")
        s.add(user)
        s.commit()
        user_id = user.id

    service = BrokerConnectionService(session_factory=Session)
    token_store = DbTokenStore(session_factory=Session)
    conn = service.create_connection(user_id=user_id, broker_name="zerodha")
    service.set_broker_user_id(connection_id=conn.id, broker_user_id="AB1234")
    token_store.store_tokens(
        "zerodha",
        {"access_token": "secret-token", "refresh_token": "r1"},
        connection_id=conn.id,
        user_id=user_id,
    )

    loaded = token_store.get_tokens("zerodha", connection_id=conn.id)
    assert loaded is not None
    assert loaded.access_token == "secret-token"
    assert loaded.extras["refresh_token"] == "r1"

    listed = service.list_connections(user_id)
    assert len(listed) == 1
    assert listed[0].broker_name == "zerodha"
    assert listed[0].broker_user_id == "AB1234"


def test_mysql_entry_strategy_lifecycle_persistence(mysql_session):
    user = _make_user(mysql_session, email="strategy@example.com")
    strategy = EntryStrategy(
        user_id=user.id,
        broker="zerodha",
        symbol="INFY",
        allocated=10000.0,
        quality="GOOD",
        exchange="NSE",
        opportunity_state="ACTIVE",
    )
    mysql_session.add(strategy)
    mysql_session.flush()

    version = EntryStrategyVersion(
        user_id=user.id,
        strategy_id=strategy.id,
        version_no=1,
        action="CREATE",
        levels_snapshot_json='{"levels":[{"price":100}]}',
        changes_summary="test",
    )
    mysql_session.add(version)
    mysql_session.flush()
    mysql_session.expire_all()

    loaded = mysql_session.query(EntryStrategy).filter_by(user_id=user.id, symbol="INFY").one()
    versions = mysql_session.query(EntryStrategyVersion).filter_by(strategy_id=loaded.id).all()
    assert loaded.opportunity_state == "ACTIVE"
    assert len(versions) == 1


def test_mysql_user_settings_unique_constraint(mysql_session):
    from sqlalchemy.exc import IntegrityError

    user = _make_user(mysql_session, email="settings@example.com")
    mysql_session.add(UserTradingSettings(user_id=user.id, trading_capital=1000))
    mysql_session.flush()
    mysql_session.add(UserTradingSettings(user_id=user.id, trading_capital=2000))
    with pytest.raises(IntegrityError):
        mysql_session.flush()
    mysql_session.rollback()


def test_mysql_trade_ingestion_dedupe_and_isolation(mysql_session):
    from core.services.trade_history_ingestion import persist_trades

    user_a = _make_user(mysql_session, email="a@example.com")
    user_b = _make_user(mysql_session, email="b@example.com")

    trade = {
        "symbol": "TCS",
        "side": "BUY",
        "quantity": 2,
        "price": 100.0,
        "trade_date": "2025-01-02",
        "broker_trade_id": "tx-1",
    }
    first = persist_trades(
        mysql_session,
        user_id=user_a.id,
        broker="zerodha",
        broker_account_id="ACC1",
        trades=[trade],
        source="csv_upload",
    )
    mysql_session.commit()
    second = persist_trades(
        mysql_session,
        user_id=user_a.id,
        broker="zerodha",
        broker_account_id="ACC1",
        trades=[trade],
        source="csv_upload",
    )
    mysql_session.commit()
    other = persist_trades(
        mysql_session,
        user_id=user_b.id,
        broker="zerodha",
        broker_account_id="ACC1",
        trades=[trade],
        source="csv_upload",
    )
    mysql_session.commit()

    assert first["records_inserted"] == 1
    assert second["records_duplicate"] == 1
    assert other["records_inserted"] == 1
    assert mysql_session.query(UserTrade).count() == 2


def test_mysql_ohlcv_upsert_is_idempotent(mysql_session):
    from db.persistence import upsert_records

    rows = [
        {
            "symbol": "RELIANCE",
            "trade_date": date(2025, 1, 2),
            "open": 100.0,
            "high": 110.0,
            "low": 90.0,
            "close": 105.0,
            "volume": 100,
        }
    ]
    upsert_records(
        mysql_session,
        OhlcvDaily,
        rows,
        key_columns=("symbol", "trade_date"),
        update_columns=("open", "high", "low", "close", "volume"),
    )
    mysql_session.commit()
    upsert_records(
        mysql_session,
        OhlcvDaily,
        [{**rows[0], "close": 106.5}],
        key_columns=("symbol", "trade_date"),
        update_columns=("open", "high", "low", "close", "volume"),
    )
    mysql_session.commit()

    stored = mysql_session.query(OhlcvDaily).one()
    assert stored.close == pytest.approx(106.5)


def test_mysql_job_and_candidate_like_payload_persistence(mysql_session):
    job = Job(
        session_id="sess-1",
        job_type="candidate_generate",
        status="completed",
        progress=1.0,
        result_json='{"candidates":[{"symbol":"INFY","action":"BUY"}]}',
    )
    mysql_session.add(job)
    mysql_session.flush()
    mysql_session.expire_all()

    loaded = mysql_session.query(Job).filter_by(session_id="sess-1", job_type="candidate_generate").one()
    assert loaded.status == "completed"
    assert "INFY" in (loaded.result_json or "")


def test_mysql_order_placement_idempotency_unique(mysql_session):
    from sqlalchemy.exc import IntegrityError

    user = _make_user(mysql_session, email="orders@example.com")
    mysql_session.add(
        OrderPlacement(
            user_id=user.id,
            idempotency_key="k1",
            request_hash="h1",
            session_id="s1",
            status="completed",
        )
    )
    mysql_session.flush()
    mysql_session.add(
        OrderPlacement(
            user_id=user.id,
            idempotency_key="k1",
            request_hash="h2",
            session_id="s1",
            status="in_flight",
        )
    )
    with pytest.raises(IntegrityError):
        mysql_session.flush()
    mysql_session.rollback()


def test_mysql_rollback_does_not_persist_partial_rows(mysql_session):
    from sqlalchemy.exc import IntegrityError

    mysql_session.add(User(email="dup@example.com", role="user"))
    mysql_session.flush()
    mysql_session.add(User(email="dup@example.com", role="user"))
    with pytest.raises(IntegrityError):
        mysql_session.flush()
    mysql_session.rollback()

    # After rollback the session is clean; the failed insert must not persist.
    assert mysql_session.query(User).filter_by(email="dup@example.com").count() == 0


def test_mysql_repeated_schema_initialization_is_safe(mysql_engine):
    # Simulates repeated startup after Alembic has created schema.
    Base.metadata.create_all(bind=mysql_engine)
    Base.metadata.create_all(bind=mysql_engine)
    with mysql_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1


def test_mysql_persisted_data_survives_new_session(mysql_engine):
    Session = sessionmaker(bind=mysql_engine, autoflush=False, autocommit=False)
    with Session() as s:
        s.execute(text("DELETE FROM users"))
        s.commit()
        s.add(User(email="persist@example.com", role="user"))
        s.commit()

    with Session() as s:
        found = s.query(User).filter_by(email="persist@example.com").one()
        assert found.id is not None
