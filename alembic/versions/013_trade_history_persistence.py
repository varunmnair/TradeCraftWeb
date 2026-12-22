"""Phase 2: broker-account-scoped trade history and execution identity

Revision ID: 013_trade_history_persistence
Revises: 012_phase1_lifecycle_suitability_settings
Create Date: 2026-12-03 10:00:00.000000

Existing ``user_trades`` rows are preserved. A stable broker account is
backfilled only when the user has exactly one known account for that broker;
ambiguous rows stay ``LEGACY_UNVERIFIED`` instead of being assigned silently.
Execution identity is backfilled from the broker trade id where available and
from a deterministic fingerprint otherwise.
"""

from __future__ import annotations

import hashlib

import sqlalchemy as sa

from alembic import op

revision = "013_trade_history_persistence"
down_revision = "012_phase1_lifecycle_suitability_settings"
branch_labels = None
depends_on = None


def _fingerprint(row) -> str:
    price = row["price"]
    try:
        price_key = f"{float(price):.6f}"
    except (TypeError, ValueError):
        price_key = "" if price is None else str(price)
    parts = [
        "" if row["broker"] is None else str(row["broker"]).strip(),
        "" if row["broker_account_id"] is None else str(row["broker_account_id"]).strip(),
        "" if row["symbol"] is None else str(row["symbol"]).strip(),
        "" if row["side"] is None else str(row["side"]).strip(),
        "" if row["quantity"] is None else str(row["quantity"]).strip(),
        price_key,
        "" if row["trade_date"] is None else str(row["trade_date"]).strip(),
        ""
        if row["order_execution_time"] is None
        else str(row["order_execution_time"]).strip(),
        "" if row["order_id"] is None else str(row["order_id"]).strip(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def upgrade() -> None:
    with op.batch_alter_table("user_trades") as batch_op:
        batch_op.add_column(
            sa.Column("broker_account_id", sa.String(length=255), nullable=True)
        )
        batch_op.add_column(
            sa.Column("execution_identity", sa.String(length=160), nullable=True)
        )
        batch_op.add_column(
            sa.Column("execution_fingerprint", sa.String(length=64), nullable=True)
        )
        batch_op.add_column(
            sa.Column("identity_confidence", sa.String(length=30), nullable=True)
        )
        batch_op.add_column(
            sa.Column("ownership_status", sa.String(length=30), nullable=True)
        )

    bind = op.get_bind()

    # Resolve the only unambiguous account per (user, broker), if any.
    connection_rows = bind.execute(
        sa.text(
            """
            SELECT user_id, broker_name, broker_user_id
            FROM broker_connections
            WHERE broker_user_id IS NOT NULL AND broker_user_id != ''
            """
        )
    ).mappings()
    accounts: dict[tuple, set] = {}
    for row in connection_rows:
        key = (row["user_id"], row["broker_name"])
        accounts.setdefault(key, set()).add(row["broker_user_id"])
    account_map = {
        key: next(iter(values)) for key, values in accounts.items() if len(values) == 1
    }

    rows = bind.execute(
        sa.text(
            """
            SELECT id, user_id, broker, trade_id, symbol, side, quantity, price,
                   trade_date, order_execution_time, order_id
            FROM user_trades
            ORDER BY id
            """
        )
    ).mappings()

    used_identities: set[tuple] = set()
    updates = []
    for row in rows:
        account = account_map.get((row["user_id"], row["broker"]))
        row_dict = dict(row)
        row_dict["broker_account_id"] = account
        fingerprint = _fingerprint(row_dict)

        trade_id = (row["trade_id"] or "").strip()
        if trade_id:
            identity = f"bid:{trade_id}"
            confidence = "broker_execution_id"
        else:
            identity = f"fp:{fingerprint}"
            confidence = "fingerprint"

        key = (row["user_id"], row["broker"], account, identity)
        if key in used_identities:
            # Identical legacy executions cannot be distinguished safely.
            # Keep every row by disambiguating with its stable primary key.
            identity = f"{identity}#{row['id']}"
            confidence = "ambiguous"
        used_identities.add(key)

        updates.append(
            {
                "row_id": row["id"],
                "broker_account_id": account,
                "execution_identity": identity,
                "execution_fingerprint": fingerprint,
                "identity_confidence": confidence,
                "ownership_status": "VERIFIED" if account else "LEGACY_UNVERIFIED",
            }
        )

    if updates:
        bind.execute(
            sa.text(
                """
                UPDATE user_trades
                SET broker_account_id = :broker_account_id,
                    execution_identity = :execution_identity,
                    execution_fingerprint = :execution_fingerprint,
                    identity_confidence = :identity_confidence,
                    ownership_status = :ownership_status
                WHERE id = :row_id
                """
            ),
            updates,
        )

    with op.batch_alter_table("user_trades") as batch_op:
        batch_op.drop_constraint("uq_user_broker_trade_id", type_="unique")
        batch_op.create_unique_constraint(
            "uq_user_broker_account_execution",
            ["user_id", "broker", "broker_account_id", "execution_identity"],
        )

    op.create_index(
        "ix_user_trades_broker_account_id", "user_trades", ["broker_account_id"]
    )
    op.create_index(
        "ix_user_trades_execution_identity", "user_trades", ["execution_identity"]
    )
    op.create_index(
        "ix_user_trades_account", "user_trades", ["user_id", "broker", "broker_account_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_user_trades_account", table_name="user_trades")
    op.drop_index("ix_user_trades_execution_identity", table_name="user_trades")
    op.drop_index("ix_user_trades_broker_account_id", table_name="user_trades")

    with op.batch_alter_table("user_trades") as batch_op:
        batch_op.drop_constraint(
            "uq_user_broker_account_execution", type_="unique"
        )
        batch_op.create_unique_constraint(
            "uq_user_broker_trade_id", ["user_id", "broker", "trade_id"]
        )

    with op.batch_alter_table("user_trades") as batch_op:
        batch_op.drop_column("ownership_status")
        batch_op.drop_column("identity_confidence")
        batch_op.drop_column("execution_fingerprint")
        batch_op.drop_column("execution_identity")
        batch_op.drop_column("broker_account_id")
