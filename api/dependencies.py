"""Shared FastAPI dependencies."""

from __future__ import annotations

from fastapi import Depends, Request

from api import config
from api.errors import ServiceError
from core.auth.context import UserContext
from core.cmp import CMPManager
from core.runtime.job_runner import JobRunner
from core.runtime.session_registry import SessionRegistry
from core.security.confirm_token_store import ConfirmTokenStore, get_confirm_store
from core.security.jwt import TokenError
from core.services.auth_service import AuthService
from core.services.broker_auth_service import BrokerAuthStateService
from core.services.broker_connection_service import BrokerConnectionService
from core.services.broker_session_orchestrator import BrokerSessionOrchestrator
from core.services.entry_plan_service import EntryPlanService
from core.services.exit_candidate_service import (
    ExitCandidateService,
    InvalidTradingTypeError,
)
from core.services.gtt_service import GTTService
from core.services.holdings_service import HoldingsService
from core.services.ohlcv_refresh_service import OhlcvRefreshService
from core.services.placement_guard import PlacementGuardService
from core.services.risk_service import RiskService
from core.services.session_service import SessionService
from core.services.symbol_catalog_service import SymbolCatalogService
from core.services.trades_service import TradesService, get_trades_service
from core.services.trading_capital_service import TradingCapitalService
from core.services.ui_configuration_service import UiConfigurationService
from core.session_manager import SessionManager
from db.database import SessionLocal, get_db

JOB_HOLDINGS_ANALYZE = "holdings_analyze"
JOB_PLAN_GENERATE = "plan_generate"
JOB_DYNAMIC_AVG_GENERATE = "dynamic_avg_generate"
JOB_RISK_APPLY = "risk_apply"
JOB_GTT_PREVIEW = "gtt_preview"
JOB_GTT_APPLY = "gtt_apply"
JOB_TRADES_SYNC = "trades_sync"
JOB_SYMBOL_CATALOG_IMPORT = "symbol_catalog_import"
JOB_OHLCV_REFRESH = "ohlcv_refresh"
JOB_OHLCV_REFRESH_SYMBOLS = "ohlcv_refresh_symbols"
JOB_CANDIDATE_GENERATE = "candidate_generate"
JOB_EXIT_CANDIDATE_GENERATE = "exit_candidate_generate"


_session_manager = SessionManager()
_session_registry = SessionRegistry(session_manager=_session_manager)
_session_service = SessionService(registry=_session_registry)
_holdings_service = HoldingsService(_session_registry)
_entry_plan_service = EntryPlanService(_session_registry)
_risk_service = RiskService(_session_registry)
_gtt_service = GTTService(_session_registry)
_broker_connection_service = BrokerConnectionService()
_broker_auth_state_service = BrokerAuthStateService()
_broker_session_orchestrator = BrokerSessionOrchestrator(
    connection_service=_broker_connection_service,
    session_service=_session_service,
    session_registry=_session_registry,
    session_manager=_session_manager,
)
_auth_service = AuthService()
_confirm_store = get_confirm_store()
_placement_guard = PlacementGuardService(SessionLocal)
_job_runner = JobRunner(SessionLocal, session_registry=_session_registry)
_trades_service = get_trades_service()
_symbol_catalog_service = SymbolCatalogService()
_ui_configuration_service = UiConfigurationService(db_session_factory=SessionLocal)
_trading_capital_service = TradingCapitalService()
_exit_candidate_service = ExitCandidateService()
_global_cmp_manager = CMPManager(
    broker=None,
    session_manager=None,
    market_data_connection_id=None,
    ttl=CMPManager.DEFAULT_TTL,
)


def _sync_upstox_trades_job(payload: dict) -> dict:
    user_id = payload.get("user_id")
    connection_id = payload.get("connection_id")
    days = payload.get("days", 400)

    if not user_id or not connection_id:
        return {"error": "Missing user_id or connection_id"}

    broker_service = _broker_connection_service
    connection = broker_service.get_connection(connection_id)
    if not connection:
        return {"error": "Connection not found"}

    token_bundle = _session_manager.get_token_bundle("upstox", connection_id=connection_id)
    if not token_bundle:
        return {"error": "Upstox not connected"}

    from brokers.upstox_broker import UpstoxBroker

    broker = UpstoxBroker(
        broker_user_id=connection.broker_user_id or "",
        api_key="",
        api_secret="",
        redirect_uri="",
    )
    broker.set_session_context(session_manager=_session_manager, connection_id=connection_id)

    try:
        result = _trades_service.sync_upstox_trades(
            user_id,
            broker,
            days,
            broker_account_id=connection.broker_user_id,
        )
        return result
    except Exception as e:
        return {"error": str(e)}


