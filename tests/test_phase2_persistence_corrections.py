from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy.orm import sessionmaker

from api.dependencies import get_broker_session_orchestrator, get_current_user
from core.runtime.session_registry import SessionContext
from core.services import persistence_maintenance_service as pm
from core.services.entry_opportunity_lifecycle import EntryOpportunityLifecycleService
from db.models import (
    BrokerConnection,
    EntryLevel,
    EntryStrategy,
    EntryStrategyVersion,
    Job,
    OrderPlacement,
    SessionHolding,
    User,
    UserIdentity,
    UserTradingSettings,
)


def _make_user(db, *, email="u@example.com", trading_enabled=True):
    user = User(email=email, trading_enabled=trading_enabled, is_premium=False)
    db.add(user)
    db.flush()
    db.add(UserIdentity(user_id=user.id, provider="password", password_hash="x"))
    db.commit()
    db.refresh(user)
    return user


def _make_connection(db, *, user_id: int, broker="zerodha", broker_user_id="ZU1"):
    conn = BrokerConnection(
        user_id=user_id,
        broker_name=broker,
        broker_user_id=broker_user_id,
    )
    db.add(conn)
    db.commit()
    db.refresh(conn)
    return conn


def _override_user(app, user: User, conn: BrokerConnection):
    class _ConnService:
        def get_connection(self, connection_id, user_id=None):
            if connection_id == conn.id and (user_id is None or user_id == user.id):
                return SimpleNamespace(
                    id=conn.id,
                    broker_name=conn.broker_name,
                    broker_user_id=conn.broker_user_id,
                    user_id=conn.user_id,
                    status="active",
                )
            return None

    app.dependency_overrides[get_broker_session_orchestrator] = lambda: SimpleNamespace(
        connection_service=_ConnService()
    )
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        user_id=user.id,
        email=user.email,
        trading_enabled=bool(user.trading_enabled),
        role="user",
        is_premium=False,
        active_broker_connection_id=conn.id,
    )


def _patch_connection_service(monkeypatch, db, conn):
    import api.dependencies as deps
    import api.routes.entry_strategy as entry_strategy_route

    class _Svc:
        def get_connection(self, connection_id, user_id=None):
            if connection_id != conn.id:
                return None
            if user_id is not None and conn.user_id != user_id:
                return None
            return conn

    monkeypatch.setattr(deps, 'get_broker_connection_service', lambda: _Svc())
    monkeypatch.setattr(deps, '_broker_connection_service', _Svc())
    monkeypatch.setattr(entry_strategy_route, 'get_broker_connection_service', lambda: _Svc(), raising=False)
    monkeypatch.setattr(
        entry_strategy_route,
        '_require_active_connection_scope',
        lambda *args, **kwargs: (conn.id, conn.broker_name, conn.broker_user_id),
    )


def _install_session(registry, *, user_id: int, connection_id: int, session_id: str = "sess-1"):
    record = SessionContext(
        session_id=session_id,
        broker_user_id="ZU1",
        broker_name="zerodha",
        created_at=datetime.now(timezone.utc),
        expires_at=None,
        broker=SimpleNamespace(),
        session_cache=SimpleNamespace(
            get_order_history=lambda: [],
            get_gtt_cache=lambda force_refresh=False: [],
            refresh_entry_levels=lambda: None,
        ),
        session_manager=SimpleNamespace(),
        user_record_id=user_id,
        trading_broker_connection_id=connection_id,
        market_data_connection_id=None,
        device_id=None,
    )
    with registry._lock:
        registry._records[session_id] = record
    return session_id


