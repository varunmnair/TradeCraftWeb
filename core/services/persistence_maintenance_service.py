"""Persistence maintenance / retention cleanup.

Safe, idempotent cleanup for approved retention policies.
- Never deletes pending/running/unresolved operational jobs.
- Never deletes OrderPlacement records (idempotency/safety evidence).
- Never activates broker sessions or touches OAuth/session lifecycle.
- Does not write to entry_strategy_versions (unused legacy table).
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select

from core.runtime.job_runner import (
    JOB_STATUS_FAILED,
    JOB_STATUS_PURGED,
    JOB_STATUS_SUCCEEDED,
)
from db.database import SessionLocal
from db.models import (
    AuditEvent,
    BrokerAuthState,
    BrokerConnection,
    EntryStrategyVersion,
    Job,
    OhlcvDaily,
    OrderPlacement,
    RefreshToken,
    SessionHolding,
    UserTrade,
)

logger = logging.getLogger("tradecraftx.persistence_maintenance")


def _env_int(name: str, default: int) -> int:
    """Read a non-negative retention window from the environment."""
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        logger.warning("Invalid integer for %s=%r; using default %s", name, raw, default)
        return default
    return max(0, value)


# Configurable, conservative retention windows (days, except OAuth state minutes).
AUTH_STATE_GRACE_MINUTES = _env_int("PERSISTENCE_AUTH_STATE_GRACE_MINUTES", 5)
REFRESH_TOKEN_EXPIRED_GRACE_DAYS = _env_int("PERSISTENCE_REFRESH_TOKEN_EXPIRED_DAYS", 7)
REFRESH_TOKEN_REVOKED_RETENTION_DAYS = _env_int("PERSISTENCE_REFRESH_TOKEN_REVOKED_DAYS", 30)
SESSION_HOLDING_RETENTION_DAYS = _env_int("PERSISTENCE_SESSION_HOLDING_RETENTION_DAYS", 2)
COMPLETED_JOB_RETENTION_DAYS = _env_int("PERSISTENCE_COMPLETED_JOB_RETENTION_DAYS", 7)
FAILED_JOB_RETENTION_DAYS = _env_int("PERSISTENCE_FAILED_JOB_RETENTION_DAYS", 7)
PURGED_JOB_RETENTION_DAYS = _env_int("PERSISTENCE_PURGED_JOB_RETENTION_DAYS", 7)

# Retained for backwards compatibility with any callers reading the old name.
JOB_RETENTION_DAYS = COMPLETED_JOB_RETENTION_DAYS


def _utcnow() -> datetime:
    # DB columns are timezone-naive UTC (server_default=func.now() and MySQL DATETIME).
    # Use naive UTC for all SQL comparisons to avoid driver/tz serialization mismatches.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _table_count(db, model) -> int:
    return int(db.execute(select(func.count()).select_from(model)).scalar() or 0)


def cleanup_broker_auth_states(db, *, now: datetime | None = None) -> int:
    now = now or _utcnow()
    cutoff = now - timedelta(minutes=AUTH_STATE_GRACE_MINUTES)
    stmt = delete(BrokerAuthState).where(BrokerAuthState.expires_at < cutoff)
    result = db.execute(stmt)
    return int(result.rowcount or 0)


def cleanup_refresh_tokens(db, *, now: datetime | None = None) -> int:
    now = now or _utcnow()
    expired_cutoff = now - timedelta(days=REFRESH_TOKEN_EXPIRED_GRACE_DAYS)
    revoked_cutoff = now - timedelta(days=REFRESH_TOKEN_REVOKED_RETENTION_DAYS)
    stmt = delete(RefreshToken).where(
        (RefreshToken.expires_at < expired_cutoff)
        | ((RefreshToken.revoked_at.is_not(None)) & (RefreshToken.revoked_at < revoked_cutoff))
    )
    result = db.execute(stmt)
    return int(result.rowcount or 0)


def cleanup_stale_session_holdings(
    db, *, now: datetime | None = None, active_session_ids: set[str] | None = None
) -> int:
    """Delete stale session snapshot rows.

    Session runtime is in-memory; after restart there are no active sessions.
    During runtime, only rows not belonging to active sessions and older than
    the retention window are removed.
    """
    now = now or _utcnow()
    cutoff = now - timedelta(days=SESSION_HOLDING_RETENTION_DAYS)
    active_session_ids = {str(s) for s in (active_session_ids or set()) if s}

    if not active_session_ids:
        stmt = delete(SessionHolding).where(SessionHolding.fetched_at < cutoff)
        result = db.execute(stmt)
        return int(result.rowcount or 0)

    stmt = delete(SessionHolding).where(
        SessionHolding.fetched_at < cutoff,
        SessionHolding.session_id.not_in(active_session_ids),
    )
    result = db.execute(stmt)
    return int(result.rowcount or 0)


def _json_field(payload: str | None, key: str) -> str:
    if not payload:
        return ""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get(key) or "").strip().upper()


def _exit_trading_type(result_json: str | None, payload_json: str | None) -> str:
    """Resolve the trading_type of an exit_candidate_generate result."""
    return _json_field(result_json, "trading_type") or _json_field(payload_json, "trading_type")


def _required_result_job_ids(db) -> set[int]:
    """Resolve job IDs that back get_latest_result() lookups.

    JobRunner.get_latest_result() filters (session_id, job_type, status='succeeded')
    and orders by updated_at descending. Keep the same newest row per scope, with
    id descending as a deterministic tie-breaker.

    exit_candidate_generate results are tagged by trading_type (SWING/LONG/DAY),
    which are NOT interchangeable, so keep the newest succeeded row for each
    distinct trading_type in a session as well.
    """
    keep_ids: set[int] = set()
    seen_scopes: set[tuple[str, str]] = set()
    rows = db.execute(
        select(Job.id, Job.session_id, Job.job_type)
        .where(Job.status == JOB_STATUS_SUCCEEDED)
        .order_by(Job.updated_at.desc(), Job.id.desc())
    ).all()
    for job_id, session_id, job_type in rows:
        scope = (str(session_id or ""), str(job_type or ""))
        if scope not in seen_scopes:
            seen_scopes.add(scope)
            keep_ids.add(int(job_id))

    seen_exit_scopes: set[tuple[str, str, str]] = set()
    exit_rows = db.execute(
        select(Job.id, Job.session_id, Job.job_type, Job.result_json, Job.payload_json)
        .where(
            Job.status == JOB_STATUS_SUCCEEDED,
            Job.job_type == "exit_candidate_generate",
        )
        .order_by(Job.updated_at.desc(), Job.id.desc())
    ).all()
    for job_id, session_id, job_type, result_json, payload_json in exit_rows:
        trading_type = _exit_trading_type(result_json, payload_json)
        scope = (str(session_id or ""), str(job_type or ""), trading_type)
        if scope not in seen_exit_scopes:
            seen_exit_scopes.add(scope)
            keep_ids.add(int(job_id))
    return keep_ids


def cleanup_jobs(
    db,
    *,
    now: datetime | None = None,
    completed_days: int | None = None,
    failed_days: int | None = None,
    purged_days: int | None = None,
) -> int:
    """Delete old succeeded/failed/purged jobs, preserving required latest results.

    Never deletes pending/running or other unresolved operational jobs.
    """
    now = now or _utcnow()
    completed_cutoff = now - timedelta(
        days=COMPLETED_JOB_RETENTION_DAYS if completed_days is None else completed_days
    )
    failed_cutoff = now - timedelta(
        days=FAILED_JOB_RETENTION_DAYS if failed_days is None else failed_days
    )
    purged_cutoff = now - timedelta(
        days=PURGED_JOB_RETENTION_DAYS if purged_days is None else purged_days
    )

    # Resolve keep IDs first in Python: MySQL rejects DELETE ... WHERE id NOT IN
    # (SELECT ... FROM the same table).
    keep_ids = _required_result_job_ids(db)

    stmt = delete(Job).where(
        or_(
            (Job.status == JOB_STATUS_SUCCEEDED) & (Job.updated_at < completed_cutoff),
            (Job.status == JOB_STATUS_FAILED) & (Job.updated_at < failed_cutoff),
            (Job.status == JOB_STATUS_PURGED) & (Job.updated_at < purged_cutoff),
        )
    )
    if keep_ids:
        stmt = stmt.where(Job.id.not_in(keep_ids))
    result = db.execute(stmt.execution_options(synchronize_session=False))
    return int(result.rowcount or 0)


TRACKED_TABLES = {
    "broker_auth_states": BrokerAuthState,
    "refresh_tokens": RefreshToken,
    "session_holdings": SessionHolding,
    "jobs": Job,
    "order_placements": OrderPlacement,
    "entry_strategy_versions": EntryStrategyVersion,
    "audit_events": AuditEvent,
    "user_trades": UserTrade,
    "ohlcv_daily": OhlcvDaily,
    "broker_connections": BrokerConnection,
}


def get_persistence_metrics(db) -> dict[str, int | None]:
    """Row counts for key persistence tables (operational instrumentation)."""
    metrics: dict[str, int | None] = {}
    for name, model in TRACKED_TABLES.items():
        try:
            metrics[name] = _table_count(db, model)
        except Exception:
            metrics[name] = None
    return metrics


def run_persistence_maintenance(
    *, active_session_ids: set[str] | None = None, session_factory=SessionLocal
) -> dict[str, Any]:
    """Run all approved safe retention cleanups. Idempotent."""
    db = session_factory()
    summary: dict[str, Any] = {
        "ok": True,
        "deleted": {},
        "counts_before": get_persistence_metrics(db),
        "counts_after": {},
    }
    try:
        now = _utcnow()
        summary["deleted"]["broker_auth_states"] = cleanup_broker_auth_states(db, now=now)
        summary["deleted"]["refresh_tokens"] = cleanup_refresh_tokens(db, now=now)
        summary["deleted"]["session_holdings"] = cleanup_stale_session_holdings(
            db, now=now, active_session_ids=active_session_ids
        )
        summary["deleted"]["jobs"] = cleanup_jobs(db, now=now)
        db.commit()

        summary["counts_after"] = get_persistence_metrics(db)

        logger.info("Persistence maintenance completed: %s", summary["deleted"])
        return summary
    except Exception as exc:
        db.rollback()
        logger.warning("Persistence maintenance failed: %s", exc)
        return {"ok": False, "error": str(exc), "deleted": summary.get("deleted", {})}
    finally:
        db.close()