def _gtt_apply_job(payload: dict) -> dict:
    """Apply GTT orders and persist the final per-order placement outcome."""
    key = payload.get("idempotency_key")
    user_id = payload.get("user_id")
    try:
        result = _gtt_service.place_orders(
            payload["session_id"],
            payload.get("plan", []),
            dry_run=False,
        )
        if key and user_id:
            statuses = [
                str(item.get("status", "")).lower()
                for item in result.get("results", [])
            ]
            if "uncertain" in statuses:
                status = "uncertain"
            elif any(s in {"fail", "failed"} for s in statuses):
                status = "failed"
            else:
                status = "completed"
            _placement_guard.complete(
                user_id=int(user_id),
                idempotency_key=key,
                status=status,
                result=result,
            )
        return result
    except Exception as exc:
        if key and user_id:
            _placement_guard.complete(
                user_id=int(user_id),
                idempotency_key=key,
                status="failed",
                error=str(exc),
            )
        raise


def _register_jobs() -> None:
    _job_runner.register_handler(
        JOB_HOLDINGS_ANALYZE,
        lambda payload: _holdings_service.analyze_holdings(
            payload["session_id"],
            filters=payload.get("filters"),
            sort_by=payload.get("sort_by", "ROI/Day"),
        ),
    )
    _job_runner.register_handler(
        JOB_PLAN_GENERATE,
        lambda payload: _entry_plan_service.generate_plan(
            payload["session_id"],
            "multi_level",
            apply_risk=payload.get("apply_risk", False),
        ),
    )
    _job_runner.register_handler(
        JOB_DYNAMIC_AVG_GENERATE,
        lambda payload: _entry_plan_service.generate_plan(
            payload["session_id"],
            "dynamic_averaging",
            apply_risk=False,
        ),
    )
    _job_runner.register_handler(
        JOB_RISK_APPLY,
        lambda payload: _risk_service.apply_risk(
            payload["session_id"],
            payload.get("plan", []),
        ),
    )
    _job_runner.register_handler(
        JOB_GTT_PREVIEW,
        lambda payload: _gtt_service.place_orders(
            payload["session_id"],
            payload.get("plan", []),
            dry_run=True,
        ),
    )
    _job_runner.register_handler(JOB_GTT_APPLY, _gtt_apply_job)
    _job_runner.register_handler(
        JOB_TRADES_SYNC,
        lambda payload: _sync_upstox_trades_job(payload),
    )
    _job_runner.register_handler(
        JOB_SYMBOL_CATALOG_IMPORT,
        lambda payload: _symbol_catalog_service.import_csv(
            csv_content=payload["csv_content"],
            replace=payload.get("replace", True),
        ),
    )
    _job_runner.register_handler(
        JOB_OHLCV_REFRESH,
        lambda payload: OhlcvRefreshService().refresh_for_symbols(
            symbols=payload.get("symbols", []),
            days=payload.get("days"),
            force_refresh=payload.get("force_refresh", False),
        ),
    )
    _job_runner.register_handler(
        JOB_OHLCV_REFRESH_SYMBOLS,
        lambda payload: OhlcvRefreshService().refresh_for_symbols(
            symbols=payload.get("symbols", []),
            days=payload.get("days"),
            force_refresh=payload.get("force_refresh", False),
        ),
    )
    _job_runner.register_handler(
        JOB_CANDIDATE_GENERATE,
        lambda payload: _generate_candidate_job(payload),
    )
    _job_runner.register_handler(
        JOB_EXIT_CANDIDATE_GENERATE,
        lambda payload: _generate_exit_candidate_job(payload),
    )


def _generate_exit_candidate_job(payload: dict) -> dict:
    from core.exit_candidates import result_to_dict
    from core.runtime.job_runner import JobExecutionError

    session_id = payload["session_id"]
    context = _session_registry.get_session(session_id)
    if context is None:
        raise JobExecutionError(
            "Session not found or expired", error_code="session_not_found"
        )

    try:
        result = _exit_candidate_service.generate(
            context=context,
            trading_type=payload.get("trading_type", "SWING"),
            broker_connection_id=payload.get("broker_connection_id"),
        )
    except InvalidTradingTypeError as exc:
        raise JobExecutionError(str(exc), error_code="invalid_exit_request") from exc
    except ValueError as exc:
        raise JobExecutionError(str(exc), error_code="invalid_exit_request") from exc

    return result_to_dict(result)


