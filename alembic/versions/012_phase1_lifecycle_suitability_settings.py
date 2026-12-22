"""Phase 1: opportunity lifecycle, trading suitability, and user trading settings

Revision ID: 012_phase1_lifecycle_suitability_settings
Revises: 011_add_ui_page_configuration
Create Date: 2026-11-29 12:00:00.000000

"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "012_phase1_lifecycle_suitability_settings"
down_revision = "011_add_ui_page_configuration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("entry_strategies") as batch_op:
        batch_op.add_column(
            sa.Column(
                "opportunity_state",
                sa.String(length=20),
                nullable=False,
                server_default="ACTIVE",
            )
        )
        batch_op.add_column(
            sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("banked_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("last_reviewed_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("state_changed_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("state_reason", sa.String(length=255), nullable=True)
        )

    op.execute(
        "UPDATE entry_strategies SET opportunity_state = 'ACTIVE' WHERE opportunity_state IS NULL OR opportunity_state = ''"
    )

    op.create_table(
        "trading_suitability",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(length=50), nullable=False),
        sa.Column("exchange", sa.String(length=10), nullable=False, server_default="NSE"),
        sa.Column("trading_type", sa.String(length=20), nullable=False),
        sa.Column("suitability_status", sa.String(length=30), nullable=False),
        sa.Column("evaluation_score", sa.Float(), nullable=True),
        sa.Column("evaluation_reasons_json", sa.Text(), nullable=True),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "symbol",
            "exchange",
            "trading_type",
            name="uq_trading_suitability_symbol_exchange_type",
        ),
    )
    op.create_index(
        "ix_trading_suitability_symbol", "trading_suitability", ["symbol"]
    )
    op.create_index(
        "ix_trading_suitability_symbol_exchange",
        "trading_suitability",
        ["symbol", "exchange"],
    )

    op.create_table(
        "user_trading_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column(
            "trading_capital",
            sa.Numeric(18, 2),
            nullable=False,
            server_default="1000000",
        ),
        sa.Column(
            "safety_reserve_pct",
            sa.Numeric(5, 2),
            nullable=False,
            server_default="30",
        ),
        sa.Column(
            "active_opportunity_review_days",
            sa.Integer(),
            nullable=False,
            server_default="60",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=True,
        ),
        sa.UniqueConstraint("user_id", name="uq_user_trading_settings_user_id"),
    )


def downgrade() -> None:
    op.drop_table("user_trading_settings")
    op.drop_index("ix_trading_suitability_symbol_exchange", table_name="trading_suitability")
    op.drop_index("ix_trading_suitability_symbol", table_name="trading_suitability")
    op.drop_table("trading_suitability")

    with op.batch_alter_table("entry_strategies") as batch_op:
        batch_op.drop_column("state_reason")
        batch_op.drop_column("state_changed_at")
        batch_op.drop_column("last_reviewed_at")
        batch_op.drop_column("banked_at")
        batch_op.drop_column("activated_at")
        batch_op.drop_column("opportunity_state")
