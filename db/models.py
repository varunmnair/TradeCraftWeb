"""SQLAlchemy models for TradeCraftX."""

from __future__ import annotations

import json

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.mysql import MEDIUMBLOB, MEDIUMTEXT
from sqlalchemy.orm import relationship

from db.database import Base

# SQLite stores these as REAL/TEXT/BLOB. The MySQL variants preserve precision
# and capacity (DOUBLE/MEDIUMTEXT/MEDIUMBLOB) without changing business values.
DoubleFloat = Float(precision=53)
JsonText = Text().with_variant(MEDIUMTEXT, "mysql")
TokenBlob = LargeBinary().with_variant(MEDIUMBLOB, "mysql")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    email = Column(String(255), nullable=False, unique=True)
    first_name = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True)
    phone = Column(String(20), nullable=True)
    role = Column(String(32), nullable=False, default="user")
    trading_enabled = Column(Boolean, nullable=False, default=False)
    is_premium = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    broker_connections = relationship("BrokerConnection", back_populates="user", cascade="all, delete-orphan")
    identities = relationship("UserIdentity", back_populates="user", cascade="all, delete-orphan")
    refresh_tokens = relationship("RefreshToken", back_populates="user", cascade="all, delete-orphan")


class UserIdentity(Base):
    __tablename__ = "user_identities"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    provider = Column(String(50), nullable=False, default="password")
    password_hash = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="identities")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    token_hash = Column(String(255), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    user_agent = Column(String(500), nullable=True)
    ip_address = Column(String(45), nullable=True)

    user = relationship("User", back_populates="refresh_tokens")


class BrokerConnection(Base):
    __tablename__ = "broker_connections"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    broker_name = Column(String(50), nullable=False)
    broker_user_id = Column(String(255), nullable=True)
    encrypted_tokens = Column(TokenBlob, nullable=True)
    metadata_json = Column(JsonText, nullable=True)
    token_updated_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    user = relationship("User", back_populates="broker_connections")

    __table_args__ = (
        UniqueConstraint("user_id", "broker_name", "broker_user_id", name="uq_user_broker_broker_user_id"),
    )

    def metadata_dict(self):
        try:
            return json.loads(self.metadata_json or "{}")
        except json.JSONDecodeError:
            return {}


class Job(Base):
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    session_id = Column(String(255), nullable=False)
    job_type = Column(String(100), nullable=False)
    status = Column(String(50), nullable=False, default="pending")
    progress = Column(DoubleFloat, nullable=False, default=0.0)
    log = Column(JsonText, nullable=True)
    payload_json = Column(JsonText, nullable=True)
    result_json = Column(JsonText, nullable=True)
    error_json = Column(JsonText, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class OrderPlacement(Base):
    """Durable idempotency record for broker order placement requests.

    A unique (user_id, idempotency_key) pair guarantees that a retried request
    cannot submit the same broker orders twice. Status is retained after
    completion so the original per-order outcome can be replayed to clients.
    """

    __tablename__ = "order_placements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    idempotency_key = Column(String(255), nullable=False)
    request_hash = Column(String(64), nullable=False)
    session_id = Column(String(255), nullable=False)
    broker_name = Column(String(50), nullable=True)
    broker_connection_id = Column(Integer, nullable=True)
    device_id = Column(String(100), nullable=True)
    status = Column(String(32), nullable=False, default="in_flight")
    result_json = Column(JsonText, nullable=True)
    error_json = Column(JsonText, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id", "idempotency_key", name="uq_order_placement_user_key"
        ),
        Index("ix_order_placements_session", "session_id"),
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    action = Column(String(255), nullable=False)
    resource_type = Column(String(100), nullable=False)
    resource_id = Column(String(255), nullable=True)
    broker_connection_id = Column(Integer, ForeignKey("broker_connections.id"), nullable=True)
    metadata_json = Column(JsonText, nullable=True)
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(String(500), nullable=True)
    request_id = Column(String(100), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class BrokerAuthState(Base):
    __tablename__ = "broker_auth_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    connection_id = Column(Integer, ForeignKey("broker_connections.id"), nullable=False)
    broker_name = Column(String(50), nullable=False)
    state_token = Column(String(255), nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class EntryStrategy(Base):
    __tablename__ = "entry_strategies"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    symbol = Column(String(50), nullable=False, index=True)
    broker = Column(String(20), nullable=True)
    broker_user_id = Column(String(50), nullable=True)
    allocated = Column(DoubleFloat, nullable=True)
    quality = Column(String(50), nullable=True)
    exchange = Column(String(10), nullable=True)
    dynamic_averaging_enabled = Column(Boolean, default=False, nullable=False)
    averaging_rules_json = Column(JsonText, nullable=True)
    last_evaluated_at = Column(DateTime(timezone=True), nullable=True)
    last_entry_revision_at = Column(DateTime(timezone=True), nullable=True)
    swing_eligible = Column(Boolean, nullable=True)
    swing_avg_volume = Column(DoubleFloat, nullable=True)
    swing_atr_percent = Column(DoubleFloat, nullable=True)
    swing_range_percent = Column(DoubleFloat, nullable=True)
    swing_reasons = Column(JsonText, nullable=True)
    thesis_break_price = Column(DoubleFloat, nullable=True)
    review_status = Column(String(20), nullable=True, default="ACTIVE")
    opportunity_state = Column(String(20), nullable=False, default="ACTIVE")
    activated_at = Column(DateTime(timezone=True), nullable=True)
    banked_at = Column(DateTime(timezone=True), nullable=True)
    last_reviewed_at = Column(DateTime(timezone=True), nullable=True)
    state_changed_at = Column(DateTime(timezone=True), nullable=True)
    state_reason = Column(String(255), nullable=True)
    da_eligible = Column(Boolean, nullable=True)
    da_status = Column(String(30), nullable=True)
    da_last_evaluated_at = Column(DateTime(timezone=True), nullable=True)
    da_confidence_score = Column(Integer, nullable=True)
    da_notes = Column(JsonText, nullable=True)
    override_da_enabled = Column(Boolean, nullable=True)
    override_da_qty_pct = Column(DoubleFloat, nullable=True)
    override_sell_offset = Column(DoubleFloat, nullable=True)
    override_buyback_price = Column(DoubleFloat, nullable=True)
    override_sell_price = Column(DoubleFloat, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    levels = relationship("EntryLevel", back_populates="strategy", cascade="all, delete-orphan")

    __table_args__ = (
        {"mysql_charset": "utf8mb4", "mysql_engine": "InnoDB"},
    )


class EntryLevel(Base):
    __tablename__ = "entry_levels"

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_id = Column(Integer, ForeignKey("entry_strategies.id"), nullable=False)
    level_no = Column(Integer, nullable=False)
    price = Column(DoubleFloat, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    strategy = relationship("EntryStrategy", back_populates="levels")

    __table_args__ = (
        {"mysql_charset": "utf8mb4", "mysql_engine": "InnoDB"},
    )


class EntryStrategyUpload(Base):
    __tablename__ = "entry_strategy_uploads"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    filename = Column(String(255), nullable=False)
    symbols_json = Column(JsonText, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class EntryStrategyVersion(Base):
    __tablename__ = "entry_strategy_versions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    strategy_id = Column(Integer, ForeignKey("entry_strategies.id"), nullable=False)
    version_no = Column(Integer, nullable=False)
    action = Column(String(50), nullable=False)
    levels_snapshot_json = Column(JsonText, nullable=False)
    changes_summary = Column(JsonText, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        {"mysql_charset": "utf8mb4", "mysql_engine": "InnoDB"},
    )


class MarketUniverse(Base):
    __tablename__ = "market_universe"

    symbol = Column(String(50), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=True)
    universe = Column(String(50), nullable=False, default="NIFTY500")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class MarketQuoteDaily(Base):
    __tablename__ = "market_quotes_daily"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(50), nullable=False)
    trade_date = Column(String(10), nullable=False)
    cmp = Column(DoubleFloat, nullable=True)
    as_of_ts = Column(DateTime(timezone=True), nullable=True)
    source = Column(String(20), nullable=True)

    __table_args__ = (
        UniqueConstraint("symbol", "trade_date", name="uq_symbol_trade_date"),
    )


class MarketCandleDaily(Base):
    __tablename__ = "market_candles_daily"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(50), nullable=False)
    trade_date = Column(String(10), nullable=False)
    open = Column(DoubleFloat, nullable=True)
    high = Column(DoubleFloat, nullable=True)
    low = Column(DoubleFloat, nullable=True)
    close = Column(DoubleFloat, nullable=True)
    volume = Column(Integer, nullable=True)
    source = Column(String(20), nullable=True)

    __table_args__ = (
        UniqueConstraint("symbol", "trade_date", name="uq_candle_symbol_trade_date"),
    )


class SymbolCatalog(Base):
    __tablename__ = "symbol_catalog"

    symbol = Column(String(50), primary_key=True)
    company_name = Column(String(255), nullable=False)
    series = Column(String(10), nullable=False)
    isin = Column(String(20), nullable=False)
    exchange = Column(String(10), nullable=False, default="NSE")
    cmp = Column(DoubleFloat, nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False)


class OhlcvDaily(Base):
    __tablename__ = "ohlcv_daily"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(50), nullable=False)
    trade_date = Column(Date, nullable=False)
    open = Column(DoubleFloat, nullable=True)
    high = Column(DoubleFloat, nullable=True)
    low = Column(DoubleFloat, nullable=True)
    close = Column(DoubleFloat, nullable=True)
    volume = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("symbol", "trade_date", name="uq_ohlcv_symbol_trade_date"),
        Index("ix_ohlcv_symbol_trade_date", "symbol", trade_date.desc()),
    )


class OhlcvConfig(Base):
    __tablename__ = "ohlcv_config"

    id = Column(Integer, primary_key=True, autoincrement=True)
    days = Column(Integer, nullable=False, default=200, server_default=text("200"))
    updated_at = Column(DateTime(timezone=True), nullable=False)


class OhlcvMetadata(Base):
    __tablename__ = "ohlcv_metadata"

    symbol = Column(String(50), primary_key=True)
    last_fetched_at = Column(DateTime(timezone=True), nullable=False)
    days_stored = Column(Integer, nullable=False)


class UserTrade(Base):
    """Persisted broker execution.

    Ownership is scoped to ``(user_id, broker, broker_account_id)`` rather than
    the transient ``session_id``. ``broker_account_id`` is the stable broker
    account identity (``BrokerConnection.broker_user_id``), so the history
    survives session recreation and broker reconnect.

    ``execution_identity`` is the execution-level dedupe key:
    ``bid:<broker trade id>`` when the broker exposes a stable execution id, or
    ``fp:<sha256>`` for a deterministic fingerprint of the execution fields.
    One order can contain multiple executions, so order ids are never used as
    the identity.

    ``identity_confidence`` records how the execution was identified
    (``broker_execution_id``, ``fingerprint``, ``ambiguous`` or ``legacy``) and
    ``ownership_status`` flags legacy rows whose broker account could not be
    determined reliably.
    """

    __tablename__ = "user_trades"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=False)
    session_id = Column(String(36), nullable=True, index=True)  # Legacy capture scope
    broker = Column(String(20), nullable=False)
    broker_account_id = Column(String(255), nullable=True, index=True)
    symbol = Column(String(50), nullable=False, index=True)
    isin = Column(String(50), nullable=True)
    trade_date = Column(String(10), nullable=False, index=True)
    exchange = Column(String(10), nullable=True)
    segment = Column(String(10), nullable=True)
    series = Column(String(10), nullable=True)
    side = Column(String(10), nullable=False)
    quantity = Column(Integer, nullable=False)
    price = Column(DoubleFloat, nullable=False)
    trade_id = Column(String(50), nullable=True)
    order_id = Column(String(50), nullable=True)
    order_execution_time = Column(String(50), nullable=True)
    execution_identity = Column(String(160), nullable=True, index=True)
    execution_fingerprint = Column(String(64), nullable=True)
    identity_confidence = Column(String(30), nullable=True)
    ownership_status = Column(String(30), nullable=True)
    source = Column(String(20), nullable=False)
    captured_at = Column(DateTime(timezone=True), nullable=True)
    capture_source = Column(String(20), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "broker",
            "broker_account_id",
            "execution_identity",
            name="uq_user_broker_account_execution",
        ),
        Index("ix_trades_session_symbol", "session_id", "symbol"),
        Index(
            "ix_user_trades_account",
            "user_id",
            "broker",
            "broker_account_id",
        ),
    )


class TradeSyncMetadata(Base):
    __tablename__ = "trade_sync_metadata"

    user_id = Column(Integer, primary_key=True)
    broker = Column(String(20), primary_key=True)
    last_capture_date = Column(Date, nullable=True)
    last_capture_trade_count = Column(Integer, nullable=True)
    last_updated_at = Column(DateTime(timezone=True), nullable=True)


class SessionHolding(Base):
    __tablename__ = "session_holdings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=False)
    session_id = Column(String(36), nullable=False, index=True)
    symbol = Column(String(50), nullable=False)
    exchange = Column(String(10), nullable=True, default="NSE")
    quantity = Column(Integer, nullable=False, default=0)
    average_price = Column(DoubleFloat, nullable=False, default=0.0)
    last_price = Column(DoubleFloat, nullable=True)
    invested = Column(DoubleFloat, nullable=True)
    pnl = Column(DoubleFloat, nullable=True)
    pnl_pct = Column(DoubleFloat, nullable=True)
    quality = Column(String(20), nullable=True)
    exchange_token = Column(String(50), nullable=True)
    instrument_token = Column(String(50), nullable=True)
    isin = Column(String(50), nullable=True)
    fetched_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("session_id", "symbol", "exchange", name="uq_session_holding_symbol"),
        Index("ix_session_holdings_session", "session_id"),
    )