def _generate_candidate_job(payload: dict) -> dict:
    session_id = payload["session_id"]

    context = _session_registry.get_session(session_id)
    if context is None:
        return {"error": "Session not found"}

    session_cache = context.session_cache
    session_cache.refresh_entry_levels()

    from core.candidate_service import EntryCandidateService
    from db.database import SessionLocal
    from db.models import EntryStrategy

    cmp_manager = session_cache.get_cmp_manager()
    holdings = session_cache.get_holdings()
    entry_levels = session_cache.get_entry_levels()
    gtt_cache = session_cache.get_gtt_cache()

    # Phase 2: candidate generation is ACTIVE-only. Filter inputs before evaluation.
    active_symbols: set[str] = set()
    watermark: dict[str, dict] = {}
    db = SessionLocal()
    try:
        user_id = getattr(context, "user_record_id", None)
        broker_name = getattr(context, "broker_name", None)
        broker_user_id = getattr(context, "broker_user_id", None)
        if user_id is not None:
            q = db.query(EntryStrategy).filter(EntryStrategy.user_id == user_id)
            if broker_name:
                q = q.filter(EntryStrategy.broker == broker_name)
            if broker_user_id:
                from sqlalchemy import or_

                q = q.filter(
                    or_(
                        EntryStrategy.broker_user_id == broker_user_id,
                        EntryStrategy.broker_user_id.is_(None),
                    )
                )
            for s in q.all():
                sym = str(s.symbol or "").strip().upper()
                state = str(getattr(s, "opportunity_state", "ACTIVE") or "ACTIVE").upper()
                watermark[sym] = {
                    "opportunity_state": state,
                    "state_changed_at": s.state_changed_at.isoformat() if s.state_changed_at else None,
                    "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                    "version": int(getattr(s, "id", 0) or 0),
                }
                if state == "ACTIVE":
                    active_symbols.add(sym)
    finally:
        db.close()

    filtered_entry_levels = [
        e for e in (entry_levels or [])
        if str(e.get("symbol") or "").strip().upper() in active_symbols
    ]

    service = EntryCandidateService(
        broker=context.broker,
        cmp_manager=cmp_manager,
        holdings=holdings,
        entry_levels=filtered_entry_levels,
        gtt_cache=gtt_cache,
    )

    result = service.generate()
    out = EntryCandidateService.result_to_dict(result)
    out["stale"] = False
    out["staleness"] = {"invalidated_symbols": [], "updated_at": None, "reason": None}
    out["strategy_watermark"] = watermark
    out["generated_for_broker_connection_id"] = getattr(context, "trading_broker_connection_id", None)
    return out


_register_jobs()


def get_session_registry() -> SessionRegistry:
    return _session_registry


def get_session_service() -> SessionService:
    return _session_service


def get_broker_session_orchestrator() -> BrokerSessionOrchestrator:
    return _broker_session_orchestrator


def get_session_manager() -> SessionManager:
    return _session_manager


def get_holdings_service() -> HoldingsService:
    return _holdings_service


def get_entry_plan_service() -> EntryPlanService:
    return _entry_plan_service


def get_risk_service() -> RiskService:
    return _risk_service


def get_gtt_service() -> GTTService:
    return _gtt_service


def get_placement_guard() -> PlacementGuardService:
    return _placement_guard


def get_job_runner() -> JobRunner:
    return _job_runner


def get_broker_connection_service() -> BrokerConnectionService:
    return _broker_connection_service


def get_broker_auth_state_service() -> BrokerAuthStateService:
    return _broker_auth_state_service


def get_auth_service() -> AuthService:
    return _auth_service


def get_confirm_token_service() -> ConfirmTokenStore:
    return _confirm_store


def get_trades_service() -> TradesService:
    return _trades_service


def get_symbol_catalog_service() -> SymbolCatalogService:
    return _symbol_catalog_service


def get_ui_configuration_service() -> UiConfigurationService:
    return _ui_configuration_service


def get_trading_capital_service() -> TradingCapitalService:
    return _trading_capital_service


def get_exit_candidate_service() -> ExitCandidateService:
    return _exit_candidate_service


def get_global_cmp_manager() -> CMPManager:
    return _global_cmp_manager


def get_db_session():
    yield from get_db()


def get_current_user(
    request: Request,
    auth_service: AuthService = Depends(get_auth_service),
) -> UserContext:
    from core.auth.active_connection_store import (
        DEFAULT_DEVICE_ID,
        get_active_connection_store,
    )

    device_id = request.headers.get("X-Device-Id") or DEFAULT_DEVICE_ID

    auth_header = request.headers.get("Authorization")
    if not auth_header:
        if config.IS_DEV:
            dev_user = auth_service.ensure_dev_user()
            dev_user.device_id = device_id
            return dev_user
        raise ServiceError(
            "Missing Authorization header", error_code="unauthorized", http_status=401
        )

    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ServiceError(
            "Invalid authorization header", error_code="unauthorized", http_status=401
        )
    try:
        user_context = auth_service.decode_token(token)
        user_context.device_id = device_id
        active_store = get_active_connection_store()
        active_connection_id = active_store.get_active_connection(
            user_context.user_id, device_id
        )
        user_context.active_broker_connection_id = active_connection_id
        return user_context
    except TokenError as exc:
        raise ServiceError(
            "Invalid access token", error_code="unauthorized", http_status=401
        ) from exc


def require_admin(user: UserContext = Depends(get_current_user)) -> UserContext:
    if not user.is_admin():
        raise ServiceError("Admin privileges required", error_code="forbidden", http_status=403)
    return user


def require_trading_enabled(user: UserContext) -> None:
    """Require that trading is enabled for the user."""
    if not user.trading_enabled:
        raise ServiceError(
            "Read-only mode. Trading is disabled. Contact admin to enable trading.",
            error_code="trading_disabled",
            http_status=403,
        )


def require_premium(user: UserContext) -> None:
    """Require that the user is premium."""
    if not user.is_premium:
        raise ServiceError(
            "Premium feature. Upgrade to premium to place orders.",
            error_code="premium_required",
            http_status=403,
        )
