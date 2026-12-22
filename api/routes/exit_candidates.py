"""Authenticated API routes for Swing Exit Candidates (Phase 1/3/4).

Phase 1 endpoints generate one explainable recommendation per SWING holding and
never place a SELL order. Phase 3 adds explicit, server-validated SELL GTT
placement for selected executable candidates. Phase 4 adds protection
reconciliation and explicit upward-only trigger revisions.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session

from api.dependencies import (
    JOB_EXIT_CANDIDATE_GENERATE,
    get_current_user,
    get_db_session,
    get_job_runner,
    get_placement_guard,
    get_session_registry,
    require_trading_enabled,
)
from api.errors import ServiceError
from api.schemas.exit_candidates import (
    ExitCandidateGenerateRequest,
    ExitCandidateGenerateResponse,
    ExitCandidateResultSchema,
    ExitRevisionConfirmRequest,
    ExitRevisionConfirmResponse,
    ExitRevisionReviewRequest,
    ExitRevisionReviewResponse,
    ExitSellPlaceRequest,
    ExitSellPlaceResponse,
    ExitSellProtectionResponse,
    TradingType,
)
from core.audit import log_audit
from core.auth.context import UserContext
from core.runtime.job_runner import JobRunner
from core.runtime.session_registry import SessionRegistry
from core.services.exit_revision_service import (
    ExitRevisionError,
    ExitRevisionService,
    RevisionRequest,
)
from core.services.exit_sell_placement_service import (
    ExitSellPlacementError,
    ExitSellPlacementService,
    SellOrderRequest,
)
from core.services.placement_guard import (
    PlacementConflictError,
    PlacementContextError,
    PlacementGuardService,
    placement_error_code,
    resolve_idempotency_key,
    validate_placement_context,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/exit-candidates", tags=["exit-candidates"])
_sell_placement_service = ExitSellPlacementService()
_revision_service = ExitRevisionService()


def _require_session(registry: SessionRegistry, session_id: str, user: UserContext) -> Any:
    try:
        context = registry.require_access(session_id, user)
    except ValueError as exc:
        raise ServiceError(str(exc), error_code="session_not_found", http_status=404) from exc
    if context is None:
        raise ServiceError(
            "Session not found or expired",
            error_code="session_not_found",
            http_status=404,
        )
    return context


def _validate_broker_scope(context: Any, requested_connection_id: int | None) -> None:
    context_connection_id = getattr(context, "trading_broker_connection_id", None)
    if (
        requested_connection_id is not None
        and context_connection_id is not None
        and int(requested_connection_id) != int(context_connection_id)
    ):
        raise ServiceError(
            "Exit evaluation request targets a different broker connection "
            "than the authenticated session.",
            error_code="BROKER_SCOPE_MISMATCH",
            http_status=403,
            context={
                "requested_broker_connection_id": requested_connection_id,
                "session_broker_connection_id": context_connection_id,
            },
        )


def _placement_context(
    registry: SessionRegistry,
    session_id: str,
    user: UserContext,
    expected_connection_id: int | None = None,
):
    try:
        return validate_placement_context(
            registry=registry,
            session_id=session_id,
            user=user,
            expected_connection_id=expected_connection_id,
        )
    except PlacementContextError as exc:
        raise ServiceError(
            str(exc),
            error_code=placement_error_code(exc),
            http_status=exc.http_status,
            context={"reason": exc.reason},
        ) from exc


@router.post("/generate", response_model=ExitCandidateGenerateResponse)
def generate_exit_candidates(
    payload: ExitCandidateGenerateRequest,
    registry: SessionRegistry = Depends(get_session_registry),
    job_runner: JobRunner = Depends(get_job_runner),
    current_user: UserContext = Depends(get_current_user),
) -> ExitCandidateGenerateResponse:
    """Queue explicit exit evaluation for one session and trading type.

    LONG and DAY are queued as well; their handler returns an explicit
    ``NOT_EVALUATED`` result with no placeholder candidates.
    """
    context = _require_session(registry, payload.session_id, current_user)
    _validate_broker_scope(context, payload.broker_connection_id)

    job_id = job_runner.start_job(
        session_id=payload.session_id,
        job_type=JOB_EXIT_CANDIDATE_GENERATE,
        payload={
            "session_id": payload.session_id,
            "trading_type": payload.trading_type,
            "broker_connection_id": payload.broker_connection_id,
        },
    )
    return ExitCandidateGenerateResponse(
        job_id=job_id,
        session_id=payload.session_id,
        trading_type=payload.trading_type,
    )


@router.get("/{session_id}/latest", response_model=ExitCandidateResultSchema)
def latest_exit_candidates(
    session_id: str,
    trading_type: TradingType = Query(
        ..., description="Explicit trading type used when generating the result"
    ),
    registry: SessionRegistry = Depends(get_session_registry),
    job_runner: JobRunner = Depends(get_job_runner),
    current_user: UserContext = Depends(get_current_user),
) -> ExitCandidateResultSchema:
    """Return the latest exit result for this session and trading type."""
    _require_session(registry, session_id, current_user)

    latest = job_runner.get_latest_result(
        session_id=session_id,
        job_type=JOB_EXIT_CANDIDATE_GENERATE,
    )
    if not latest:
        raise ServiceError(
            "No exit candidates available. Run Generate Exit Candidates first.",
            error_code="no_results",
            http_status=404,
        )
    if str(latest.get("trading_type") or "").upper() != trading_type:
        raise ServiceError(
            f"No exit results available for trading type {trading_type}. "
            "Run Generate Exit Candidates for this trading type first.",
            error_code="no_results",
            http_status=404,
            context={"requested_trading_type": trading_type},
        )
    return ExitCandidateResultSchema(**latest)


@router.post("/place", response_model=ExitSellPlaceResponse)
def place_exit_sell_gtts(
    payload: ExitSellPlaceRequest,
    registry: SessionRegistry = Depends(get_session_registry),
    job_runner: JobRunner = Depends(get_job_runner),
    placement_guard: PlacementGuardService = Depends(get_placement_guard),
    current_user: UserContext = Depends(get_current_user),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db_session),
) -> ExitSellPlaceResponse:
    """Place reviewed SELL GTT orders for selected executable exit candidates.

    This endpoint is explicit and server-validated. It never places orders during
    candidate generation and never retries uncertain broker responses.
    """
    require_trading_enabled(current_user)
    if not current_user.user_id:
        raise ServiceError("User context missing", error_code="unauthorized", http_status=401)
    if payload.trading_type != "SWING":
        raise ServiceError(
            "Only SWING exit candidates can be placed in Phase 3.",
            error_code="unsupported_trading_type",
            http_status=409,
        )

    context = _require_session(registry, payload.session_id, current_user)
    _validate_broker_scope(context, payload.broker_connection_id)
    guard_context = _placement_context(
        registry,
        payload.session_id,
        current_user,
        expected_connection_id=payload.broker_connection_id,
    )

    latest = job_runner.get_latest_result(
        session_id=payload.session_id,
        job_type=JOB_EXIT_CANDIDATE_GENERATE,
    )
    if not latest:
        raise ServiceError(
            "No exit candidates available. Run Generate Exit Candidates first.",
            error_code="no_results",
            http_status=404,
        )
    if str(latest.get("trading_type") or "").upper() != payload.trading_type:
        raise ServiceError(
            f"No exit results available for trading type {payload.trading_type}. "
            "Run Generate Exit Candidates for this trading type first.",
            error_code="no_results",
            http_status=404,
        )

    explicit_key = payload.idempotency_key or idempotency_header
    idempotency_key, fingerprint = resolve_idempotency_key(
        user_id=current_user.user_id,
        session_id=payload.session_id,
        device_id=current_user.device_id,
        payload={
            "scope": "exit_sell_gtt_place",
            "trading_type": payload.trading_type,
            "evaluated_at": payload.evaluated_at,
            "broker_connection_id": guard_context.get("broker_connection_id"),
            "orders": [
                {
                    "candidate_id": o.candidate_id,
                    "quantity": o.quantity,
                    "trigger_price": o.trigger_price,
                    "limit_price": o.limit_price,
                }
                for o in payload.orders
            ],
        },
        explicit_key=explicit_key,
    )

    log_audit(
        action="exit_sell_gtt_place",
        user=current_user,
        resource_type="exit_candidate",
        resource_id=payload.session_id,
        broker_connection_id=guard_context.get("broker_connection_id"),
        metadata={
            "trading_type": payload.trading_type,
            "evaluated_at": payload.evaluated_at,
            "idempotency_key": idempotency_key,
            "orders": [
                {
                    "candidate_id": o.candidate_id,
                    "quantity": o.quantity,
                    "trigger_price": o.trigger_price,
                    "limit_price": o.limit_price,
                }
                for o in payload.orders
            ],
        },
    )

    try:
        response = _sell_placement_service.place_sell_gtt_orders(
            context=context,
            latest_result=latest,
            orders=[
                SellOrderRequest(
                    candidate_id=o.candidate_id,
                    quantity=o.quantity,
                    trigger_price=o.trigger_price,
                    limit_price=o.limit_price,
                )
                for o in payload.orders
            ],
            evaluated_at=payload.evaluated_at,
            placement_guard=placement_guard,
            user_id=current_user.user_id,
            idempotency_key=idempotency_key,
            request_hash_value=fingerprint,
            guard_context=guard_context,
        )
    except PlacementConflictError as exc:
        raise ServiceError(
            str(exc), error_code="duplicate_placement", http_status=exc.http_status
        ) from exc
    except ExitSellPlacementError as exc:
        raise ServiceError(
            str(exc), error_code=exc.error_code, http_status=exc.http_status
        ) from exc

    # Best-effort post-placement cache refresh for the active session.
    try:
        cache = getattr(context, "session_cache", None)
        if cache is not None and hasattr(cache, "refresh_gtt_cache"):
            cache.refresh_gtt_cache()
    except Exception:
        logger.debug("Post-placement GTT cache refresh failed for session %s", payload.session_id)

    return ExitSellPlaceResponse(
        session_id=payload.session_id,
        trading_type=payload.trading_type,
        evaluated_at=str(response.get("evaluated_at") or payload.evaluated_at),
        results=response.get("results", []),
        replayed=bool(response.get("replayed", False)),
        placement_status=response.get("placement_status"),
    )


def _raise_revision_error(exc: ExitRevisionError) -> None:
    raise ServiceError(
        str(exc),
        error_code=exc.error_code,
        http_status=exc.http_status,
        context={"review": exc.review} if exc.review else None,
    ) from exc


@router.get("/sell-protection", response_model=ExitSellProtectionResponse)
def sell_protection(
    session_id: str = Query(..., description="Active trading session id"),
    broker_connection_id: int | None = Query(
        default=None, description="Broker connection scope; must match session"
    ),
    registry: SessionRegistry = Depends(get_session_registry),
    current_user: UserContext = Depends(get_current_user),
) -> ExitSellProtectionResponse:
    """Reconcile protective SELL GTTs from the current broker state.

    This read-only endpoint reports protected/unprotected quantities and an
    upward-only trigger suggestion.  It never writes to the broker.  Trading
    permission is required only for the review/confirm endpoints.
    """
    context = _require_session(registry, session_id, current_user)
    _validate_broker_scope(context, broker_connection_id)
    return ExitSellProtectionResponse(**_revision_service.sell_protection(context=context))


@router.post("/review-revision", response_model=ExitRevisionReviewResponse)
def review_sell_revision(
    payload: ExitRevisionReviewRequest,
    registry: SessionRegistry = Depends(get_session_registry),
    current_user: UserContext = Depends(get_current_user),
) -> ExitRevisionReviewResponse:
    """Revalidate live broker state and return an upward-only revision proposal."""
    require_trading_enabled(current_user)
    context = _require_session(registry, payload.session_id, current_user)
    _validate_broker_scope(context, payload.broker_connection_id)
    try:
        reviewed = _revision_service.review(
            context=context,
            request=RevisionRequest(
                gtt_id=payload.gtt_id,
                proposed_trigger=payload.proposed_trigger,
                proposed_limit_price=payload.proposed_limit_price,
                allow_cancel_replace=payload.allow_cancel_replace,
            ),
        )
    except ExitRevisionError as exc:
        _raise_revision_error(exc)
    return ExitRevisionReviewResponse(**reviewed)


@router.post("/revise", response_model=ExitRevisionConfirmResponse)
def revise_sell_gtt(
    payload: ExitRevisionConfirmRequest,
    registry: SessionRegistry = Depends(get_session_registry),
    placement_guard: PlacementGuardService = Depends(get_placement_guard),
    current_user: UserContext = Depends(get_current_user),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ExitRevisionConfirmResponse:
    """Raise one active SELL GTT trigger after explicit confirmation.

    The broker write is serialized per GTT, deduplicated through the durable
    placement guard, and never retried automatically when the outcome is
    uncertain.
    """
    require_trading_enabled(current_user)
    if not current_user.user_id:
        raise ServiceError("User context missing", error_code="unauthorized", http_status=401)

    context = _require_session(registry, payload.session_id, current_user)
    _validate_broker_scope(context, payload.broker_connection_id)
    guard_context = _placement_context(
        registry,
        payload.session_id,
        current_user,
        expected_connection_id=payload.broker_connection_id,
    )

    explicit_key = payload.idempotency_key or idempotency_header
    idempotency_key, fingerprint = resolve_idempotency_key(
        user_id=current_user.user_id,
        session_id=payload.session_id,
        device_id=current_user.device_id,
        payload={
            "scope": "exit_sell_gtt_revise",
            "gtt_id": payload.gtt_id,
            "proposed_trigger": payload.proposed_trigger,
            "proposed_limit_price": payload.proposed_limit_price,
            "allow_cancel_replace": payload.allow_cancel_replace,
            "broker_connection_id": guard_context.get("broker_connection_id"),
        },
        explicit_key=explicit_key,
    )

    log_audit(
        action="exit_sell_gtt_revise",
        user=current_user,
        resource_type="sell_gtt",
        resource_id=payload.gtt_id,
        broker_connection_id=guard_context.get("broker_connection_id"),
        metadata={
            "session_id": payload.session_id,
            "gtt_id": payload.gtt_id,
            "proposed_trigger": payload.proposed_trigger,
            "proposed_limit_price": payload.proposed_limit_price,
            "allow_cancel_replace": payload.allow_cancel_replace,
            "idempotency_key": idempotency_key,
        },
    )

    try:
        response = _revision_service.confirm(
            context=context,
            request=RevisionRequest(
                gtt_id=payload.gtt_id,
                proposed_trigger=payload.proposed_trigger,
                proposed_limit_price=payload.proposed_limit_price,
                allow_cancel_replace=payload.allow_cancel_replace,
            ),
            placement_guard=placement_guard,
            user_id=current_user.user_id,
            idempotency_key=idempotency_key,
            request_hash_value=fingerprint,
            guard_context=guard_context,
        )
    except PlacementConflictError as exc:
        raise ServiceError(
            str(exc), error_code="duplicate_revision", http_status=exc.http_status
        ) from exc
    except ExitRevisionError as exc:
        _raise_revision_error(exc)

    # Best-effort post-revision cache refresh for the active session.
    try:
        cache = getattr(context, "session_cache", None)
        if cache is not None and hasattr(cache, "refresh_gtt_cache"):
            cache.refresh_gtt_cache()
    except Exception:
        logger.debug("Post-revision GTT cache refresh failed for session %s", payload.session_id)

    return ExitRevisionConfirmResponse(**response)
