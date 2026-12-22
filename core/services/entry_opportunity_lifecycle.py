"""Lifecycle service for EntryStrategy opportunity states.

Phase 1 provided definitions, validation, read helpers, serialization, and
default-state handling. Phase 2 adds guarded transitions, review due,
audit integration, and stale-candidate invalidation hooks.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy.orm import Session

from core.runtime.job_runner import JOB_STATUS_SUCCEEDED
from db import models

logger = logging.getLogger("tradecraftx.lifecycle")


class OpportunityState(str, Enum):
    ACTIVE = "ACTIVE"
    BANKED = "BANKED"


DEFAULT_OPPORTUNITY_STATE = OpportunityState.ACTIVE
ALLOWED_OPPORTUNITY_STATES = tuple(state.value for state in OpportunityState)

# Review age baseline fallback for migrated/legacy rows that have no
# last_reviewed_at and no activated_at. We use state_changed_at, then
# updated_at, then created_at. This preserves a stable baseline without
# resetting review age on routine refreshes/edits.
REVIEW_BASELINE_FALLBACK_ORDER = (
    "last_reviewed_at",
    "activated_at",
    "state_changed_at",
    "updated_at",
    "created_at",
)


@dataclass(frozen=True)
class OpportunityLifecycleSnapshot:
    opportunity_state: str
    activated_at: datetime | None
    banked_at: datetime | None
    last_reviewed_at: datetime | None
    state_changed_at: datetime | None
    state_reason: str | None


@dataclass
class LifecycleGuardrailContext:
    """Broker/session data needed for lifecycle guardrails."""

    user_id: int
    broker_connection_id: int | None
    broker_name: str | None
    broker_user_id: str | None
    session_id: str | None = None
    session_cache: Any = None
    session_registry: Any = None


class LifecycleTransitionError(ValueError):
    def __init__(self, message: str, *, reason_code: str = "INVALID_TRANSITION", details: dict | None = None):
        super().__init__(message)
        self.reason_code = reason_code
        self.details = details or {}


class EntryOpportunityLifecycleService:
    """Lifecycle helpers and Phase 2 guarded transitions for EntryStrategy records."""

    @staticmethod
    def normalize_state(value: Any) -> str:
        state = str(value or DEFAULT_OPPORTUNITY_STATE.value).strip().upper()
        if state not in ALLOWED_OPPORTUNITY_STATES:
            raise ValueError(
                f"Invalid opportunity_state '{value}'. Allowed: {', '.join(ALLOWED_OPPORTUNITY_STATES)}"
            )
        return state

    @classmethod
    def get_state(cls, strategy: Any) -> str:
        raw = getattr(strategy, "opportunity_state", None)
        try:
            return cls.normalize_state(raw)
        except ValueError:
            return DEFAULT_OPPORTUNITY_STATE.value

    @classmethod
    def is_active(cls, strategy: Any) -> bool:
        return cls.get_state(strategy) == OpportunityState.ACTIVE.value

    @classmethod
    def is_banked(cls, strategy: Any) -> bool:
        return cls.get_state(strategy) == OpportunityState.BANKED.value

    @classmethod
    def snapshot(cls, strategy: Any) -> OpportunityLifecycleSnapshot:
        return OpportunityLifecycleSnapshot(
            opportunity_state=cls.get_state(strategy),
            activated_at=getattr(strategy, "activated_at", None),
            banked_at=getattr(strategy, "banked_at", None),
            last_reviewed_at=getattr(strategy, "last_reviewed_at", None),
            state_changed_at=getattr(strategy, "state_changed_at", None),
            state_reason=getattr(strategy, "state_reason", None),
        )

    @classmethod
    def serialize(cls, strategy: Any) -> dict[str, Any]:
        snap = cls.snapshot(strategy)
        return {
            "opportunity_state": snap.opportunity_state,
            "activated_at": snap.activated_at,
            "banked_at": snap.banked_at,
            "last_reviewed_at": snap.last_reviewed_at,
            "state_changed_at": snap.state_changed_at,
            "state_reason": snap.state_reason,
        }

    @staticmethod
    def default_state_fields(now: datetime | None = None) -> dict[str, Any]:
        """Defaults for new records. Timestamps are left unset except state metadata is optional."""
        return {
            "opportunity_state": DEFAULT_OPPORTUNITY_STATE.value,
            "activated_at": None,
            "banked_at": None,
            "last_reviewed_at": None,
            "state_changed_at": None,
            "state_reason": None,
        }

    # ------------------------------------------------------------------
    # Review due
    # ------------------------------------------------------------------

    @staticmethod
    def _as_utc(dt: datetime | None) -> datetime | None:
        if dt is None:
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @classmethod
    def review_baseline(cls, strategy: Any) -> datetime | None:
        """Return timestamp used for review age calculation.

        Fallback order for migrated/legacy rows:
        last_reviewed_at -> activated_at -> state_changed_at -> updated_at -> created_at.
        This is documented so migrated strategies without explicit review/activation
        timestamps still get a stable, non-refreshing baseline.
        """
        for attr in REVIEW_BASELINE_FALLBACK_ORDER:
            value = getattr(strategy, attr, None)
            if value is not None:
                return cls._as_utc(value)
        return None

    @classmethod
    def review_age_days(cls, strategy: Any, now: datetime | None = None) -> int | None:
        baseline = cls.review_baseline(strategy)
        if baseline is None:
            return None
        now_utc = cls._as_utc(now) or datetime.now(timezone.utc)
        delta = now_utc - baseline
        return max(0, int(delta.total_seconds() // 86400))

    @classmethod
    def is_review_due(
        cls,
        strategy: Any,
        review_days: int = 60,
        now: datetime | None = None,
    ) -> bool:
        age = cls.review_age_days(strategy, now=now)
        if age is None:
            return False
        try:
            threshold = int(review_days)
        except Exception:
            threshold = 60
        if threshold <= 0:
            threshold = 60
        return age >= threshold

    @classmethod
    def review_fields(
        cls,
        strategy: Any,
        review_days: int = 60,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        age = cls.review_age_days(strategy, now=now)
        return {
            "review_age_days": age,
            "review_due": cls.is_review_due(strategy, review_days=review_days, now=now),
        }

    # ------------------------------------------------------------------
    # Symbol identity / scope helpers
    # ------------------------------------------------------------------

    @staticmethod
    def normalize_symbol(symbol: str | None) -> str:
        return str(symbol or "").replace("-BE", "").replace("#", "").strip().upper()

    @classmethod
    def symbols_match(cls, left: str | None, right: str | None) -> bool:
        return cls.normalize_symbol(left) == cls.normalize_symbol(right)

    @staticmethod
    def _strategy_belongs_to_scope(
        strategy: models.EntryStrategy,
        *,
        user_id: int,
        broker: str | None,
        broker_user_id: str | None,
    ) -> bool:
        if strategy.user_id != user_id:
            return False
        if broker and strategy.broker != broker:
            return False
        if broker_user_id and strategy.broker_user_id not in (None, broker_user_id):
            return False
        return True

    @classmethod
    def get_strategy_for_scope(
        cls,
        db: Session,
        *,
        user_id: int,
        symbol: str,
        broker: str | None,
        broker_user_id: str | None,
    ) -> models.EntryStrategy | None:
        sym = cls.normalize_symbol(symbol)
        query = db.query(models.EntryStrategy).filter(
            models.EntryStrategy.user_id == user_id,
            models.EntryStrategy.symbol == sym,
        )
        if broker:
            query = query.filter(models.EntryStrategy.broker == broker)
        if broker_user_id:
            from sqlalchemy import or_

            query = query.filter(
                or_(
                    models.EntryStrategy.broker_user_id == broker_user_id,
                    models.EntryStrategy.broker_user_id.is_(None),
                )
            )
        return query.first()

    # ------------------------------------------------------------------
    # Guardrails
    # ------------------------------------------------------------------

    @classmethod
    def _has_current_holding(
        cls, strategy: models.EntryStrategy, ctx: LifecycleGuardrailContext
    ) -> tuple[bool | None, str | None]:
        """Return (has_holding, error_code). None means unavailable/uncertain."""
        symbol = cls.normalize_symbol(strategy.symbol)
        cache = ctx.session_cache

        # Prefer live session cache holdings when available.
        if cache is not None:
            try:
                if hasattr(cache, "is_stale") and cache.is_stale():
                    # Attempt refresh; if it fails, fail safely.
                    if hasattr(cache, "refresh_holdings"):
                        cache.refresh_holdings()
                    elif hasattr(cache, "refresh_all_caches"):
                        cache.refresh_all_caches()
                holdings = cache.get_holdings() if hasattr(cache, "get_holdings") else getattr(cache, "holdings", [])
                for h in holdings or []:
                    hs = cls.normalize_symbol(h.get("symbol") or h.get("tradingsymbol"))
                    if hs == symbol:
                        qty = float(h.get("quantity") or h.get("qty") or 0)
                        if qty > 0:
                            return True, None
                return False, None
            except Exception as e:
                logger.warning("Holding check failed for %s: %s", symbol, e)
                return None, "ORDER_STATE_UNAVAILABLE"

        # Fallback: session-scoped DB holdings for the active session only.
        if ctx.session_id:
            try:
                from db.database import SessionLocal

                db = SessionLocal()
                try:
                    row = (
                        db.query(models.SessionHolding)
                        .filter(
                            models.SessionHolding.session_id == ctx.session_id,
                            models.SessionHolding.symbol == symbol,
                        )
                        .first()
                    )
                    if row and int(row.quantity or 0) > 0:
                        return True, None
                    # If we have no session cache and DB has no row, we cannot be
                    # certain there is no holding without broker/session data.
                    return None, "ORDER_STATE_UNAVAILABLE"
                finally:
                    db.close()
            except Exception as e:
                logger.warning("SessionHolding lookup failed for %s: %s", symbol, e)
                return None, "ORDER_STATE_UNAVAILABLE"

        return None, "ORDER_STATE_UNAVAILABLE"

    @classmethod
    def _active_buy_gtts(
        cls, strategy: models.EntryStrategy, ctx: LifecycleGuardrailContext
    ) -> tuple[list[dict[str, Any]] | None, str | None]:
        symbol = cls.normalize_symbol(strategy.symbol)
        cache = ctx.session_cache
        if cache is None:
            return None, "ORDER_STATE_UNAVAILABLE"
        try:
            if hasattr(cache, "is_stale") and cache.is_stale():
                if hasattr(cache, "refresh_gtt_cache"):
                    cache.refresh_gtt_cache()
                elif hasattr(cache, "refresh_all_caches"):
                    cache.refresh_all_caches()
            gtts = cache.get_gtt_cache() if hasattr(cache, "get_gtt_cache") else getattr(cache, "gtt_cache", [])
            active: list[dict[str, Any]] = []
            for g in gtts or []:
                details = g if isinstance(g, dict) else {}
                # Support parsed dicts or raw broker objects with best-effort attrs.
                status = str(details.get("status") or getattr(g, "status", "")).lower()
                txn = str(
                    details.get("transaction_type")
                    or details.get("transactionType")
                    or getattr(g, "transaction_type", "")
                ).upper()
                sym = cls.normalize_symbol(details.get("symbol") or details.get("tradingsymbol") or getattr(g, "symbol", None))
                if not sym and isinstance(details.get("condition"), dict):
                    sym = cls.normalize_symbol(details["condition"].get("tradingsymbol"))
                if not sym and isinstance(details.get("orders"), list) and details["orders"]:
                    first = details["orders"][0] or {}
                    if isinstance(first, dict):
                        txn = str(first.get("transaction_type") or txn).upper()
                if status == "active" and txn == "BUY" and sym == symbol:
                    active.append(details if isinstance(details, dict) else {"symbol": sym, "status": status})
            return active, None
        except Exception as e:
            logger.warning("GTT check failed for %s: %s", symbol, e)
            return None, "ORDER_STATE_UNAVAILABLE"

    @classmethod
    def _other_outstanding_buy_orders(
        cls, strategy: models.EntryStrategy, ctx: LifecycleGuardrailContext
    ) -> tuple[list[dict[str, Any]] | None, str | None]:
        """Check regular/open BUY orders. Fails safe if broker state cannot be determined."""
        symbol = cls.normalize_symbol(strategy.symbol)
        cache = ctx.session_cache
        broker = getattr(cache, "broker", None) if cache is not None else None
        if broker is None:
            return None, "ORDER_STATE_UNAVAILABLE"

        # Try common broker APIs defensively, including underlying clients.
        candidates = [broker]
        for attr in ("kite", "client", "_client", "api", "upstox"):
            obj = getattr(broker, attr, None)
            if obj is not None:
                candidates.append(obj)

        orders = None
        errors: list[str] = []
        for obj in candidates:
            for method_name in ("get_orders", "orders", "get_open_orders", "get_order_book", "order_book"):
                method = getattr(obj, method_name, None)
                if not callable(method):
                    continue
                try:
                    orders = method()
                    break
                except Exception as e:
                    errors.append(f"{type(obj).__name__}.{method_name}:{e}")
            if orders is not None:
                break

        if orders is None:
            # No supported API. We cannot prove there are no outstanding BUY orders.
            logger.warning(
                "No broker order API available for outstanding BUY check: broker=%s symbol=%s errors=%s",
                ctx.broker_name,
                symbol,
                errors,
            )
            return None, "ORDER_STATE_UNAVAILABLE"

        outstanding: list[dict[str, Any]] = []
        for o in orders or []:
            if not isinstance(o, dict):
                continue
            status = str(o.get("status") or "").lower()
            txn = str(o.get("transaction_type") or o.get("side") or "").upper()
            sym = cls.normalize_symbol(o.get("tradingsymbol") or o.get("symbol"))
            # Conservative: treat common open/pending statuses as outstanding.
            if txn == "BUY" and sym == symbol and status in {
                "open",
                "pending",
                "trigger pending",
                "put order req received",
                "validation pending",
                "modify pending",
                "cancel pending",
                "after market order req received",
                "amo req received",
            }:
                outstanding.append(o)
        return outstanding, None

    @classmethod
    def _unresolved_placement_operations(
        cls, strategy: models.EntryStrategy, ctx: LifecycleGuardrailContext
    ) -> tuple[list[models.OrderPlacement], str | None]:
        symbol = cls.normalize_symbol(strategy.symbol)
        try:
            from db.database import SessionLocal

            db = SessionLocal()
            try:
                query = db.query(models.OrderPlacement).filter(
                    models.OrderPlacement.user_id == ctx.user_id,
                    models.OrderPlacement.status == "in_flight",
                )
                if ctx.broker_connection_id is not None:
                    query = query.filter(
                        models.OrderPlacement.broker_connection_id == ctx.broker_connection_id
                    )
                rows = query.all()
                unresolved = []
                for row in rows:
                    # Best-effort symbol scoping from request payload in result/error is not reliable;
                    # request_hash only. Use stored result_json/error_json if present, else be conservative
                    # when connection-scoped in-flight exists and symbol cannot be determined.
                    payload_text = (row.result_json or "") + "\n" + (row.error_json or "")
                    if symbol and symbol in payload_text.upper():
                        unresolved.append(row)
                        continue
                    # Conservative fallback: if in-flight exists for same connection and no symbol evidence,
                    # treat as unresolved for safety.
                    if ctx.broker_connection_id is not None and row.broker_connection_id == ctx.broker_connection_id:
                        # Try to inspect payload hash impossible; include only when payload indicates candidate/order
                        # without symbol or explicitly unknown. Better safe: include.
                        unresolved.append(row)
                return unresolved, None
            finally:
                db.close()
        except Exception as e:
            logger.warning("Unresolved placement check failed for %s: %s", symbol, e)
            return [], "ORDER_STATE_UNAVAILABLE"

    @classmethod
    def _validate_data_freshness(cls, ctx: LifecycleGuardrailContext) -> str | None:
        cache = ctx.session_cache
        if cache is None:
            return "ORDER_STATE_UNAVAILABLE"
        try:
            stale = bool(cache.is_stale()) if hasattr(cache, "is_stale") else True
            if stale:
                # Attempt refresh; if still stale/unavailable, fail safe.
                if hasattr(cache, "refresh_all_caches"):
                    cache.refresh_all_caches()
                stale = bool(cache.is_stale()) if hasattr(cache, "is_stale") else False
            return "ORDER_STATE_UNAVAILABLE" if stale else None
        except Exception as e:
            logger.warning("Data freshness check failed: %s", e)
            return "ORDER_STATE_UNAVAILABLE"

    @classmethod
    def _ensure_entry_levels_valid(cls, strategy: models.EntryStrategy, db: Session) -> None:
        levels = (
            db.query(models.EntryLevel)
            .filter(models.EntryLevel.strategy_id == strategy.id, models.EntryLevel.is_active.is_(True))
            .order_by(models.EntryLevel.level_no.asc())
            .all()
        )
        prices = [float(lvl.price) for lvl in levels if lvl.price is not None and float(lvl.price) > 0]
        if len(prices) < 1:
            raise LifecycleTransitionError(
                "Entry levels must be approved and valid before activation.",
                reason_code="INVALID_ENTRY_LEVELS",
            )
        # Descending order by level number (E1 highest to En lowest) is expected in this app.
        for i in range(len(prices) - 1):
            if prices[i] <= prices[i + 1]:
                raise LifecycleTransitionError(
                    "Entry levels must be in descending order by level.",
                    reason_code="INVALID_ENTRY_LEVEL_ORDER",
                )

    @classmethod
    def _validate_suitability_for_activation(
        cls, strategy: models.EntryStrategy, trading_type: str, db: Session
    ) -> None:
        from core.services.trading_suitability_service import get_trading_suitability_service

        t = str(trading_type or "").strip().upper()
        if t not in {"SWING", "LONG", "DAY"}:
            raise LifecycleTransitionError(
                "Trading type must be SWING, LONG, or DAY.",
                reason_code="INVALID_TRADING_TYPE",
            )

        svc = get_trading_suitability_service()
        item = svc.get_suitability(strategy.symbol, t, exchange=strategy.exchange or "NSE")
        status = str(item.get("suitability_status") or "NOT_EVALUATED").upper()
        evaluated_at = item.get("evaluated_at")

        # If stale or missing, require reevaluation for SWING; LONG/DAY remain NOT_EVALUATED.
        if t == "SWING":
            stale = False
            if evaluated_at is None:
                stale = True
            else:
                try:
                    now = datetime.now(timezone.utc)
                    ts = evaluated_at
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    # Conservative freshness window: 7 days.
                    stale = (now - ts).days > 7
                except Exception:
                    stale = True
            if stale:
                raise LifecycleTransitionError(
                    "SWING suitability is stale or missing. Reevaluate before activation.",
                    reason_code="SUITABILITY_STALE",
                    details={"trading_type": t, "suitability_status": status},
                )

        if status != "SUITABLE":
            # NOT_EVALUATED must not be treated as SUITABLE.
            raise LifecycleTransitionError(
                f"Trading suitability for {t} is {status}. Activation requires SUITABLE.",
                reason_code="SUITABILITY_NOT_SUITABLE",
                details={
                    "trading_type": t,
                    "suitability_status": status,
                    "reasons": item.get("reasons") or [],
                },
            )

    # ------------------------------------------------------------------
    # Audit / staleness
    # ------------------------------------------------------------------

    @staticmethod
    def _audit_transition(
        *,
        action: str,
        user: Any,
        strategy: models.EntryStrategy,
        broker_connection_id: int | None,
        previous_state: str | None,
        new_state: str | None,
        reason: str | None,
        success: bool,
        reason_code: str | None = None,
    ) -> None:
        try:
            from core.audit import log_audit

            log_audit(
                action=action,
                user=user,
                resource_type="entry_strategy",
                resource_id=str(strategy.symbol),
                broker_connection_id=broker_connection_id,
                metadata={
                    "symbol": strategy.symbol,
                    "previous_state": previous_state,
                    "new_state": new_state,
                    "reason": reason,
                    "success": success,
                    "reason_code": reason_code,
                },
            )
        except Exception as e:
            logger.warning("Audit log failed for %s %s: %s", action, strategy.symbol, e)

    @classmethod
    def _invalidate_candidate_results(
        cls,
        db: Session,
        *,
        user_id: int,
        symbol: str,
        broker_connection_id: int | None,
    ) -> int:
        """Mark latest candidate-generation job results stale for affected user/symbol.

        We only mark candidate_generate jobs owned by the same user. If session
        broker connection can be resolved, only matching sessions are invalidated.
        """
        sym = cls.normalize_symbol(symbol)
        jobs = (
            db.query(models.Job)
            .filter(
                models.Job.user_id == user_id,
                models.Job.job_type == "candidate_generate",
                models.Job.status == JOB_STATUS_SUCCEEDED,
            )
            .order_by(models.Job.created_at.desc())
            .limit(100)
            .all()
        )
        invalidated = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        for job in jobs:
            try:
                result = json.loads(job.result_json) if job.result_json else None
            except Exception:
                result = None
            if not isinstance(result, dict):
                continue

            # Scope by broker connection when possible.
            if broker_connection_id is not None:
                # If we can't prove same connection, skip to avoid unrelated invalidation.
                # Candidate jobs do not currently persist connection id; session_id is per session.
                # We resolve session's connection via in-memory registry when available.
                ctx_conn = None
                try:
                    from api.dependencies import get_session_registry

                    reg = get_session_registry()
                    sess = reg.get_session(job.session_id)
                    ctx_conn = getattr(sess, "trading_broker_connection_id", None) if sess else None
                except Exception:
                    ctx_conn = None
                if ctx_conn is not None and ctx_conn != broker_connection_id:
                    continue

            staleness = result.get("staleness")
            if not isinstance(staleness, dict):
                staleness = {"invalidated_symbols": [], "updated_at": None}
            invalidated_symbols = {
                cls.normalize_symbol(s) for s in (staleness.get("invalidated_symbols") or [])
            }
            if sym in invalidated_symbols and result.get("stale") is True:
                continue

            # Mark stale only if symbol was present in candidates/skipped or as conservative fallback
            # for same-scope latest jobs.
            present = False
            for c in result.get("candidates") or []:
                if isinstance(c, dict) and cls.symbols_match(c.get("symbol"), sym):
                    present = True
                    break
            if not present:
                for s in result.get("skipped") or []:
                    if isinstance(s, dict) and cls.symbols_match(s.get("symbol"), sym):
                        present = True
                        break
            if not present:
                # Conservative: mark same-scope latest result stale; placement validation also rechecks.
                present = True

            if present:
                invalidated_symbols.add(sym)
                staleness["invalidated_symbols"] = sorted(invalidated_symbols)
                staleness["updated_at"] = now_iso
                staleness["reason"] = "LIFECYCLE_STATE_CHANGED"
                result["stale"] = True
                result["staleness"] = staleness
                job.result_json = json.dumps(result)
                db.add(job)
                invalidated += 1
        return invalidated

    @classmethod
    def _refresh_affected_session_caches(
        cls, *, user_id: int, broker_connection_id: int | None, symbol: str
    ) -> int:
        refreshed = 0
        try:
            from api.dependencies import get_session_registry

            registry = get_session_registry()
        except Exception:
            return 0

        try:
            records = list(getattr(registry, "_records", {}).values())
        except Exception:
            records = []

        for ctx in records:
            try:
                if getattr(ctx, "user_record_id", None) != user_id:
                    continue
                if broker_connection_id is not None and getattr(ctx, "trading_broker_connection_id", None) != broker_connection_id:
                    continue
                cache = getattr(ctx, "session_cache", None)
                if cache is None:
                    continue
                # Refresh entry levels so subsequent candidate generation uses current state.
                if hasattr(cache, "refresh_entry_levels"):
                    cache.refresh_entry_levels()
                    refreshed += 1
                else:
                    cache.entry_levels = []
                    refreshed += 1
            except Exception as e:
                logger.warning("Failed to refresh session cache for %s: %s", symbol, e)
        return refreshed

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------

    @classmethod
    def _resolve_guardrail_context(
        cls,
        *,
        user: Any,
        broker_connection_id: int | None,
        broker_name: str | None,
        broker_user_id: str | None,
        session_id: str | None = None,
    ) -> LifecycleGuardrailContext:
        session_cache = None
        resolved_session_id = session_id
        try:
            from api.dependencies import get_session_registry

            registry = get_session_registry()
        except Exception:
            registry = None

        if registry is not None:
            try:
                session = None
                if session_id:
                    session = registry.get_session(session_id)
                elif broker_connection_id is not None and getattr(user, "device_id", None):
                    session = registry.find_session_for_connection(
                        user.user_id, user.device_id, broker_connection_id
                    )
                if session is None:
                    session = registry.find_session_for_user(user.user_id, getattr(user, "device_id", None))
                if session is not None and broker_connection_id is not None:
                    if getattr(session, "trading_broker_connection_id", None) != broker_connection_id:
                        session = None
                if session is not None:
                    resolved_session_id = session.session_id
                    session_cache = session.session_cache
            except Exception as e:
                logger.warning("Failed to resolve session for lifecycle guardrails: %s", e)

        return LifecycleGuardrailContext(
            user_id=user.user_id,
            broker_connection_id=broker_connection_id,
            broker_name=broker_name,
            broker_user_id=broker_user_id,
            session_id=resolved_session_id,
            session_cache=session_cache,
            session_registry=registry,
        )

    @classmethod
    def _common_prechecks(
        cls, strategy: models.EntryStrategy, *, user: Any, broker: str | None, broker_user_id: str | None
    ) -> None:
        if not cls._strategy_belongs_to_scope(
            strategy, user_id=user.user_id, broker=broker, broker_user_id=broker_user_id
        ):
            raise LifecycleTransitionError(
                "Strategy not found for active broker scope.",
                reason_code="STRATEGY_NOT_FOUND",
            )

    @classmethod
    def _guardrails_for_bank_or_activate(
        cls,
        strategy: models.EntryStrategy,
        ctx: LifecycleGuardrailContext,
        *,
        check_suitability: bool,
        trading_type: str | None,
        approve_entry_levels: bool,
        db: Session,
    ) -> None:
        freshness_error = cls._validate_data_freshness(ctx)
        if freshness_error:
            raise LifecycleTransitionError(
                "Holdings/order data is unavailable or stale. Refresh and try again.",
                reason_code=freshness_error,
            )

        has_holding, holding_err = cls._has_current_holding(strategy, ctx)
        if holding_err:
            raise LifecycleTransitionError(
                "Unable to verify current holdings. Try again after refresh.",
                reason_code=holding_err,
            )
        if has_holding:
            raise LifecycleTransitionError(
                "Transition blocked because a current holding exists for this symbol.",
                reason_code="HOLDING_EXISTS",
            )

        active_gtts, gtt_err = cls._active_buy_gtts(strategy, ctx)
        if gtt_err:
            raise LifecycleTransitionError(
                "Unable to verify active BUY GTT orders. Try again after refresh.",
                reason_code=gtt_err,
            )
        if active_gtts:
            raise LifecycleTransitionError(
                "Transition blocked by active BUY GTT order(s).",
                reason_code="ACTIVE_BUY_GTT_EXISTS",
                details={"count": len(active_gtts)},
            )

        outstanding, out_err = cls._other_outstanding_buy_orders(strategy, ctx)
        if out_err:
            raise LifecycleTransitionError(
                "Unable to verify outstanding BUY orders. Try again after refresh.",
                reason_code=out_err,
            )
        if outstanding:
            raise LifecycleTransitionError(
                "Transition blocked by outstanding BUY order(s).",
                reason_code="OUTSTANDING_BUY_ORDER_EXISTS",
                details={"count": len(outstanding)},
            )

        unresolved, unresolved_err = cls._unresolved_placement_operations(strategy, ctx)
        if unresolved_err:
            raise LifecycleTransitionError(
                "Unable to verify order placement state. Try again after refresh.",
                reason_code=unresolved_err,
            )
        if unresolved:
            raise LifecycleTransitionError(
                "Transition blocked by unresolved order-placement operation(s).",
                reason_code="UNRESOLVED_PLACEMENT_EXISTS",
                details={"count": len(unresolved)},
            )

        if check_suitability:
            if not approve_entry_levels:
                raise LifecycleTransitionError(
                    "Entry levels must be explicitly approved before activation.",
                    reason_code="ENTRY_LEVEL_APPROVAL_REQUIRED",
                )
            if strategy.allocated is None or float(strategy.allocated) <= 0:
                raise LifecycleTransitionError(
                    "Allocation must be greater than 0 before activation.",
                    reason_code="INVALID_ALLOCATION",
                )
            cls._ensure_entry_levels_valid(strategy, db)
            cls._validate_suitability_for_activation(strategy, trading_type or "", db)

    @classmethod
    def move_to_bank(
        cls,
        db: Session,
        *,
        user: Any,
        symbol: str,
        reason: str | None,
        broker: str | None,
        broker_user_id: str | None,
        broker_connection_id: int | None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        strategy = cls.get_strategy_for_scope(
            db, user_id=user.user_id, symbol=symbol, broker=broker, broker_user_id=broker_user_id
        )
        if not strategy:
            raise LifecycleTransitionError("Strategy not found.", reason_code="STRATEGY_NOT_FOUND")
        cls._common_prechecks(strategy, user=user, broker=broker, broker_user_id=broker_user_id)

        prev = cls.get_state(strategy)
        if prev != OpportunityState.ACTIVE.value:
            raise LifecycleTransitionError(
                "Only ACTIVE strategies can be moved to bank.",
                reason_code="INVALID_STATE_TRANSITION",
                details={"current_state": prev},
            )

        ctx = cls._resolve_guardrail_context(
            user=user,
            broker_connection_id=broker_connection_id,
            broker_name=broker,
            broker_user_id=broker_user_id,
            session_id=session_id,
        )
        cls._guardrails_for_bank_or_activate(
            strategy, ctx, check_suitability=False, trading_type=None, approve_entry_levels=False, db=db
        )

        now = datetime.now(timezone.utc)
        strategy.opportunity_state = OpportunityState.BANKED.value
        strategy.banked_at = now
        strategy.state_changed_at = now
        strategy.state_reason = (reason or "").strip() or "Moved to bank by user"
        cls._invalidate_candidate_results(
            db, user_id=user.user_id, symbol=strategy.symbol, broker_connection_id=broker_connection_id
        )
        db.commit()
        db.refresh(strategy)

        cls._refresh_affected_session_caches(
            user_id=user.user_id, broker_connection_id=broker_connection_id, symbol=strategy.symbol
        )
        cls._audit_transition(
            action="entry_strategy.bank",
            user=user,
            strategy=strategy,
            broker_connection_id=broker_connection_id,
            previous_state=prev,
            new_state=strategy.opportunity_state,
            reason=strategy.state_reason,
            success=True,
        )
        return {
            "symbol": strategy.symbol,
            "success": True,
            "previous_state": prev,
            "new_state": strategy.opportunity_state,
            "message": "Strategy moved to bank.",
        }

    @classmethod
    def activate(
        cls,
        db: Session,
        *,
        user: Any,
        symbol: str,
        trading_type: str,
        approve_entry_levels: bool,
        reason: str | None,
        review_notes: str | None,
        broker: str | None,
        broker_user_id: str | None,
        broker_connection_id: int | None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        strategy = cls.get_strategy_for_scope(
            db, user_id=user.user_id, symbol=symbol, broker=broker, broker_user_id=broker_user_id
        )
        if not strategy:
            raise LifecycleTransitionError("Strategy not found.", reason_code="STRATEGY_NOT_FOUND")
        cls._common_prechecks(strategy, user=user, broker=broker, broker_user_id=broker_user_id)

        prev = cls.get_state(strategy)
        if prev != OpportunityState.BANKED.value:
            raise LifecycleTransitionError(
                "Only BANKED strategies can be activated.",
                reason_code="INVALID_STATE_TRANSITION",
                details={"current_state": prev},
            )

        ctx = cls._resolve_guardrail_context(
            user=user,
            broker_connection_id=broker_connection_id,
            broker_name=broker,
            broker_user_id=broker_user_id,
            session_id=session_id,
        )
        cls._guardrails_for_bank_or_activate(
            strategy,
            ctx,
            check_suitability=True,
            trading_type=trading_type,
            approve_entry_levels=approve_entry_levels,
            db=db,
        )

        now = datetime.now(timezone.utc)
        strategy.opportunity_state = OpportunityState.ACTIVE.value
        strategy.activated_at = now
        strategy.last_reviewed_at = now
        strategy.state_changed_at = now
        reason_text = (reason or "").strip() or "Activated by user"
        if review_notes:
            reason_text = f"{reason_text} | Notes: {str(review_notes).strip()}"
        strategy.state_reason = reason_text[:255]
        cls._invalidate_candidate_results(
            db, user_id=user.user_id, symbol=strategy.symbol, broker_connection_id=broker_connection_id
        )
        db.commit()
        db.refresh(strategy)

        cls._refresh_affected_session_caches(
            user_id=user.user_id, broker_connection_id=broker_connection_id, symbol=strategy.symbol
        )
        cls._audit_transition(
            action="entry_strategy.activate",
            user=user,
            strategy=strategy,
            broker_connection_id=broker_connection_id,
            previous_state=prev,
            new_state=strategy.opportunity_state,
            reason=strategy.state_reason,
            success=True,
        )
        return {
            "symbol": strategy.symbol,
            "success": True,
            "previous_state": prev,
            "new_state": strategy.opportunity_state,
            "message": "Strategy activated.",
        }

    @classmethod
    def review_opportunity(
        cls,
        db: Session,
        *,
        user: Any,
        symbol: str,
        reason: str | None,
        broker: str | None,
        broker_user_id: str | None,
        broker_connection_id: int | None,
    ) -> dict[str, Any]:
        strategy = cls.get_strategy_for_scope(
            db, user_id=user.user_id, symbol=symbol, broker=broker, broker_user_id=broker_user_id
        )
        if not strategy:
            raise LifecycleTransitionError("Strategy not found.", reason_code="STRATEGY_NOT_FOUND")
        cls._common_prechecks(strategy, user=user, broker=broker, broker_user_id=broker_user_id)

        prev = cls.get_state(strategy)
        if prev != OpportunityState.ACTIVE.value:
            raise LifecycleTransitionError(
                "Only ACTIVE strategies can be reviewed for keeping active.",
                reason_code="INVALID_STATE_TRANSITION",
                details={"current_state": prev},
            )

        now = datetime.now(timezone.utc)
        strategy.last_reviewed_at = now
        strategy.state_changed_at = now
        strategy.state_reason = (reason or "").strip() or "Reviewed and kept active"
        db.commit()
        db.refresh(strategy)

        cls._audit_transition(
            action="entry_strategy.review",
            user=user,
            strategy=strategy,
            broker_connection_id=broker_connection_id,
            previous_state=prev,
            new_state=prev,
            reason=strategy.state_reason,
            success=True,
        )
        return {
            "symbol": strategy.symbol,
            "success": True,
            "previous_state": prev,
            "new_state": prev,
            "message": "Strategy review recorded.",
        }

    @classmethod
    def _run_bulk(
        cls,
        symbols: list[str],
        fn,
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for sym in symbols:
            try:
                results.append(fn(sym))
            except LifecycleTransitionError as e:
                results.append(
                    {
                        "symbol": cls.normalize_symbol(sym),
                        "success": False,
                        "reason_code": e.reason_code,
                        "message": str(e),
                        "details": e.details,
                    }
                )
            except Exception as e:
                logger.exception("Bulk lifecycle transition failed for %s", sym)
                results.append(
                    {
                        "symbol": cls.normalize_symbol(sym),
                        "success": False,
                        "reason_code": "SYSTEM_ERROR",
                        "message": str(e),
                    }
                )
        return {
            "results": results,
            "total_success": sum(1 for r in results if r.get("success")),
            "total_failed": sum(1 for r in results if not r.get("success")),
        }

    @classmethod
    def bulk_move_to_bank(
        cls,
        db: Session,
        *,
        user: Any,
        symbols: list[str],
        reason: str | None,
        broker: str | None,
        broker_user_id: str | None,
        broker_connection_id: int | None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        def _one(sym: str):
            # Each symbol uses its own transaction boundary via savepoint-like behavior:
            # we commit on success; on error we rollback current transaction state.
            try:
                res = cls.move_to_bank(
                    db,
                    user=user,
                    symbol=sym,
                    reason=reason,
                    broker=broker,
                    broker_user_id=broker_user_id,
                    broker_connection_id=broker_connection_id,
                    session_id=session_id,
                )
                return res
            except Exception:
                db.rollback()
                raise

        out = cls._run_bulk(symbols, _one)
        cls._audit_transition_bulk(user=user, action="entry_strategy.bulk_bank", broker_connection_id=broker_connection_id, out=out)
        return out

    @classmethod
    def bulk_activate(
        cls,
        db: Session,
        *,
        user: Any,
        items: list[dict[str, Any]],
        broker: str | None,
        broker_user_id: str | None,
        broker_connection_id: int | None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        def _one(item: dict[str, Any]):
            try:
                res = cls.activate(
                    db,
                    user=user,
                    symbol=str(item.get("symbol") or ""),
                    trading_type=str(item.get("trading_type") or ""),
                    approve_entry_levels=bool(item.get("approve_entry_levels")),
                    reason=item.get("reason"),
                    review_notes=item.get("review_notes"),
                    broker=broker,
                    broker_user_id=broker_user_id,
                    broker_connection_id=broker_connection_id,
                    session_id=session_id,
                )
                return res
            except Exception:
                db.rollback()
                raise

        results: list[dict[str, Any]] = []
        for item in items:
            sym = str(item.get("symbol") or "")
            try:
                results.append(_one(item))
            except LifecycleTransitionError as e:
                results.append(
                    {
                        "symbol": cls.normalize_symbol(sym),
                        "success": False,
                        "reason_code": e.reason_code,
                        "message": str(e),
                        "details": e.details,
                    }
                )
            except Exception as e:
                logger.exception("Bulk activate failed for %s", sym)
                results.append(
                    {
                        "symbol": cls.normalize_symbol(sym),
                        "success": False,
                        "reason_code": "SYSTEM_ERROR",
                        "message": str(e),
                    }
                )
        out = {
            "results": results,
            "total_success": sum(1 for r in results if r.get("success")),
            "total_failed": sum(1 for r in results if not r.get("success")),
        }
        cls._audit_transition_bulk(
            user=user, action="entry_strategy.bulk_activate", broker_connection_id=broker_connection_id, out=out
        )
        return out

    @staticmethod
    def _audit_transition_bulk(*, user: Any, action: str, broker_connection_id: int | None, out: dict[str, Any]) -> None:
        try:
            from core.audit import log_audit

            log_audit(
                action=action,
                user=user,
                resource_type="entry_strategy",
                resource_id="bulk",
                broker_connection_id=broker_connection_id,
                metadata={
                    "total_success": out.get("total_success"),
                    "total_failed": out.get("total_failed"),
                    "symbols": [r.get("symbol") for r in out.get("results", [])],
                },
            )
        except Exception as e:
            logger.warning("Bulk audit log failed: %s", e)
