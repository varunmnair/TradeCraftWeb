from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from api.dependencies import get_current_user, get_db_session
from api.errors import ServiceError
from api.schemas.trading_suitability import (
    TradingSuitabilityItem,
    TradingSuitabilityListResponse,
)
from core.auth.context import UserContext
from core.services.trading_suitability_service import (
    SUPPORTED_TRADING_TYPES,
    get_trading_suitability_service,
)

router = APIRouter(prefix="/trading-suitability", tags=["trading-suitability"])


def _normalize_symbol(symbol: str) -> str:
    return str(symbol or "").strip().upper()


@router.get("/{symbol}", response_model=TradingSuitabilityListResponse)
def get_symbol_trading_suitability(
    symbol: str,
    exchange: str = Query(default="NSE"),
    db: Session = Depends(get_db_session),
    current_user: UserContext = Depends(get_current_user),
):
    _ = current_user
    service = get_trading_suitability_service()
    symbol_n = _normalize_symbol(symbol)
    exchange_n = str(exchange or "NSE").strip().upper() or "NSE"
    # Use a request-scoped service with DB if needed for persistence; reads can use global.
    scoped = type(service)(db=db, registry=service.registry)
    results = scoped.get_symbol_suitability(symbol_n, exchange=exchange_n)
    return TradingSuitabilityListResponse(
        symbol=symbol_n,
        exchange=exchange_n,
        results=[TradingSuitabilityItem(**r) for r in results],
    )


@router.get("/{symbol}/{trading_type}", response_model=TradingSuitabilityItem)
def get_trading_suitability_for_type(
    symbol: str,
    trading_type: str,
    exchange: str = Query(default="NSE"),
    db: Session = Depends(get_db_session),
    current_user: UserContext = Depends(get_current_user),
):
    _ = current_user
    t = str(trading_type or "").strip().upper()
    if t not in SUPPORTED_TRADING_TYPES:
        raise ServiceError(
            f"Unsupported trading type '{trading_type}'",
            error_code="invalid_trading_type",
            http_status=400,
        )
    service = get_trading_suitability_service()
    scoped = type(service)(db=db, registry=service.registry)
    item = scoped.get_suitability(
        _normalize_symbol(symbol), t, exchange=str(exchange or "NSE").upper()
    )
    return TradingSuitabilityItem(**item)


@router.post("/{symbol}/evaluate/swing", response_model=TradingSuitabilityItem)
def evaluate_swing_suitability(
    symbol: str,
    exchange: str = Query(default="NSE"),
    db: Session = Depends(get_db_session),
    current_user: UserContext = Depends(get_current_user),
):
    _ = current_user
    symbol_n = _normalize_symbol(symbol)
    exchange_n = str(exchange or "NSE").strip().upper() or "NSE"

    candles = []
    try:
        from core.market_data.ohlcv_store import ensure_ohlcv, get_ohlcv_multi

        ensure_ohlcv([symbol_n], days=90)
        ohlcv_data = get_ohlcv_multi([symbol_n], days=90)
        candles = ohlcv_data.get(symbol_n, []) or []
    except Exception:
        candles = []

    service = get_trading_suitability_service()
    scoped = type(service)(db=db, registry=service.registry)
    result = scoped.evaluate(
        symbol=symbol_n,
        trading_type="SWING",
        exchange=exchange_n,
        candles=candles,
        persist=True,
    )
    return TradingSuitabilityItem(**result)


@router.post("/{symbol}/evaluate/{trading_type}", response_model=TradingSuitabilityItem)
def evaluate_trading_suitability(
    symbol: str,
    trading_type: str,
    exchange: str = Query(default="NSE"),
    db: Session = Depends(get_db_session),
    current_user: UserContext = Depends(get_current_user),
):
    _ = current_user
    symbol_n = _normalize_symbol(symbol)
    exchange_n = str(exchange or "NSE").strip().upper() or "NSE"
    t = str(trading_type or "").strip().upper()
    if t not in SUPPORTED_TRADING_TYPES:
        raise ServiceError(
            f"Unsupported trading type '{trading_type}'",
            error_code="invalid_trading_type",
            http_status=400,
        )

    if t != "SWING":
        # Do not expose nonfunctional LONG/DAY evaluation as successful evaluations.
        return TradingSuitabilityItem(
            symbol=symbol_n,
            exchange=exchange_n,
            trading_type=t,
            suitability_status="NOT_EVALUATED",
            evaluation_score=None,
            reasons=["Evaluation for this trading type is not implemented yet."],
            evaluated_at=None,
        )

    return evaluate_swing_suitability(
        symbol=symbol_n,
        exchange=exchange_n,
        db=db,
        current_user=current_user,
    )
