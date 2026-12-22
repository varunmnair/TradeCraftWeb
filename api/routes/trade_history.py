"""Trade history endpoints independent of the transient session cache."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.dependencies import get_current_user, get_db_session, get_session_registry
from core.auth.context import UserContext
from core.runtime.session_registry import SessionRegistry
from core.services.trade_history_reconciliation import (
    TradeHistoryReconciliationService,
)
from core.session_data import SessionDataManager

logger = logging.getLogger("tradecraftx.trade_history")

router = APIRouter(prefix="/trade-history", tags=["trade-history"])


class ReconciliationSymbol(BaseModel):
    symbol: str
    exchange: str
    holding_quantity: int
    settled_quantity: int
    t1_quantity: int
    historical_net_quantity: int
    quantity_difference: int
    trade_count: int
    status: str
    reason: Optional[str] = None
    reliability: Optional[str] = None
    warnings: List[str] = []


class ReconciliationResponse(BaseModel):
    session_id: str
    broker: str
    broker_account: Optional[str] = None
    reconciled_at: str
    total_holdings: int
    matched_holdings: int
    mismatched_holdings: int
    missing_holdings: int
    not_verified_holdings: int
    coverage_pct: float
    overall_status: str
    reliability: str
    warnings: List[str] = []
    trade_count: int = 0
    symbols: List[ReconciliationSymbol] = []
    extra_trade_symbols: List[str] = []


def _load_holdings(context) -> Optional[List[Dict[str, Any]]]:
    """Prefer raw broker holdings so T1 quantity is available."""
    try:
        cache = context.session_cache
        holdings = cache.get_holdings()
        if holdings:
            return holdings
        # A successful broker refresh that returned nothing is a genuine
        # zero-holdings account; only fall back when the cache never loaded.
        if getattr(cache, "last_refreshed", 0):
            return []
    except Exception as exc:  # broker may be temporarily unavailable
        logger.warning("Failed to read holdings from session cache: %s", exc)

    try:
        return SessionDataManager(context).load_or_refresh_holdings()
    except Exception as exc:
        logger.warning("Failed to load persisted holdings: %s", exc)
        return None


@router.get(
    "/{session_id}/reconciliation", response_model=ReconciliationResponse
)
def get_trade_history_reconciliation(
    session_id: str,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
    db: Session = Depends(get_db_session),
):
    """Reconcile current holdings with persisted broker-account trade history.

    Authentication and ownership are enforced by ``registry.require_access``;
    no other user's account history can be reached through this endpoint.
    """
    try:
        context = registry.require_access(session_id, current_user)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not context:
        raise HTTPException(status_code=401, detail="Session not found or expired")

    holdings = _load_holdings(context)
    service = TradeHistoryReconciliationService()
    result = service.reconcile(
        user_id=getattr(context, "user_record_id", None) or current_user.user_id,
        broker=context.broker_name,
        broker_account_id=context.broker_user_id,
        holdings=holdings,
        session_id=context.session_id,
        db=db,
    )
    return ReconciliationResponse(**result)
