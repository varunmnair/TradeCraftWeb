"""Tests for approved persistence retention cleanup policies."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy.orm import sessionmaker

from api.dependencies import require_admin
from core.auth.context import UserContext
from core.runtime.job_runner import JobRunner
from core.services import persistence_maintenance_service as pm
from db import models


def _factory(db_session):
    return sessionmaker(bind=db_session.get_bind())


def _past(days: int = 0, minutes: int = 0):
    return datetime.now(timezone.utc) - timedelta(days=days, minutes=minutes)


def _user(db, email: str) -> models.User:
    user = models.User(email=email)
    db.add(user)
    db.flush()
    db.add(models.UserIdentity(user_id=user.id, provider="password", password_hash="x"))
    db.commit()
    return user


def test_cleanup_broker_auth_states_only_expired(db_session):
    db = db_session
    user = _user(db, "auth_state@example.com")
    conn = models.BrokerConnection(user_id=user.id, broker_name="zerodha", broker_user_id="Z1")
    db.add(conn)
    db.flush()
    db.add(
        models.BrokerAuthState(
            user_id=user.id,
            connection_id=conn.id,
            broker_name="zerodha",
            state_token="old-state",
            expires_at=_past(minutes=30),
        )
    )
    db.add(
        models.BrokerAuthState(
            user_id=user.id,
            connection_id=conn.id,
            broker_name="zerodha",
            state_token="fresh-state",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
    )
    db.commit()

    with _factory(db)() as maintenance_db:
        deleted = pm.cleanup_broker_auth_states(maintenance_db)

    assert deleted == 1
    tokens = [r.state_token for r in db.query(models.BrokerAuthState).all()]
    assert tokens == ["fresh-state"]


def test_cleanup_refresh_tokens_expired_and_revoked(db_session):
    db = db_session
    user = _user(db, "tokens@example.com")
    db.add_all(
        [
            models.RefreshToken(
                user_id=user.id, token_hash="old-expired", expires_at=_past(days=10)
            ),
            models.RefreshToken(
                user_id=user.id, token_hash="fresh-expired", expires_at=_past(days=1)
            ),
            models.RefreshToken(
                user_id=user.id,
                token_hash="old-revoked",
                expires_at=datetime.now(timezone.utc) + timedelta(days=5),
                revoked_at=_past(days=60),
            ),
            models.RefreshToken(
                user_id=user.id,
                token_hash="active",
                expires_at=datetime.now(timezone.utc) + timedelta(days=5),
            ),
        ]
    )
    db.commit()

    with _factory(db)() as maintenance_db:
        deleted = pm.cleanup_refresh_tokens(maintenance_db)

    assert deleted == 2
    assert {r.token_hash for r in db.query(models.RefreshToken).all()} == {
        "fresh-expired",
        "active",
    }


def test_cleanup_jobs_keeps_latest_succeeded_running_and_pending(db_session):
    db = db_session
    user = _user(db, "jobs@example.com")
    # Older row has higher id but older updated_at; latest by updated_at must be kept.
    old_latest_by_id = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="candidate_generate",
        status="succeeded",
        updated_at=_past(days=10),
        result_json='{"old": true}',
    )
    db.add(old_latest_by_id)
    db.flush()
    latest_by_updated_at = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="candidate_generate",
        status="succeeded",
        updated_at=_past(days=1),
        result_json='{"latest": true}',
    )
    running = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="candidate_generate",
        status="running",
        updated_at=_past(days=10),
    )
    pending = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="candidate_generate",
        status="pending",
        updated_at=_past(days=10),
    )
    failed = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="candidate_generate",
        status="failed",
        updated_at=_past(days=10),
    )
    db.add_all([latest_by_updated_at, running, pending, failed])
    db.commit()
    old_id = old_latest_by_id.id
    latest_id = latest_by_updated_at.id
    running_id = running.id
    pending_id = pending.id

    factory = _factory(db)
    with factory() as maintenance_db:
        deleted = pm.cleanup_jobs(maintenance_db)
        maintenance_db.commit()

    assert deleted == 2  # old succeeded + failed
    db.expire_all()
    remaining = db.query(models.Job).order_by(models.Job.id).all()
    remaining_ids = {r.id for r in remaining}
    assert old_id not in remaining_ids
    assert latest_id in remaining_ids
    assert running_id in remaining_ids
    assert pending_id in remaining_ids

    runner = JobRunner(session_factory=factory)
    latest = runner.get_latest_result(session_id="s1", job_type="candidate_generate")
    assert latest == {"latest": True}


def test_cleanup_jobs_deletes_old_purged_but_not_recent_or_unresolved(db_session):
    db = db_session
    user = _user(db, "purged@example.com")
    old_purged = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="plan_generate",
        status="purged",
        updated_at=_past(days=10),
        result_json=None,
    )
    recent_purged = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="plan_generate",
        status="purged",
        updated_at=_past(days=1),
        result_json=None,
    )
    running = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="plan_generate",
        status="running",
        updated_at=_past(days=30),
    )
    db.add_all([old_purged, recent_purged, running])
    db.commit()
    old_purged_id = old_purged.id
    recent_purged_id = recent_purged.id
    running_id = running.id

    with _factory(db)() as maintenance_db:
        deleted = pm.cleanup_jobs(maintenance_db)

    assert deleted == 1
    db.expire_all()
    remaining = {r.id for r in db.query(models.Job).all()}
    assert old_purged_id not in remaining
    assert recent_purged_id in remaining
    assert running_id in remaining


def test_cleanup_jobs_preserves_exit_candidate_results_per_trading_type(db_session):
    db = db_session
    user = _user(db, "exit@example.com")
    jobs = [
        models.Job(
            user_id=user.id,
            session_id="s1",
            job_type="exit_candidate_generate",
            status="succeeded",
            updated_at=_past(days=10),
            result_json='{"trading_type":"SWING","candidates":[{"symbol":"A"}]}',
        ),
        models.Job(
            user_id=user.id,
            session_id="s1",
            job_type="exit_candidate_generate",
            status="succeeded",
            updated_at=_past(days=9),
            result_json='{"trading_type":"LONG","candidates":[{"symbol":"B"}]}',
        ),
        models.Job(
            user_id=user.id,
            session_id="s1",
            job_type="exit_candidate_generate",
            status="succeeded",
            updated_at=_past(days=8),
            result_json='{"trading_type":"DAY","candidates":[{"symbol":"C"}]}',
        ),
        models.Job(
            user_id=user.id,
            session_id="s1",
            job_type="exit_candidate_generate",
            status="succeeded",
            updated_at=_past(days=11),
            result_json='{"trading_type":"SWING","candidates":[{"symbol":"OLD"}]}',
        ),
    ]
    db.add_all(jobs)
    db.commit()

    with _factory(db)() as maintenance_db:
        deleted = pm.cleanup_jobs(maintenance_db)

    assert deleted == 1
    remaining = db.query(models.Job).filter(models.Job.job_type == "exit_candidate_generate").all()
    trading_types = {
        (r.result_json and __import__("json").loads(r.result_json).get("trading_type"))
        for r in remaining
    }
    assert trading_types == {"SWING", "LONG", "DAY"}
    assert len(remaining) == 3


def test_cleanup_jobs_respects_configurable_windows(db_session):
    db = db_session
    user = _user(db, "config@example.com")
    old_failed = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="candidate_generate",
        status="failed",
        updated_at=_past(days=2),
    )
    old_purged = models.Job(
        user_id=user.id,
        session_id="s1",
        job_type="candidate_generate",
        status="purged",
        updated_at=_past(days=2),
    )
    db.add_all([old_failed, old_purged])
    db.commit()

    with _factory(db)() as maintenance_db:
        deleted = pm.cleanup_jobs(maintenance_db, failed_days=1, purged_days=30)

    assert deleted == 1
    remaining = [r.status for r in db.query(models.Job).all()]
    assert remaining == ["purged"]


def test_order_placements_not_auto_deleted_by_maintenance(db_session):
    db = db_session
    user = _user(db, "placements@example.com")
    rows = [
        ("done", "completed"),
        ("gone", "failed"),
        ("partial", "partial"),
        ("uncertain", "uncertain"),
        ("flight", "in_flight"),
        ("queued", "queued"),
    ]
    for key, status in rows:
        db.add(
            models.OrderPlacement(
                user_id=user.id,
                idempotency_key=key,
                request_hash="h" * 64,
                session_id="s1",
                status=status,
                updated_at=_past(days=90),
            )
        )
    db.commit()

    factory = _factory(db)
    with patch.object(pm, "SessionLocal", factory):
        summary = pm.run_persistence_maintenance()

    assert summary["ok"] is True
    assert "order_placements" not in summary["deleted"]
    assert {r.idempotency_key for r in db.query(models.OrderPlacement).all()} == {
        "done",
        "gone",
        "partial",
        "uncertain",
        "flight",
        "queued",
    }


def test_cleanup_stale_session_holdings_respects_active_sessions(db_session):
    db = db_session
    user = _user(db, "holdings@example.com")
    for session_id in ("stale", "active", "fresh"):
        db.add(
            models.SessionHolding(
                user_id=user.id,
                session_id=session_id,
                symbol="RELIANCE",
                fetched_at=_past(days=1 if session_id == "fresh" else 10),
            )
        )
    db.commit()

    with _factory(db)() as maintenance_db:
        deleted = pm.cleanup_stale_session_holdings(
            maintenance_db, active_session_ids={"active"}
        )

    assert deleted == 1
    assert {r.session_id for r in db.query(models.SessionHolding).all()} == {
        "active",
        "fresh",
    }


def test_run_persistence_maintenance_uses_injected_factory(db_session):
    factory = _factory(db_session)
    with patch.object(pm, "SessionLocal", factory):
        summary = pm.run_persistence_maintenance(active_session_ids={"active"})
    assert summary["ok"] is True
    assert set(summary["counts_before"]) == set(pm.TRACKED_TABLES)
    assert set(summary["deleted"]) == {
        "broker_auth_states",
        "refresh_tokens",
        "session_holdings",
        "jobs",
    }
    assert "order_placements" not in summary["deleted"]
    assert "entry_strategy_versions" not in summary["deleted"]


def test_admin_persistence_endpoints(client, db_session):
    admin = UserContext(user_id=1, email="admin@example.com", role="admin")
    client.app.dependency_overrides[require_admin] = lambda: admin
    try:
        metrics = client.get("/admin/persistence/metrics")
        assert metrics.status_code == 200
        assert "jobs" in metrics.json()["tables"]

        with patch.object(pm, "SessionLocal", _factory(db_session)):
            run = client.post("/admin/persistence/maintenance")
        assert run.status_code == 200
        assert run.json()["ok"] is True
        assert "jobs" in run.json()["deleted"]
        assert "order_placements" not in run.json()["deleted"]
    finally:
        client.app.dependency_overrides.pop(require_admin, None)
