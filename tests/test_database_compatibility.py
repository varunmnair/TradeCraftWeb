from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import MEDIUMBLOB, MEDIUMTEXT

from db.database import (
    DatabaseConfigError,
    build_engine_kwargs,
    normalize_database_url,
)
from db.models import (
    BrokerConnection,
    DoubleFloat,
    JsonText,
    OhlcvConfig,
    OhlcvDaily,
    TokenBlob,
)
from db.persistence import upsert_records


def test_default_database_url_is_sqlite_without_env(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert normalize_database_url(None) == "sqlite:///data/tradecraftx.db"


def test_plain_mysql_url_is_normalized_to_single_driver_and_utf8mb4():
    normalized = normalize_database_url("mysql://user:secret@db-host:3306/tradecraftweb")
    assert normalized.startswith("mysql+pymysql://")
    assert "charset=utf8mb4" in normalized


def test_existing_pymysql_url_is_not_duplicated():
    normalized = normalize_database_url(
        "mysql+pymysql://user:secret@db-host:3306/tradecraftweb?charset=latin1"
    )
    assert normalized.count("mysql+pymysql://") == 1
    assert "charset=utf8mb4" in normalized
    assert "latin1" not in normalized


def test_unsupported_database_dialect_is_rejected():
    with pytest.raises(DatabaseConfigError):
        normalize_database_url("postgresql://user:secret@db-host:5432/tradecraftweb")


def test_blank_database_url_is_rejected():
    with pytest.raises(DatabaseConfigError):
        normalize_database_url("   ")


def test_mysql_engine_kwargs_are_conservative_and_have_timeouts():
    url = normalize_database_url("mysql://user:secret@db-host:3306/tradecraftweb")
    kwargs = build_engine_kwargs(url)
    assert kwargs["pool_size"] == 5
    assert kwargs["max_overflow"] == 5
    assert kwargs["pool_timeout"] == 30
    assert kwargs["pool_recycle"] == 1800
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["connect_args"]["connect_timeout"] == 10


def test_nullpool_migrations_skip_pool_sizing():
    url = normalize_database_url("mysql://user:secret@db-host:3306/tradecraftweb")
    kwargs = build_engine_kwargs(url, poolclass=object)
    assert "pool_size" not in kwargs
    assert "max_overflow" not in kwargs
    assert "connect_args" in kwargs


def test_mysql_model_types_preserve_sqlite_semantics():
    from sqlalchemy.dialects import mysql

    assert DoubleFloat.precision == 53
    assert DoubleFloat.compile(dialect=mysql.dialect()) == "FLOAT(53)"
    assert JsonText._variant_mapping["mysql"].compile(dialect=mysql.dialect()) == "MEDIUMTEXT"
    assert TokenBlob._variant_mapping["mysql"].compile(dialect=mysql.dialect()) == "MEDIUMBLOB"
    assert OhlcvConfig.id.autoincrement is True


def test_ohlcv_config_autoincrements_on_sqlite(db_session):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    first = OhlcvConfig(days=120, updated_at=now)
    second = OhlcvConfig(days=250, updated_at=now)
    db_session.add_all([first, second])
    db_session.flush()
    assert first.id != second.id
    assert first.id is not None


def test_table_options_event_applies_mysql_defaults():
    from sqlalchemy import Column, Integer, MetaData, Table
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable

    from db.database import _set_mysql_table_defaults

    metadata = MetaData()
    table = Table("compat_probe", metadata, Column("id", Integer, primary_key=True))
    _set_mysql_table_defaults(table, type("Conn", (), {"dialect": mysql.dialect()})())
    ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
    assert "ENGINE=InnoDB" in ddl
    assert "CHARSET=utf8mb4" in ddl
    assert "COLLATE utf8mb4_bin" in ddl


def test_upsert_records_is_idempotent_on_sqlite(db_session):
    key = {"symbol": "RELIANCE", "trade_date": date(2025, 1, 2)}
    first = {**key, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 10}

    assert upsert_records(
        db_session,
        OhlcvDaily,
        [first],
        key_columns=("symbol", "trade_date"),
        update_columns=("open", "high", "low", "close", "volume"),
    ) == 1
    assert upsert_records(
        db_session,
        OhlcvDaily,
        [{**first, "close": 102.25}],
        key_columns=("symbol", "trade_date"),
        update_columns=("open", "high", "low", "close", "volume"),
    ) == 1

    rows = db_session.query(OhlcvDaily).all()
    assert len(rows) == 1
    assert rows[0].close == pytest.approx(102.25)


def test_upsert_records_supports_multiple_rows_and_empty_input(db_session):
    assert upsert_records(db_session, OhlcvDaily, [], key_columns=("symbol", "trade_date")) == 0
    rows = [
        {
            "symbol": "INFY",
            "trade_date": date(2025, 1, 2),
            "open": 10,
            "high": 11,
            "low": 9,
            "close": 10.5,
            "volume": 1,
        },
        {
            "symbol": "INFY",
            "trade_date": date(2025, 1, 3),
            "open": 11,
            "high": 12,
            "low": 10,
            "close": 11.5,
            "volume": 2,
        },
    ]
    assert upsert_records(
        db_session,
        OhlcvDaily,
        rows,
        key_columns=("symbol", "trade_date"),
        update_columns=("open", "high", "low", "close", "volume"),
    ) == 2
    assert db_session.query(OhlcvDaily).count() == 2


def test_encrypted_token_column_uses_mysql_blob_variant():
    from sqlalchemy.dialects import mysql

    assert TokenBlob.dialect_impl(mysql.dialect()).__class__ is MEDIUMBLOB


def test_all_model_tables_are_registered(db_session):
    tables = set(inspect(db_session.get_bind()).get_table_names())
    assert "ohlcv_config" in tables
    assert "ohlcv_metadata" in tables
    assert "user_trades" in tables
    assert "order_placements" in tables
    assert "broker_connections" in tables


def test_broker_connection_tokens_column_is_binary(db_session):
    column = BrokerConnection.__table__.c.encrypted_tokens
    assert column.type.python_type is bytes
