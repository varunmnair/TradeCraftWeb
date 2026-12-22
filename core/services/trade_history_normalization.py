"""Normalization and execution-identity helpers for broker trade history.

These helpers are shared by the CSV/API source adapters, the ingestion service
and the reconciliation service. They intentionally contain no database access
so they are easy to test in isolation.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple

# Ids/statuses persisted on ``UserTrade``.
IDENTITY_BROKER_EXECUTION = "broker_execution_id"
IDENTITY_FINGERPRINT = "fingerprint"
IDENTITY_AMBIGUOUS = "ambiguous"
IDENTITY_LEGACY = "legacy"

OWNERSHIP_VERIFIED = "VERIFIED"
OWNERSHIP_LEGACY_UNVERIFIED = "LEGACY_UNVERIFIED"

EXECUTION_ID_PREFIX = "bid:"
FINGERPRINT_PREFIX = "fp:"

TRADE_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%Y-%m-%dT%H:%M:%S",
    "%d-%m-%YT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
)

# Symbols can contain '&' (M&M), suffixes such as '-BE'/'-EQ', and '#' on some
# broker exports. Validation must never silently rewrite a symbol into another.
_SYMBOL_CLEAN_RE = re.compile(r"[^A-Z0-9&\-.#]")


def normalize_symbol(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip().upper()


def sanitize_symbol(value: Any) -> str:
    """Uppercase and drop characters brokers never use in tradable symbols."""
    return _SYMBOL_CLEAN_RE.sub("", normalize_symbol(value))


def normalize_side(value: Any) -> Optional[str]:
    if value is None:
        return None
    side = str(value).strip().upper()
    if side in ("BUY", "B", "BOUGHT"):
        return "BUY"
    if side in ("SELL", "S", "SOLD"):
        return "SELL"
    return None


def parse_trade_date(value: Any) -> Optional[date]:
    """Parse a broker trade date into a ``date`` or return ``None``."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    # ISO timestamps are common in execution timestamps.
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for fmt in TRADE_DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def coerce_trade_date(value: Any) -> Optional[str]:
    parsed = parse_trade_date(value)
    return parsed.strftime("%Y-%m-%d") if parsed else None


def normalize_timestamp(value: Any) -> Optional[str]:
    """Return a stable string timestamp without losing execution ordering."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    if not raw or raw.upper() == "NA":
        return None
    if "T" in raw:
        return raw
    # Zerodha CSV uses "YYYY-MM-DD HH:MM:SS"; keep the space form for display.
    return raw


def normalize_price(value: Any) -> Optional[float]:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if price < 0:
        return None
    return price


def normalize_quantity(value: Any) -> Optional[int]:
    try:
        quantity = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    if quantity <= 0:
        return None
    return quantity


def _canonical(value: Any) -> str:
    return "" if value is None else str(value).strip()


def compute_execution_fingerprint(record: Dict[str, Any]) -> str:
    """Deterministic fingerprint of the fields that describe one execution."""
    price = record.get("price")
    try:
        price_key = f"{float(price):.6f}"
    except (TypeError, ValueError):
        price_key = _canonical(price)
    parts = [
        _canonical(record.get("broker")),
        _canonical(record.get("broker_account_id")),
        _canonical(record.get("symbol")),
        _canonical(record.get("side")),
        _canonical(record.get("quantity")),
        price_key,
        _canonical(record.get("trade_date")),
        _canonical(record.get("order_execution_time")),
        _canonical(record.get("order_id")),
    ]
    payload = "|".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_execution_identity(
    record: Dict[str, Any],
) -> Tuple[str, str, str]:
    """Return ``(execution_identity, fingerprint, identity_confidence)``.

    A broker execution id is preferred. When it is unavailable a deterministic
    fingerprint is used; callers must treat fingerprint identities as
    unverified for reliability purposes.
    """
    trade_id = _canonical(record.get("trade_id"))
    fingerprint = compute_execution_fingerprint(record)
    if trade_id:
        return (
            f"{EXECUTION_ID_PREFIX}{trade_id}",
            fingerprint,
            IDENTITY_BROKER_EXECUTION,
        )
    return (
        f"{FINGERPRINT_PREFIX}{fingerprint}",
        fingerprint,
        IDENTITY_FINGERPRINT,
    )


def is_verified_identity(confidence: Optional[str]) -> bool:
    return confidence == IDENTITY_BROKER_EXECUTION


def normalize_account_id(value: Any) -> Optional[str]:
    if value is None:
        return None
    account = str(value).strip()
    return account or None
