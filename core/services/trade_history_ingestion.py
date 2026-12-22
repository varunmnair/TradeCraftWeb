"""Common trade-history ingestion service.

Every source (Zerodha CSV upload, Upstox API fetch, and future sources) feeds
normalized candidate executions through :class:`TradeHistoryIngestionService`.
The service validates, assigns execution-level identity, deduplicates and
persists records, then returns structured counts for the API/UI.

Deduplication is idempotent: re-uploading the same CSV or re-fetching an
overlapping broker window never creates new rows. Different fills under one
order are retained because the identity is execution-level, never order-level.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.services.trade_history_normalization import (
    IDENTITY_AMBIGUOUS,
    IDENTITY_FINGERPRINT,
    OWNERSHIP_LEGACY_UNVERIFIED,
    OWNERSHIP_VERIFIED,
    build_execution_identity,
    normalize_account_id,
    normalize_quantity,
    normalize_side,
    normalize_symbol,
    parse_trade_date,
    sanitize_symbol,
)
from db.database import SessionLocal
from db.models import BrokerConnection, UserTrade

LOGGER = logging.getLogger("tradecraftx.trade_history.ingestion")

MAX_REPORTED_ERRORS = 50

# Fields where an incoming value may safely fill a gap but never overwrite an
# already-reliable broker value.
FILL_ONLY_FIELDS = (
    "isin",
    "exchange",
    "segment",
    "series",
    "order_id",
    "order_execution_time",
    "trade_id",
)

# Fields that describe the execution itself. A conflict means the broker
# returned inconsistent data for the same execution id; the stored row wins.
CONFLICT_SENSITIVE_FIELDS = ("symbol", "side", "quantity", "price", "trade_date")

PERSISTED_FIELDS = (
    "symbol",
    "isin",
    "trade_date",
    "exchange",
    "segment",
    "series",
    "side",
    "quantity",
    "price",
    "trade_id",
    "order_id",
    "order_execution_time",
)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _message(row_number: Optional[int], message: str) -> str:
    return f"Row {row_number}: {message}" if row_number is not None else message


def _append_limited(bucket: List[str], message: str) -> None:
    if len(bucket) < MAX_REPORTED_ERRORS:
        bucket.append(message)


def normalize_candidate(
    raw: Dict[str, Any],
    *,
    user_id: int,
    broker: str,
    broker_account_id: Optional[str],
    source: str,
    session_id: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate one candidate execution and return a persistable record."""
    row_number = raw.get("row_number")
    symbol = sanitize_symbol(raw.get("symbol"))
    if not symbol:
        return None, _message(row_number, "empty symbol")

    side = normalize_side(raw.get("side"))
    if side is None:
        return None, _message(row_number, f"invalid side '{raw.get('side', '')}'")

    quantity = normalize_quantity(raw.get("quantity"))
    if quantity is None:
        return None, _message(row_number, "quantity must be > 0")

    price = raw.get("price")
    try:
        price = float(price)
    except (TypeError, ValueError):
        return None, _message(row_number, "invalid price")
    if price < 0:
        return None, _message(row_number, "price must be >= 0")

    parsed_date = parse_trade_date(raw.get("trade_date"))
    if parsed_date is None:
        return None, _message(
            row_number, f"unparseable trade_date '{raw.get('trade_date', '')}'"
        )
    if parsed_date > date.today():
        return None, _message(row_number, f"trade_date in the future '{parsed_date}'")
    if parsed_date < date(2000, 1, 1):
        return None, _message(row_number, f"trade_date too old '{parsed_date}'")

    account = normalize_account_id(broker_account_id or raw.get("broker_account_id"))
    record = {
        "user_id": user_id,
        "session_id": session_id,
        "broker": broker,
        "broker_account_id": account,
        "symbol": symbol,
        "isin": _clean(raw.get("isin")) or None,
        "trade_date": parsed_date.strftime("%Y-%m-%d"),
        "exchange": _clean(raw.get("exchange")).upper() or "NSE",
        "segment": _clean(raw.get("segment")).upper() or "EQ",
        "series": _clean(raw.get("series")).upper() or "EQ",
        "side": side,
        "quantity": quantity,
        "price": price,
        "trade_id": _clean(raw.get("trade_id")) or None,
        "order_id": _clean(raw.get("order_id")) or None,
        "order_execution_time": _clean(raw.get("order_execution_time")) or None,
        "source": source,
        "capture_source": source,
        "ownership_status": (
            OWNERSHIP_VERIFIED if account else OWNERSHIP_LEGACY_UNVERIFIED
        ),
    }
    identity, fingerprint, confidence = build_execution_identity(record)
    record["execution_identity"] = identity
    record["execution_fingerprint"] = fingerprint
    record["identity_confidence"] = confidence
    return record, None


