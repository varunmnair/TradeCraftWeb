"""MySQL compatibility baseline.

Revision ID: 014_mysql_compat_baseline
Revises: 013_trade_history_persistence
Create Date: 2026-12-21 00:00:00.000000

Adds the two market-data settings tables that were previously created only by
``Base.metadata.create_all``, and aligns MySQL storage with the SQLite semantics
used by the application: DOUBLE precision, larger JSON/token columns, InnoDB,
utf8mb4 and case-sensitive binary collation.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "014_mysql_compat_baseline"
down_revision = "013_trade_history_persistence"
branch_labels = None
depends_on = None


_FLOAT_COLUMNS = {
    "entry_strategies": [
        "allocated",
        "swing_avg_volume",
        "swing_atr_percent",
        "swing_range_percent",
        "thesis_break_price",
        "override_da_qty_pct",
        "override_sell_offset",
        "override_buyback_price",
        "override_sell_price",
    ],
    "entry_levels": ["price"],
    "jobs": ["progress"],
    "market_quotes_daily": ["cmp"],
    "market_candles_daily": ["open", "high", "low", "close"],
    "symbol_catalog": ["cmp"],
    "ohlcv_daily": ["open", "high", "low", "close"],
    "user_trades": ["price"],
    "session_holdings": [
        "average_price",
        "last_price",
        "invested",
        "pnl",
        "pnl_pct",
    ],
    "trading_suitability": ["evaluation_score"],
}

_FLOAT_NULLABLE = {
    "entry_strategies": {
        "allocated": True,
        "swing_avg_volume": True,
        "swing_atr_percent": True,
        "swing_range_percent": True,
        "thesis_break_price": True,
        "override_da_qty_pct": True,
        "override_sell_offset": True,
        "override_buyback_price": True,
        "override_sell_price": True,
    },
    "entry_levels": {"price": False},
    "jobs": {"progress": False},
    "market_quotes_daily": {"cmp": True},
    "market_candles_daily": {"open": True, "high": True, "low": True, "close": True},
    "symbol_catalog": {"cmp": True},
    "ohlcv_daily": {"open": True, "high": True, "low": True, "close": True},
    "user_trades": {"price": False},
    "session_holdings": {
        "average_price": False,
        "last_price": True,
        "invested": True,
        "pnl": True,
        "pnl_pct": True,
    },
    "trading_suitability": {"evaluation_score": True},
}

_TEXT_COLUMNS = {
    "broker_connections": ["metadata_json"],
    "jobs": ["log", "payload_json", "result_json", "error_json"],
    "order_placements": ["result_json", "error_json"],
    "entry_strategies": ["averaging_rules_json", "swing_reasons", "da_notes"],
    "entry_strategy_uploads": ["symbols_json"],
    "entry_strategy_versions": ["levels_snapshot_json", "changes_summary"],
    "audit_events": ["metadata_json"],
    "user_trades": [],
    "ui_page_configurations": ["configuration_json"],
    "trading_suitability": ["evaluation_reasons_json"],
}

_TEXT_NULLABLE = {
    "broker_connections": {"metadata_json": True},
    "jobs": {
        "log": True,
        "payload_json": True,
        "result_json": True,
        "error_json": True,
    },
    "order_placements": {"result_json": True, "error_json": True},
    "entry_strategies": {
        "averaging_rules_json": True,
        "swing_reasons": True,
        "da_notes": True,
    },
    "entry_strategy_uploads": {"symbols_json": True},
    "entry_strategy_versions": {"levels_snapshot_json": False, "changes_summary": True},
    "audit_events": {"metadata_json": True},
    "ui_page_configurations": {"configuration_json": False},
    "trading_suitability": {"evaluation_reasons_json": True},
}


def upgrade() -> None:
    bind = op.get_bind()
    is_mysql = bind.dialect.name == "mysql"

    op.create_table(
        "ohlcv_config",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("days", sa.Integer(), nullable=False, server_default=sa.text("200")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "ohlcv_metadata",
        sa.Column("symbol", sa.String(50), primary_key=True),
        sa.Column("last_fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("days_stored", sa.Integer(), nullable=False),
        if_not_exists=True,
    )

    if not is_mysql:
        return

    # Existing create_all-created MySQL databases need the auto-increment flag.
    op.alter_column(
        "ohlcv_config",
        "id",
        existing_type=sa.Integer(),
        autoincrement=True,
        existing_nullable=False,
    )

    for table, columns in _FLOAT_COLUMNS.items():
        for column in columns:
            op.alter_column(
                table,
                column,
                existing_type=sa.Float(),
                type_=sa.Float(53),
                existing_nullable=_FLOAT_NULLABLE[table][column],
            )

    for table, columns in _TEXT_COLUMNS.items():
        for column in columns:
            op.alter_column(
                table,
                column,
                existing_type=sa.Text(),
                type_=mysql.MEDIUMTEXT(),
                existing_nullable=_TEXT_NULLABLE[table][column],
            )

    op.alter_column(
        "broker_connections",
        "encrypted_tokens",
        existing_type=sa.LargeBinary(),
        type_=mysql.MEDIUMBLOB(),
        existing_nullable=True,
    )

    preparer = bind.dialect.identifier_preparer
    for table_name in sa.inspect(bind).get_table_names():
        quoted = preparer.quote_identifier(table_name)
        op.execute(
            f"ALTER TABLE {quoted} ENGINE=InnoDB "
            f"DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
        )
        op.execute(
            f"ALTER TABLE {quoted} CONVERT TO CHARACTER SET utf8mb4 "
            f"COLLATE utf8mb4_bin"
        )


def downgrade() -> None:
    op.drop_table("ohlcv_metadata", if_exists=True)
    op.drop_table("ohlcv_config", if_exists=True)
