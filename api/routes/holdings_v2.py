from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from api.dependencies import get_current_user, get_session_registry
from core.auth.context import UserContext
from core.runtime.session_registry import SessionRegistry
from core.services.trade_history_ingestion import (
    TradeHistoryIngestionService,
    load_trades_for_account,
)
from core.services.trade_history_parsers import (
    map_upstox_trades,
    parse_zerodha_tradebook_csv,
)
from core.session_data import SessionDataManager

logger = logging.getLogger("tradecraftx.holdings")


router = APIRouter(prefix="/holdings", tags=["holdings"])


class OrderHistoryStatusResponse(BaseModel):
    available: bool
    trade_count: int
    symbol_count: int
    fetched_at: Optional[str]
    source: Optional[str]
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    skipped_symbols: List[str] = []
    errors: List[str] = []
    # Phase 2 structured import results (populated by upload/fetch).
    broker_account: Optional[str] = None
    imported_at: Optional[str] = None
    records_received: Optional[int] = None
    records_valid: Optional[int] = None
    records_inserted: Optional[int] = None
    records_updated: Optional[int] = None
    records_duplicate: Optional[int] = None
    records_rejected: Optional[int] = None
    records_ambiguous: Optional[int] = None
    warnings: List[str] = []


class HoldingsResponse(BaseModel):
    session_id: str
    broker: str
    broker_user_id: str
    holdings: List[Dict[str, Any]]
    order_history: OrderHistoryStatusResponse


class FetchOrderHistoryRequest(BaseModel):
    days: int = 100


