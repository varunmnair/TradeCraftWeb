"""Phase 2: migration chain, schema sanity and legacy data backfill."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from db.models import UserTrade

REPO_ROOT = Path(__file__).resolve().parents[1]
PHASE2_REVISION = "013_trade_history_persistence"
PHASE1_REVISION = "012_phase1_lifecycle_suitability_settings"


def _alembic_config(database_url: str | None = None) -> Config:
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    if database_url:
        config.set_main_option("sqlalchemy.url", database_url)
    return config


def _script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(_alembic_config())


def test_phase2_revision_is_in_current_head_chain_and_chains_from_phase1():
    script = _script_directory()

    revision = script.get_revision(PHASE2_REVISION)
    assert revision.down_revision == PHASE1_REVISION

    # Later compatibility revisions may extend the head; phase2 must remain
    # an ancestor so existing installations can still upgrade.
    ancestors = []
    current = script.get_current_head()
    while current:
        ancestors.append(current)
        current = script.get_revision(current).down_revision
    assert PHASE2_REVISION in ancestors


def test_user_trade_has_phase2_identity_and_account_columns():
    columns = set(UserTrade.__table__.columns.keys())

    assert {
        "broker_account_id",
        "execution_identity",
        "execution_fingerprint",
        "identity_confidence",
        "ownership_status",
    } <= columns
    # Backward compatibility: the legacy session scope must be preserved.
    assert "session_id" in columns


def test_user_trade_unique_key_is_account_execution_scoped():
    constraint_names = {
        constraint.name for constraint in UserTrade.__table__.constraints
    }

    assert "uq_user_broker_account_execution" in constraint_names
    assert "uq_user_broker_trade_id" not in constraint_names


def _seed_legacy_rows(db_path: Path) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.executemany(
            """
            INSERT INTO users (id, email, role, trading_enabled, is_premium)
            VALUES (?, ?, 'user', 0, 0)
            """,
            [(1, "single@example.com"), (2, "ambiguous@example.com")],
        )
        connection.executemany(
            """
            INSERT INTO broker_connections (user_id, broker_name, broker_user_id)
            VALUES (?, ?, ?)
            """,
            [
                (1, "zerodha", "ACC1"),
                (2, "zerodha", "ACC-A"),
                (2, "zerodha", "ACC-B"),
            ],
        )
        connection.executemany(
            """
            INSERT INTO user_trades
                (id, user_id, session_id, broker, symbol, trade_date, side,
                 quantity, price, trade_id, order_id, source, captured_at)
            VALUES (?, ?, 'LEGACY_SESSION', ?, ?, ?, 'BUY', ?, ?, ?, ?, ?, ?)
            """,
            [
                # Unambiguous account (one known zerodha account for user 1).
                (1, 1, "zerodha", "INFY", "2025-01-02", 10, 1500, "T1", "O1", "zerodha_csv", "2025-01-02 10:00:00"),
                # No broker execution id: fingerprint identity.
                (2, 1, "zerodha", "TCS", "2025-01-03", 5, 3000, None, None, "zerodha_csv", None),
                # Second identical fingerprint row (NULL trade ids are allowed
                # by the legacy unique constraint): must be retained and
                # flagged ambiguous rather than merged.
                (3, 1, "zerodha", "TCS", "2025-01-03", 5, 3000, None, None, "zerodha_csv", None),
                # Two known accounts for the same user/broker: ownership is ambiguous.
                (4, 2, "zerodha", "SBIN", "2025-01-04", 7, 800, "T2", "O2", "zerodha_csv", None),
                # No broker connection at all: ownership cannot be determined.
                (5, 2, "upstox", "RELIANCE", "2025-01-05", 3, 2500, "T3", None, "upstox_api", None),
            ],
        )
        connection.execute(
            """
            INSERT INTO trade_sync_metadata
                (user_id, broker, last_capture_date, last_capture_trade_count)
            VALUES (1, 'zerodha', '2025-01-06', 3)
            """
        )
        connection.commit()
    finally:
        connection.close()


def test_legacy_rows_are_preserved_and_account_backfilled_only_when_unambiguous(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "legacy_migration.db"
    database_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    config = _alembic_config(database_url)

    command.upgrade(config, PHASE1_REVISION)
    _seed_legacy_rows(db_path)
    command.upgrade(config, PHASE2_REVISION)

    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute(
            """
            SELECT id, user_id, broker, trade_id, symbol, quantity, price,
                   session_id, broker_account_id, execution_identity,
                   execution_fingerprint, identity_confidence, ownership_status
            FROM user_trades
            ORDER BY id
            """
        ).fetchall()
        sync_metadata = connection.execute(
            "SELECT user_id, broker, last_capture_trade_count FROM trade_sync_metadata"
        ).fetchall()
        constraint_names = {
            row[1] for row in connection.execute("PRAGMA index_list('user_trades')")
        }
        table_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'user_trades'"
        ).fetchone()[0]
    finally:
        connection.close()

    # No historical execution may be dropped.
    assert len(rows) == 5
    by_id = {row[0]: row for row in rows}

    # Fields preserved and ownership backfilled for the unambiguous account.
    good = by_id[1]
    assert good[1:6] == (1, "zerodha", "T1", "INFY", 10)
    assert good[8] == "ACC1"
    assert good[9] == "bid:T1"
    assert good[11] == "broker_execution_id"
    assert good[12] == "VERIFIED"
    assert good[7] == "LEGACY_SESSION"

    # Missing trade id falls back to a deterministic fingerprint row.
    fingerprint = by_id[2]
    assert fingerprint[8] == "ACC1"
    assert fingerprint[9].startswith("fp:")
    assert len(fingerprint[10]) == 64
    assert fingerprint[11] == "fingerprint"

    # Duplicate fingerprint identity is retained, not merged or deleted.
    duplicate = by_id[3]
    assert duplicate[8] == "ACC1"
    assert duplicate[9] == f"{fingerprint[9]}#{duplicate[0]}"
    assert duplicate[11] == "ambiguous"

    # Competing accounts: do not guess ownership.
    ambiguous_account = by_id[4]
    assert ambiguous_account[8] is None
    assert ambiguous_account[9] == "bid:T2"
    assert ambiguous_account[12] == "LEGACY_UNVERIFIED"

    # No connection at all: do not guess ownership.
    unknown_account = by_id[5]
    assert unknown_account[0] == 5
    assert unknown_account[8] is None
    assert unknown_account[12] == "LEGACY_UNVERIFIED"

    # Sync metadata is preserved.
    assert sync_metadata == [(1, "zerodha", 3)]

    # New unique key exists and the legacy trade-id key is gone. SQLite batch
    # mode rebuilds the table, so the named constraint lives in the DDL.
    assert "uq_user_broker_account_execution" in table_sql
    assert "uq_user_broker_trade_id" not in table_sql
    assert "ix_user_trades_account" in constraint_names