class UiPageConfiguration(Base):
    __tablename__ = "ui_page_configurations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    page_id = Column(String(100), nullable=False)
    schema_version = Column(Integer, nullable=False, default=1)
    configuration_json = Column(JsonText, nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    __table_args__ = (
        UniqueConstraint("page_id", name="uq_ui_page_configuration_page_id"),
    )


class TradingSuitability(Base):
    __tablename__ = "trading_suitability"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(50), nullable=False, index=True)
    exchange = Column(String(10), nullable=False, default="NSE")
    trading_type = Column(String(20), nullable=False)
    suitability_status = Column(String(30), nullable=False)
    evaluation_score = Column(DoubleFloat, nullable=True)
    evaluation_reasons_json = Column(JsonText, nullable=True)
    evaluated_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "symbol",
            "exchange",
            "trading_type",
            name="uq_trading_suitability_symbol_exchange_type",
        ),
        Index("ix_trading_suitability_symbol_exchange", "symbol", "exchange"),
    )


class UserTradingSettings(Base):
    __tablename__ = "user_trading_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    trading_capital = Column(Numeric(18, 2), nullable=False, default=1000000)
    safety_reserve_pct = Column(Numeric(5, 2), nullable=False, default=30)
    active_opportunity_review_days = Column(Integer, nullable=False, default=60)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", name="uq_user_trading_settings_user_id"),
    )