@router.get("/{session_id}", response_model=HoldingsResponse)
def get_holdings(
    session_id: str,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """
    Get holdings for the current session.
    Loads from DB if available, otherwise fetches from broker.
    Order history fields are populated if order history has been fetched.
    """
    registry.require_access(session_id, current_user)
    context = registry.get_session(session_id)
    if not context:
        raise HTTPException(status_code=404, detail="Session not found")

    dm = SessionDataManager(context)

    # Load from DB or fetch from broker
    dm.load_or_refresh_holdings()

    # Enrich with order history data from session cache
    enriched = context.session_cache.get_holdings_enriched()

    # Get order history status
    oh_status = context.session_cache.get_order_history_status()

    return HoldingsResponse(
        session_id=session_id,
        broker=context.broker_name,
        broker_user_id=context.broker_user_id or "",
        holdings=enriched,
        order_history=OrderHistoryStatusResponse(
            available=oh_status["available"],
            trade_count=oh_status["trade_count"],
            symbol_count=oh_status["symbol_count"],
            fetched_at=oh_status["fetched_at"].isoformat() if oh_status["fetched_at"] else None,
            source=oh_status["source"],
        ),
    )


@router.get("/{session_id}/analyze")
def analyze_holdings(
    session_id: str,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """
    Analyze holdings with calculated metrics.
    """
    from core.holdings import HoldingsAnalyzer

    context = registry.require_access(session_id, current_user)
    if not context:
        raise HTTPException(
            status_code=401,
            detail="Session expired. Please restart your session from the Sessions page.",
        )

    context.session_cache.refresh_all_caches()
    holdings_analyzer = HoldingsAnalyzer(
        context.broker_user_id,
        context.broker_name,
        context.user_record_id,
    )
    results = holdings_analyzer.analyze_holdings(
        context.broker, context.session_cache.get_cmp_manager()
    )

    return {"results": results}


@router.post("/{session_id}/holdings/refresh", response_model=HoldingsResponse)
def refresh_holdings(
    session_id: str,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """
    Refresh holdings by fetching from broker and storing in DB.
    Use this when you want fresh data from the broker.
    """
    registry.require_access(session_id, current_user)
    context = registry.get_session(session_id)
    if not context:
        raise HTTPException(status_code=404, detail="Session not found")

    dm = SessionDataManager(context)

    # Fetch fresh from broker and store
    dm.refresh_holdings()

    # Enrich with order history data
    enriched = context.session_cache.get_holdings_enriched()

    oh_status = context.session_cache.get_order_history_status()

    return HoldingsResponse(
        session_id=session_id,
        broker=context.broker_name,
        broker_user_id=context.broker_user_id or "",
        holdings=enriched,
        order_history=OrderHistoryStatusResponse(
            available=oh_status["available"],
            trade_count=oh_status["trade_count"],
            symbol_count=oh_status["symbol_count"],
            fetched_at=oh_status["fetched_at"].isoformat() if oh_status["fetched_at"] else None,
            source=oh_status["source"],
            date_from=oh_status.get("date_from"),
            date_to=oh_status.get("date_to"),
        ),
    )


@router.get("/{session_id}/order-history", response_model=OrderHistoryStatusResponse)
def get_order_history_status(
    session_id: str,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """Get the status of order history for this session."""
    registry.require_access(session_id, current_user)
    context = registry.get_session(session_id)
    if not context:
        raise HTTPException(status_code=404, detail="Session not found")

    oh_status = context.session_cache.get_order_history_status()

    return OrderHistoryStatusResponse(
        available=oh_status["available"],
        trade_count=oh_status["trade_count"],
        symbol_count=oh_status["symbol_count"],
        fetched_at=oh_status["fetched_at"].isoformat() if oh_status["fetched_at"] else None,
        source=oh_status["source"],
        date_from=oh_status.get("date_from"),
        date_to=oh_status.get("date_to"),
    )


class TradeResponse(BaseModel):
    symbol: str
    trade_date: Optional[str]
    side: str
    quantity: int
    price: float
    trade_id: Optional[str]
    source: str


class TradesListResponse(BaseModel):
    trades: List[Dict[str, Any]]
    total_count: int
    symbol: Optional[str] = None


@router.get("/{session_id}/trades", response_model=TradesListResponse)
def get_trades(
    session_id: str,
    symbol: Optional[str] = None,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """
    Get trades for this broker account, optionally filtered by symbol.

    Ownership is the stable broker account, not the transient session, so the
    history survives session recreation. Newest executions are returned first
    with a deterministic tie-break.
    """
    registry.require_access(session_id, current_user)
    context = registry.get_session(session_id)
    if not context:
        raise HTTPException(status_code=404, detail="Session not found")

    from db.database import SessionLocal

    db = SessionLocal()
    try:
        trades_data = load_trades_for_account(
            db,
            user_id=context.user_record_id or current_user.user_id,
            broker=context.broker_name,
            broker_account_id=context.broker_user_id,
            symbols=[symbol] if symbol else None,
            descending=True,
        )
    finally:
        db.close()

    return TradesListResponse(
        trades=trades_data,
        total_count=len(trades_data),
        symbol=symbol,
    )


@router.post("/{session_id}/order-history/fetch", response_model=OrderHistoryStatusResponse)
def fetch_order_history(
    session_id: str,
    payload: FetchOrderHistoryRequest,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """
    Fetch order history from Upstox broker for the configured number of days.

    The fetched executions are merged idempotently into the broker account's
    persistent history: existing executions are deduplicated or updated, never
    dropped. History outlives the transient session.
    """
    registry.require_access(session_id, current_user)
    context = registry.get_session(session_id)
    if not context:
        raise HTTPException(status_code=404, detail="Session not found")

    if context.broker_name != "upstox":
        raise HTTPException(
            status_code=400,
            detail="Order history fetch is only supported for Upstox broker. Use upload endpoint for Zerodha.",
        )

    try:
        broker_trades = context.broker.trades(days=payload.days) or []
        logging.info(
            "Fetched %d trades from %s broker (requested %d days)",
            len(broker_trades),
            context.broker_name,
            payload.days,
        )

        batch = map_upstox_trades(
            broker_trades,
            broker_account_id=context.broker_user_id,
            source="upstox_api",
            source_days=payload.days,
        )
        result = _ingest_parsed_batch(
            context=context,
            registry=registry,
            user_id=current_user.user_id,
            batch=batch,
        )

        return _build_status_response(context, result=result)

    except Exception as e:
        logging.error(f"Error fetching order history: {type(e).__name__}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to fetch order history: {str(e)}")


@router.post("/{session_id}/order-history/upload", response_model=OrderHistoryStatusResponse)
async def upload_order_history(
    session_id: str,
    file: UploadFile = File(...),
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """
    Upload Zerodha tradebook CSV.

    Uploaded executions are merged idempotently into the broker account's
    persistent history: existing executions are deduplicated or updated, never
    dropped. History outlives the transient session.

    Expected CSV format:
    symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time
    """
    registry.require_access(session_id, current_user)
    context = registry.get_session(session_id)
    if not context:
        raise HTTPException(status_code=404, detail="Session not found")

    if context.broker_name != "zerodha":
        raise HTTPException(
            status_code=400,
            detail="Tradebook upload is only supported for Zerodha broker.",
        )

    # Read and parse CSV
    content = await file.read()
    try:
        decoded_content = content.decode("utf-8")
    except UnicodeDecodeError:
        try:
            decoded_content = content.decode("latin-1")
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid file encoding")

    batch = parse_zerodha_tradebook_csv(
        decoded_content,
        broker_account_id=context.broker_user_id,
    )
    logging.info(
        "[CSV_UPLOAD] Parsed %d candidate rows, %d errors",
        len(batch.records),
        len(batch.errors),
    )
    if batch.missing_columns:
        raise HTTPException(
            status_code=400,
            detail=f"Missing required column: {batch.missing_columns[0]}",
        )
    if not batch.records:
        raise HTTPException(
            status_code=400,
            detail=f"No valid trades found. Errors: {batch.errors[:5]}",
        )

    result = _ingest_parsed_batch(
        context=context,
        registry=registry,
        user_id=current_user.user_id,
        batch=batch,
    )

    return _build_status_response(context, result=result)


@router.delete("/{session_id}/order-history")
def clear_order_history(
    session_id: str,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """Clear the cached order history for this session.

    Persisted broker-account executions are intentionally retained; Phase 2
    preserves all valid historical trades and only reconciliation/read paths
    may inspect them.
    """
    registry.require_access(session_id, current_user)
    context = registry.get_session(session_id)
    if not context:
        raise HTTPException(status_code=404, detail="Session not found")

    context.session_cache.clear_order_history()
    return {
        "message": "Order history cleared from this session. Persisted trade history was retained."
    }


def _ingest_parsed_batch(
    *,
    context,
    registry: SessionRegistry,
    user_id: int,
    batch,
) -> Dict[str, Any]:
    """Persist a parsed batch and refresh every affected session cache."""
    service = TradeHistoryIngestionService()
    result = service.ingest(
        user_id=user_id,
        broker=context.broker_name,
        broker_account_id=context.broker_user_id,
        trades=batch.records,
        source=batch.source,
        session_id=context.session_id,
        skipped_symbols=batch.skipped_symbols,
        parser_errors=batch.errors,
    )
    _update_trade_sync_metadata(
        user_id=user_id,
        broker=context.broker_name,
        broker_account_id=context.broker_user_id,
    )
    _refresh_trade_history_caches(
        context=context,
        registry=registry,
        user_id=user_id,
    )
    return result


def _update_trade_sync_metadata(
    *, user_id: int, broker: str, broker_account_id: Optional[str]
) -> None:
    from datetime import datetime

    from db.database import SessionLocal
    from db.models import TradeSyncMetadata

    db = SessionLocal()
    try:
        trades = load_trades_for_account(
            db,
            user_id=user_id,
            broker=broker,
            broker_account_id=broker_account_id,
        )
        sync_meta = db.query(TradeSyncMetadata).filter(
            TradeSyncMetadata.user_id == user_id,
            TradeSyncMetadata.broker == broker,
        ).first()
        if sync_meta is None:
            sync_meta = TradeSyncMetadata(user_id=user_id, broker=broker)
            db.add(sync_meta)
        sync_meta.last_capture_date = datetime.now().date()
        sync_meta.last_capture_trade_count = len(trades)
        sync_meta.last_updated_at = datetime.now()
        db.commit()
    finally:
        db.close()


def _refresh_trade_history_caches(
    *, context, registry: SessionRegistry, user_id: int
) -> None:
    """Make newly ingested executions visible without a restart."""
    from db.database import SessionLocal

    db = SessionLocal()
    try:
        trades = load_trades_for_account(
            db,
            user_id=user_id,
            broker=context.broker_name,
            broker_account_id=context.broker_user_id,
        )
    finally:
        db.close()

    source = trades[0].get("source") if trades else None
    context.session_cache.set_order_history(trades, source=source or "persisted")

    refresh = getattr(registry, "refresh_trade_history_for_account", None)
    if refresh is not None:
        refresh(
            user_id=user_id,
            broker=context.broker_name,
            broker_account_id=context.broker_user_id,
            skip_session_id=context.session_id,
        )


def _build_status_response(context, result: Optional[Dict[str, Any]] = None):
    oh_status = context.session_cache.get_order_history_status()
    payload: Dict[str, Any] = {
        "available": oh_status["available"],
        "trade_count": oh_status["trade_count"],
        "symbol_count": oh_status["symbol_count"],
        "fetched_at": (
            oh_status["fetched_at"].isoformat() if oh_status["fetched_at"] else None
        ),
        "source": oh_status["source"],
        "date_from": oh_status.get("date_from"),
        "date_to": oh_status.get("date_to"),
    }
    if result:
        payload.update(
            {
                "broker_account": result.get("broker_account"),
                "imported_at": result.get("imported_at"),
                "records_received": result.get("records_received"),
                "records_valid": result.get("records_valid"),
                "records_inserted": result.get("records_inserted"),
                "records_updated": result.get("records_updated"),
                "records_duplicate": result.get("records_duplicate"),
                "records_rejected": result.get("records_rejected"),
                "records_ambiguous": result.get("records_ambiguous"),
                "skipped_symbols": result.get("skipped_symbols") or [],
                "errors": result.get("errors") or [],
                "warnings": result.get("warnings") or [],
            }
        )
    return OrderHistoryStatusResponse(**payload)


@router.post("/{session_id}/wroi-trend")
def compute_wroi_trend(
    session_id: str,
    current_user: UserContext = Depends(get_current_user),
    registry: SessionRegistry = Depends(get_session_registry),
):
    """
    Compute WROI capital efficiency trend and exit scores for each holding.

    Uses OHLCV history to calculate:
    - WROI trend: how each holding's weighted ROI has moved over time.
    - Exit score: EMA structure (50 pts), volume (30 pts), WROI trend (20 pts).
    - Sub-scores (ema_score, volume_score, wroi_score) for UI breakdown.

    Requires OHLCV data via the Upstox analytics token.
    Computation runs inline and may take a few seconds while OHLCV is being fetched.
    """
    from core.exit_scorer import compute_exit_scores
    from core.holdings import HoldingsAnalyzer
    from core.market_data.ohlcv_store import get_ohlcv_multi
    from core.wroi_trend import compute_wroi_trends

    context = registry.require_access(session_id, current_user)
    if not context:
        raise HTTPException(
            status_code=401,
            detail="Session expired. Please restart your session from the Sessions page.",
        )

    context.session_cache.refresh_all_caches()

    holdings_analyzer = HoldingsAnalyzer(
        context.broker_user_id,
        context.broker_name,
        context.user_record_id,
    )
    results = holdings_analyzer.analyze_holdings(
        context.broker, context.session_cache.get_cmp_manager()
    )

    symbols = list(set(
        h.get("symbol", "").replace("-BE", "").replace("#", "").upper()
        for h in results
    ))
    symbols = [s for s in symbols if s]

    if not symbols:
        return {"wroi_trends": {}, "scores": {}}

    logger.info(f"Ensuring OHLCV data for {len(symbols)} symbols...")
    from core.services.ohlcv_refresh_service import OhlcvRefreshService

    ohlcv_svc = OhlcvRefreshService()
    warnings: List[str] = []

    initial_result = ohlcv_svc.refresh_for_symbols(symbols, days=90)
    if initial_result.get("symbols_failed", 0) > 0:
        failed = initial_result["symbols_failed"]
        warnings.append(f"OHLCV refresh failed for {failed} symbol(s)")
        logger.warning("OHLCV initial refresh: %d symbols failed", failed)

    ohlcv_data = get_ohlcv_multi(symbols, days=90)

    # Force-refresh OHLCV for symbols with stale data (latest candle >5 days old)
    # or legacy NULL volume (pre-c[5] is not None fix)
    stale_symbols = []
    for sym, candles in ohlcv_data.items():
        if not candles:
            stale_symbols.append(sym)
        else:
            latest = candles[-1]
            latest_date = latest.get("trade_date")
            if latest_date and (date.today() - latest_date).days > 5:
                stale_symbols.append(sym)
            elif latest.get("volume") is None:
                stale_symbols.append(sym)

    if stale_symbols:
        logger.info(
            "Force-refreshing OHLCV for %d symbols with stale data",
            len(stale_symbols),
        )
        force_result = ohlcv_svc.refresh_for_symbols(
            stale_symbols, days=90, force_refresh=True
        )
        if force_result.get("symbols_failed", 0) > 0:
            failed = force_result["symbols_failed"]
            warnings.append(f"Forced OHLCV refresh failed for {failed} symbol(s)")
            logger.warning("OHLCV force-refresh: %d symbols failed", failed)
        fresh_ohlcv = get_ohlcv_multi(stale_symbols, days=90)
        ohlcv_data.update(fresh_ohlcv)

    # ── Compute and persist thesis_break_price for each holding's entry strategy ──
    from core.services.thesis_break import get_thesis_break_service
    from db.database import SessionLocal
    from db.models import EntryLevel, EntryStrategy

    thesis_svc = get_thesis_break_service()
    db = SessionLocal()
    try:
        strategies = db.query(EntryStrategy).filter(
            EntryStrategy.user_id == context.user_record_id,
            EntryStrategy.broker == context.broker_name,
        ).all()

        strategy_by_symbol: Dict[str, EntryStrategy] = {}
        for s in strategies:
            key = s.symbol.replace("-BE", "").replace("#", "").upper()
            strategy_by_symbol[key] = s

        for sym_clean in symbols:
            strategy = strategy_by_symbol.get(sym_clean)
            if not strategy:
                continue

            candles = ohlcv_data.get(sym_clean, [])
            if not candles or len(candles) < 20:
                continue

            levels = (
                db.query(EntryLevel)
                .filter(EntryLevel.strategy_id == strategy.id)
                .filter(EntryLevel.is_active.is_(True))
                .order_by(EntryLevel.level_no)
                .all()
            )
            entry3_price = None
            for level in levels:
                if level.level_no == 3:
                    entry3_price = level.price
            if entry3_price is None and levels:
                entry3_price = levels[-1].price

            if entry3_price:
                tb_price = thesis_svc.calculate(strategy.symbol, entry3_price, candles)
                if tb_price is not None:
                    strategy.thesis_break_price = tb_price

            # Cleanup old THESIS_BREAK review_status from entry strategies
            if strategy.review_status == "THESIS_BREAK":
                strategy.review_status = "ACTIVE"

        # Clear stale thesis_break_price for symbols no longer in holdings
        for sym_clean, strategy in strategy_by_symbol.items():
            if sym_clean not in symbols and strategy.thesis_break_price is not None:
                strategy.thesis_break_price = None

        db.commit()

        # Extract scalar values before closing the session to avoid detached instance access
        thesis_break_map: Dict[str, float | None] = {
            sym: strategy_by_symbol[sym].thesis_break_price
            for sym in strategy_by_symbol
        }
    finally:
        db.close()

    # Re-check thesis break against freshly computed values on result dicts
    for h in results:
        sym_clean = h.get("symbol", "").replace("-BE", "").replace("#", "").upper()
        tb_price = thesis_break_map.get(sym_clean)
        if tb_price is None:
            continue
        ltp = h.get("last_price")
        if ltp and ltp <= tb_price:
            h["thesis_broken"] = True
            h["thesis_break_price"] = tb_price
            h["thesis_break_pct"] = round((ltp - tb_price) / tb_price * 100, 2)

    total_invested = sum(h.get("invested", 0) for h in results)

    # WROI trends
    trends = compute_wroi_trends(results, ohlcv_data, total_invested)

    # Exit scores (pass pre-computed trends to avoid duplicate work)
    compute_exit_scores(results, ohlcv_data, total_invested, wroi_trends=trends)

    # Build per-symbol score map
    scores: Dict[str, Dict] = {}
    for h in results:
        sym = h.get("symbol", "")
        sym_clean = sym.replace("-BE", "").replace("#", "").upper()
        scores[sym] = {
            "exit_score": h.get("exit_score"),
            "exit_action": h.get("exit_action"),
            "ema_score": h.get("ema_score"),
            "volume_score": h.get("volume_score"),
            "wroi_score": h.get("wroi_score"),
            "wroi_trend": trends.get(sym_clean, "NA"),
        }

    result: Dict[str, Any] = {"wroi_trends": trends, "scores": scores}
    if warnings:
        result["warnings"] = warnings
    return result


def load_session_order_history(context) -> None:
    """
    Load broker-account trade history from the database into a session cache.

    Called when a session is accessed to restore persisted order history. The
    lookup is scoped to the stable broker account, never rewritten onto the new
    session id.
    """
    from db.database import SessionLocal

    db = SessionLocal()
    try:
        trades = load_trades_for_account(
            db,
            user_id=context.user_record_id,
            broker=context.broker_name,
            broker_account_id=context.broker_user_id,
        )
    finally:
        db.close()

    if trades:
        source = trades[0].get("source", "unknown")
        context.session_cache.set_order_history(trades, source=source)