def _make_strategy(db, *, user_id: int, symbol="RELIANCE", broker="zerodha", broker_user_id="ZU1"):
    strategy = EntryStrategy(
        user_id=user_id,
        broker=broker,
        broker_user_id=broker_user_id,
        symbol=symbol,
        exchange="NSE",
        opportunity_state="ACTIVE",
        allocated=1000.0,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    db.add(strategy)
    db.flush()
    db.add_all(
        [
            EntryLevel(strategy_id=strategy.id, level_no=1, price=100.0, is_active=True),
            EntryLevel(strategy_id=strategy.id, level_no=2, price=95.0, is_active=True),
            EntryLevel(strategy_id=strategy.id, level_no=3, price=90.0, is_active=True),
        ]
    )
    db.commit()
    db.refresh(strategy)
    return strategy


def test_entry_strategy_edit_persists_current_values_without_history_snapshot(db_session):
    """Current strategy row/levels update in place; no historical version snapshot is created."""
    user = _make_user(db_session, email="edit@example.com")
    strategy = _make_strategy(db_session, user_id=user.id)

    # Simulate the route's inline-edit mutation (same DB operations, no version snapshot).
    levels = (
        db_session.query(EntryLevel)
        .filter(EntryLevel.strategy_id == strategy.id)
        .order_by(EntryLevel.level_no.asc())
        .all()
    )
    levels[0].price = 111.0
    strategy.updated_at = datetime.now(timezone.utc)
    strategy.last_entry_revision_at = datetime.now(timezone.utc)
    EntryOpportunityLifecycleService._invalidate_candidate_results(
        db_session, user_id=user.id, symbol=strategy.symbol, broker_connection_id=None
    )
    db_session.commit()

    db_session.expire_all()
    refreshed = db_session.query(EntryStrategy).filter_by(id=strategy.id).one()
    stored_levels = (
        db_session.query(EntryLevel)
        .filter(EntryLevel.strategy_id == strategy.id)
        .order_by(EntryLevel.level_no.asc())
        .all()
    )
    assert [lvl.price for lvl in stored_levels] == [111.0, 95.0, 90.0]
    assert refreshed.last_entry_revision_at is not None
    # Key invariant: no historical strategy version snapshot rows created.
    assert db_session.query(EntryStrategyVersion).filter_by(strategy_id=strategy.id).count() == 0


def test_historical_version_endpoints_are_retired(client, db_session, monkeypatch):
    user = _make_user(db_session, email="versions@example.com")
    conn = _make_connection(db_session, user_id=user.id)
    strategy = _make_strategy(db_session, user_id=user.id, symbol="TCS")
    _override_user(client.app, user, conn)
    _patch_connection_service(monkeypatch, db_session, conn)
    _install_session(client.app.state.test_session_registry, user_id=user.id, connection_id=conn.id)

    versions_resp = client.get(f"/entry-strategies/{strategy.symbol}/versions")
    restore_resp = client.post(f"/entry-strategies/{strategy.symbol}/restore/1")

    assert versions_resp.status_code in (404, 405)
    assert restore_resp.status_code in (404, 405)


def test_candidate_invalidation_after_strategy_edit_uses_succeeded_status(db_session):
    user = _make_user(db_session, email="invalidate@example.com")
    strategy = _make_strategy(db_session, user_id=user.id, symbol="INFY")
    job = Job(
        user_id=user.id,
        session_id="sess-1",
        job_type="candidate_generate",
        status="succeeded",
        result_json=json.dumps(
            {
                "candidates": [{"symbol": "INFY", "strategy_type": "MLE"}],
                "skipped": [],
                "strategy_watermark": {
                    "INFY": {
                        "opportunity_state": "ACTIVE",
                        "state_changed_at": None,
                        "updated_at": None,
                        "version": strategy.id,
                    }
                },
            }
        ),
    )
    db_session.add(job)
    db_session.commit()

    invalidated = EntryOpportunityLifecycleService._invalidate_candidate_results(
        db_session,
        user_id=user.id,
        symbol="INFY",
        broker_connection_id=None,
    )
    db_session.commit()
    db_session.refresh(job)

    assert invalidated == 1
    result = json.loads(job.result_json)
    assert result["stale"] is True
    assert "INFY" in result["staleness"]["invalidated_symbols"]


def test_entry_strategy_edit_invalidates_candidate_result(db_session):
    """Editing current strategy invalidates affected candidate-generation results."""
    user = _make_user(db_session, email="edit-invalidate@example.com")
    strategy = _make_strategy(db_session, user_id=user.id, symbol="HDFCBANK")
    db_session.add(
        Job(
            user_id=user.id,
            session_id="sess-1",
            job_type="candidate_generate",
            status="succeeded",
            result_json=json.dumps({"candidates": [{"symbol": "HDFCBANK"}], "skipped": []}),
        )
    )
    db_session.commit()

    # Same invalidation the route performs after a current-strategy edit.
    invalidated = EntryOpportunityLifecycleService._invalidate_candidate_results(
        db_session,
        user_id=user.id,
        symbol="HDFCBANK",
        broker_connection_id=None,
    )
    db_session.commit()

    assert invalidated == 1
    db_session.expire_all()
    job = db_session.query(Job).filter_by(user_id=user.id, job_type="candidate_generate").one()
    result = json.loads(job.result_json)
    assert result["stale"] is True
    assert "HDFCBANK" in result["staleness"]["invalidated_symbols"]
    # Current strategy remains present (no deletion/restore side effects).
    assert db_session.query(EntryStrategy).filter_by(id=strategy.id).count() == 1


def test_order_placement_records_not_deleted_by_maintenance(db_session):
    user = _make_user(db_session, email="order@example.com")
    for key, status in [
        ("k1", "completed"),
        ("k2", "failed"),
        ("k3", "partial"),
        ("k4", "uncertain"),
        ("k5", "in_flight"),
    ]:
        db_session.add(
            OrderPlacement(
                user_id=user.id,
                idempotency_key=key,
                request_hash="h" * 64,
                session_id="s1",
                status=status,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )
    db_session.commit()

    factory = sessionmaker(bind=db_session.get_bind())
    with patch.object(pm, "SessionLocal", factory):
        summary = pm.run_persistence_maintenance()

    assert summary["ok"] is True
    assert db_session.query(OrderPlacement).count() == 5


def test_entry_strategy_download_data_still_available(db_session):
    """Current strategy data remains exportable after version-history retirement."""
    user = _make_user(db_session, email="export@example.com")
    conn = _make_connection(db_session, user_id=user.id)
    strategy = _make_strategy(db_session, user_id=user.id, symbol="SBIN")

    rows = (
        db_session.query(EntryStrategy, EntryLevel)
        .join(EntryLevel, EntryLevel.strategy_id == EntryStrategy.id)
        .filter(
            EntryStrategy.user_id == user.id,
            EntryStrategy.broker == conn.broker_name,
            EntryStrategy.broker_user_id == conn.broker_user_id,
        )
        .all()
    )

    assert any(s.symbol == "SBIN" for s, _ in rows)
    # No version-history rows required for export.
    assert db_session.query(EntryStrategyVersion).filter_by(strategy_id=strategy.id).count() == 0





