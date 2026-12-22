"""Opportunity evaluation/ranking API (Phase 3)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query

from api.dependencies import get_current_user, get_session_registry
from api.errors import ServiceError
from api.schemas.opportunity import (
    OpportunityBulkEvaluateRequest,
    OpportunityBulkEvaluateResponse,
    OpportunityEvaluationResponse,
    OpportunityRankingResponse,
)
from core.auth.context import UserContext
from core.runtime.session_registry import SessionRegistry
from core.services.opportunity_evaluation_service import get_opportunity_evaluation_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/opportunities", tags=["opportunities"])


def _resolve_cmp_manager(registry: SessionRegistry, session_id: str, current_user: UserContext):
    context = registry.require_access(session_id, current_user)
    cache = getattr(context, "session_cache", None)
    if cache is None:
        return None
    cmp_mgr = getattr(cache, "cmp_manager", None)
    if cmp_mgr is None:
        try:
            cmp_mgr = cache.get_cmp_manager()
        except Exception:
            cmp_mgr = None
    return cmp_mgr


@router.get("/evaluate/{symbol}", response_model=OpportunityEvaluationResponse)
def evaluate_opportunity(
    symbol: str,
    session_id: str = Query(..., description="Active trading session id"),
    exchange: str = Query("NSE"),
    trading_type: str = Query("SWING"),
    registry: SessionRegistry = Depends(get_session_registry),
    current_user: UserContext = Depends(get_current_user),
):
    cmp_manager = _resolve_cmp_manager(registry, session_id, current_user)
    svc = get_opportunity_evaluation_service()
    try:
        results = svc.evaluate_bulk([symbol], exchange=exchange, trading_type=trading_type, cmp_manager=cmp_manager)
        if not results:
            raise ServiceError("Evaluation produced no result", error_code="evaluation_empty", http_status=500)
        return OpportunityEvaluationResponse(**results[0].to_dict())
    except ServiceError:
        raise
    except Exception as e:
        logger.exception("Opportunity evaluation failed: %s", e)
        raise ServiceError("Opportunity evaluation failed", error_code="opportunity_eval_failed", http_status=500) from e


@router.post("/evaluate-bulk", response_model=OpportunityBulkEvaluateResponse)
def evaluate_opportunities_bulk(
    payload: OpportunityBulkEvaluateRequest,
    session_id: str = Query(..., description="Active trading session id"),
    exchange: str = Query("NSE"),
    registry: SessionRegistry = Depends(get_session_registry),
    current_user: UserContext = Depends(get_current_user),
):
    cmp_manager = _resolve_cmp_manager(registry, session_id, current_user)
    svc = get_opportunity_evaluation_service()
    try:
        results = svc.evaluate_bulk(payload.symbols, exchange=exchange, trading_type=payload.trading_type, cmp_manager=cmp_manager)
        return OpportunityBulkEvaluateResponse(results=[OpportunityEvaluationResponse(**r.to_dict()) for r in results])
    except ServiceError:
        raise
    except Exception as e:
        logger.exception("Bulk opportunity evaluation failed: %s", e)
        raise ServiceError("Bulk opportunity evaluation failed", error_code="opportunity_eval_failed", http_status=500) from e


@router.get("/rank", response_model=OpportunityRankingResponse)
def rank_opportunities(
    session_id: str = Query(..., description="Active trading session id"),
    state: str = Query("BANKED"),
    trading_type: str = Query("SWING"),
    exchange: str | None = Query(None),
    registry: SessionRegistry = Depends(get_session_registry),
    current_user: UserContext = Depends(get_current_user),
):
    cmp_manager = _resolve_cmp_manager(registry, session_id, current_user)
    state_n = str(state or "BANKED").strip().upper()
    if state_n != "BANKED":
        raise ServiceError(
            "Only BANKED ranking is supported in Phase 3",
            error_code="unsupported_rank_state",
            http_status=400,
        )
    svc = get_opportunity_evaluation_service()
    try:
        ranked = svc.rank_banked(trading_type=trading_type, exchange=exchange, cmp_manager=cmp_manager)
        return OpportunityRankingResponse(
            trading_type=ranked["trading_type"],
            state=ranked["state"],
            confirmed=[OpportunityEvaluationResponse(**r) for r in ranked["confirmed"]],
            provisional=[OpportunityEvaluationResponse(**r) for r in ranked["provisional"]],
        )
    except ServiceError:
        raise
    except Exception as e:
        logger.exception("Opportunity ranking failed: %s", e)
        raise ServiceError("Opportunity ranking failed", error_code="opportunity_rank_failed", http_status=500) from e