def _merge_existing(existing: UserTrade, incoming: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Fill only missing fields on an existing execution.

    Never overwrites a reliable stored value with incomplete/conflicting source
    data. Returns ``(changed, warnings)``.
    """
    changed = False
    warnings: List[str] = []

    if existing.broker_account_id is None and incoming.get("broker_account_id"):
        existing.broker_account_id = incoming["broker_account_id"]
        existing.ownership_status = OWNERSHIP_VERIFIED
        changed = True

    for field_name in FILL_ONLY_FIELDS:
        incoming_value = incoming.get(field_name)
        existing_value = getattr(existing, field_name, None)
        if (_clean(existing_value) == "" or existing_value is None) and _clean(
            incoming_value
        ):
            setattr(existing, field_name, incoming_value)
            changed = True

    for field_name in CONFLICT_SENSITIVE_FIELDS:
        incoming_value = incoming.get(field_name)
        existing_value = getattr(existing, field_name, None)
        if _clean(incoming_value) and _clean(existing_value) and (
            incoming_value != existing_value
        ):
            warnings.append(
                f"conflicting_{field_name}: kept stored value for execution "
                f"{existing.execution_identity}"
            )

    if incoming.get("identity_confidence") == IDENTITY_AMBIGUOUS:
        existing.identity_confidence = IDENTITY_AMBIGUOUS
        changed = True

    existing.captured_at = datetime.now(timezone.utc)
    existing.source = existing.source or incoming.get("source")
    return changed, warnings


def _matching_candidates(
    db: Session,
    *,
    user_id: int,
    broker: str,
    execution_identity: str,
) -> List[UserTrade]:
    return (
        db.query(UserTrade)
        .filter(
            and_(
                UserTrade.user_id == user_id,
                UserTrade.broker == broker,
                UserTrade.execution_identity == execution_identity,
            )
        )
        .all()
    )


def persist_trades(
    db: Session,
    *,
    user_id: int,
    broker: str,
    broker_account_id: Optional[str],
    trades: Iterable[Dict[str, Any]],
    source: str,
    session_id: Optional[str] = None,
    skipped_symbols: Optional[Iterable[str]] = None,
    parser_errors: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Validate and persist a candidate batch using execution-level identity."""
    account = normalize_account_id(broker_account_id)
    result: Dict[str, Any] = {
        "source": source,
        "broker_account": account,
        "imported_at": _utcnow_iso(),
        "records_received": 0,
        "records_valid": 0,
        "records_inserted": 0,
        "records_updated": 0,
        "records_duplicate": 0,
        "records_rejected": 0,
        "records_ambiguous": 0,
        "errors": [],
        "warnings": [],
        "skipped_symbols": list(dict.fromkeys(skipped_symbols or [])),
    }

    for parser_error in parser_errors or []:
        # Parser/structural errors are batch-level failures, not individual
        # rejected executions, so they are reported without being counted as
        # received records. This keeps received == valid + rejected.
        _append_limited(result["errors"], parser_error)

    seen_in_batch: Dict[str, Dict[str, Any]] = {}
    batch_collisions: set[str] = set()

    for raw in trades:
        result["records_received"] += 1
        record, error = normalize_candidate(
            raw,
            user_id=user_id,
            broker=broker,
            broker_account_id=account,
            source=source,
            session_id=session_id,
        )
        if error is not None:
            result["records_rejected"] += 1
            _append_limited(result["errors"], error)
            symbol = normalize_symbol(raw.get("symbol"))
            if symbol and symbol not in result["skipped_symbols"]:
                result["skipped_symbols"].append(symbol)
            continue

        result["records_valid"] += 1
        identity = record["execution_identity"]

        if identity in seen_in_batch:
            result["records_duplicate"] += 1
            if identity in batch_collisions:
                continue
            batch_collisions.add(identity)
            first = seen_in_batch[identity]
            if (
                record["identity_confidence"] == IDENTITY_FINGERPRINT
                and first.get("_inserted_row_id") is not None
            ):
                row = db.get(UserTrade, first["_inserted_row_id"])
                if row is not None:
                    row.identity_confidence = IDENTITY_AMBIGUOUS
                result["records_ambiguous"] += 1
                _append_limited(
                    result["warnings"],
                    "ambiguous_execution_identity: multiple indistinguishable "
                    f"executions for {record['symbol']} on {record['trade_date']}",
                )
            else:
                _append_limited(
                    result["warnings"],
                    f"duplicate_execution_in_batch: {record['symbol']} "
                    f"{record['trade_date']}",
                )
            continue

        candidates = _matching_candidates(
            db,
            user_id=user_id,
            broker=broker,
            execution_identity=identity,
        )
        exact = [
            candidate
            for candidate in candidates
            if candidate.broker_account_id == record.get("broker_account_id")
        ]
        existing: Optional[UserTrade] = None
        if exact:
            existing = exact[0]
        elif len(candidates) == 1 and candidates[0].broker_account_id is None:
            # A legacy row may be adopted by an account only when the incoming
            # execution carries a stable account. Never move an execution from
            # a known account into an unknown/other account.
            if record.get("broker_account_id"):
                existing = candidates[0]
        elif candidates:
            legacy = [
                candidate
                for candidate in candidates
                if candidate.broker_account_id is None
            ]
            if (
                record.get("broker_account_id")
                and legacy
                and _is_single_account_for_broker(
                    db,
                    user_id=user_id,
                    broker=broker,
                    broker_account_id=record["broker_account_id"],
                )
            ):
                existing = legacy[0]

        if existing is not None:
            changed, merge_warnings = _merge_existing(existing, record)
            for warning in merge_warnings:
                _append_limited(result["warnings"], warning)
            if changed:
                result["records_updated"] += 1
            else:
                result["records_duplicate"] += 1
            seen_in_batch[identity] = record
            continue

        row = UserTrade(**record, captured_at=datetime.now(timezone.utc))
        db.add(row)
        db.flush()
        result["records_inserted"] += 1
        record["_inserted_row_id"] = row.id
        seen_in_batch[identity] = record

    return result


def _is_single_account_for_broker(
    db: Session,
    *,
    user_id: int,
    broker: str,
    broker_account_id: str,
) -> bool:
    """True when ``broker_account_id`` is the only known account for the user."""
    trade_accounts = {
        row[0]
        for row in db.query(UserTrade.broker_account_id)
        .filter(
            UserTrade.user_id == user_id,
            UserTrade.broker == broker,
            UserTrade.broker_account_id.isnot(None),
        )
        .distinct()
        .all()
        if row[0]
    }
    connection_accounts = {
        row[0]
        for row in db.query(BrokerConnection.broker_user_id)
        .filter(
            BrokerConnection.user_id == user_id,
            BrokerConnection.broker_name == broker,
            BrokerConnection.broker_user_id.isnot(None),
        )
        .distinct()
        .all()
        if row[0]
    }
    known = trade_accounts | connection_accounts
    return known <= {broker_account_id}


def legacy_scope_allowed(
    db: Session,
    *,
    user_id: int,
    broker: str,
    broker_account_id: Optional[str],
) -> bool:
    """Whether legacy rows with a NULL account may be read for this account.

    Legacy ownership is only trusted when there is no competing account for
    the same user/broker. Otherwise ambiguous rows stay out of the account
    history rather than being merged into the wrong account.
    """
    if not broker_account_id:
        return False
    return _is_single_account_for_broker(
        db,
        user_id=user_id,
        broker=broker,
        broker_account_id=broker_account_id,
    )


def account_scope_clause(
    *,
    user_id: int,
    broker: str,
    broker_account_id: Optional[str],
    include_legacy: bool,
):
    base = and_(UserTrade.user_id == user_id, UserTrade.broker == broker)
    if not broker_account_id:
        return and_(base, UserTrade.broker_account_id.is_(None))
    if include_legacy:
        return and_(
            base,
            or_(
                UserTrade.broker_account_id == broker_account_id,
                UserTrade.broker_account_id.is_(None),
            ),
        )
    return and_(base, UserTrade.broker_account_id == broker_account_id)


def query_trades_for_account(
    db: Session,
    *,
    user_id: int,
    broker: str,
    broker_account_id: Optional[str],
    symbols: Optional[List[str]] = None,
):
    include_legacy = legacy_scope_allowed(
        db,
        user_id=user_id,
        broker=broker,
        broker_account_id=broker_account_id,
    )
    query = db.query(UserTrade).filter(
        account_scope_clause(
            user_id=user_id,
            broker=broker,
            broker_account_id=broker_account_id,
            include_legacy=include_legacy,
        )
    )
    if symbols:
        normalized = [normalize_symbol(symbol) for symbol in symbols]
        query = query.filter(UserTrade.symbol.in_(normalized))
    return query


def serialize_trade(trade: UserTrade) -> Dict[str, Any]:
    return {
        "symbol": trade.symbol,
        "isin": trade.isin,
        "trade_date": trade.trade_date,
        "exchange": trade.exchange,
        "segment": trade.segment,
        "series": trade.series,
        "side": trade.side,
        "quantity": trade.quantity,
        "price": trade.price,
        "trade_id": trade.trade_id,
        "order_id": trade.order_id,
        "order_execution_time": trade.order_execution_time,
        "source": trade.source,
        "broker_account": trade.broker_account_id,
        "execution_identity": trade.execution_identity,
        "identity_confidence": trade.identity_confidence,
        "ownership_status": trade.ownership_status,
    }


def load_trades_for_account(
    db: Session,
    *,
    user_id: int,
    broker: str,
    broker_account_id: Optional[str],
    symbols: Optional[List[str]] = None,
    descending: bool = True,
) -> List[Dict[str, Any]]:
    query = query_trades_for_account(
        db,
        user_id=user_id,
        broker=broker,
        broker_account_id=broker_account_id,
        symbols=symbols,
    )
    if descending:
        query = query.order_by(
            UserTrade.trade_date.desc(),
            UserTrade.order_execution_time.desc(),
            UserTrade.execution_identity.desc(),
            UserTrade.id.desc(),
        )
    else:
        query = query.order_by(
            UserTrade.trade_date.asc(),
            UserTrade.order_execution_time.asc(),
            UserTrade.execution_identity.asc(),
            UserTrade.id.asc(),
        )
    return [serialize_trade(trade) for trade in query.all()]


class TradeHistoryIngestionService:
    """Persist normalized executions for a broker account."""

    def __init__(self, session_factory=SessionLocal):
        self._session_factory = session_factory

    def ingest(
        self,
        *,
        user_id: int,
        broker: str,
        broker_account_id: Optional[str],
        trades: Iterable[Dict[str, Any]],
        source: str,
        session_id: Optional[str] = None,
        skipped_symbols: Optional[Iterable[str]] = None,
        parser_errors: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        if not user_id:
            raise ValueError("user_id is required for trade ingestion")
        if not broker:
            raise ValueError("broker is required for trade ingestion")

        # Materialize iterables so a unique-key race can be retried safely.
        trade_rows = list(trades)
        skipped = list(skipped_symbols) if skipped_symbols is not None else None
        parser_failures = list(parser_errors) if parser_errors is not None else None

        with self._session_factory() as db:
            for attempt in (1, 2):
                try:
                    result = persist_trades(
                        db,
                        user_id=user_id,
                        broker=broker,
                        broker_account_id=broker_account_id,
                        trades=trade_rows,
                        source=source,
                        session_id=session_id,
                        skipped_symbols=skipped,
                        parser_errors=parser_failures,
                    )
                    db.commit()
                    LOGGER.info(
                        "[TRADE_INGEST] source=%s broker=%s account=%s received=%d "
                        "inserted=%d updated=%d duplicate=%d rejected=%d ambiguous=%d",
                        source,
                        broker,
                        broker_account_id,
                        result["records_received"],
                        result["records_inserted"],
                        result["records_updated"],
                        result["records_duplicate"],
                        result["records_rejected"],
                        result["records_ambiguous"],
                    )
                    return result
                except IntegrityError:
                    db.rollback()
                    if attempt == 1:
                        LOGGER.warning(
                            "Trade ingestion hit a unique-key race; retrying once "
                            "before reporting failure"
                        )
                        continue
                    raise
                except Exception:
                    db.rollback()
                    raise

    def load_account_history(
        self,
        *,
        user_id: int,
        broker: str,
        broker_account_id: Optional[str],
        symbols: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        with self._session_factory() as db:
            return load_trades_for_account(
                db,
                user_id=user_id,
                broker=broker,
                broker_account_id=broker_account_id,
                symbols=symbols,
            )


def get_trade_history_ingestion_service() -> TradeHistoryIngestionService:
    return TradeHistoryIngestionService()
