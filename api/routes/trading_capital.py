"""Trading capital summary API (Phase 3)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query

from api.dependencies import (
    get_current_user,
    get_session_registry,
    get_trading_capital_service,
)
from api.errors import ServiceError
from api.schemas.trading_capital import CapitalSummaryResponse
from core.auth.context import UserContext
from core.runtime.session_registry import SessionRegistry
from core.services.trading_capital_service import TradingCapitalService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/trading-capital", tags=["trading-capital"])


@router.get("/summary", response_model=CapitalSummaryResponse)
def get_capital_summary(
    session_id: str = Query(..., description="Active trading session id"),
    registry: SessionRegistry = Depends(get_session_registry),
    current_user: UserContext = Depends(get_current_user),
    service: TradingCapitalService = Depends(get_trading_capital_service),
):
    """Return read-only deployment/capital summary for selected broker-account scope."""
    context = registry.require_access(session_id, current_user)

    session_cache = None
    broker = None
    broker_connection_id = None
    broker_name = None
    try:
        session_cache = context.session_cache
        broker = context.broker
        broker_connection_id = getattr(context, "broker_connection_id", None)
        broker_name = getattr(context, "broker_name", None)
    except Exception:
        pass

    if broker_connection_id is None:
        # Best-effort extraction from common context shapes.
        for attr in ("connection_id", "broker_connection_id"):
            val = getattr(context, attr, None)
            if val is not None:
                broker_connection_id = val
                break
    if broker_name is None:
        broker_name = getattr(context, "broker_name", None) or getattr(getattr(context, "broker", None), "BROKER_NAME", None)

    try:
        summary = service.get_summary(
            user_id=current_user.user_id,
            session_cache=session_cache,
            broker=broker,
            broker_connection_id=int(broker_connection_id) if broker_connection_id is not None else None,
            broker_name=str(broker_name) if broker_name else None,
        )
    except ServiceError:
        raise
    except Exception as e:
        logger.exception("Capital summary failed: %s", e)
        raise ServiceError(
            "Failed to calculate capital summary",
            error_code="capital_summary_failed",
            http_status=500,
        ) from e

    return CapitalSummaryResponse(**summary.to_dict())
