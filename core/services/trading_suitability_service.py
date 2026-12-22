"""Generic trading suitability framework.

Phase 1 supports SWING evaluation by adapting SwingEligibilityService.
LONG and DAY are registered but return NOT_EVALUATED.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from sqlalchemy.orm import Session

from db.database import SessionLocal
from db.models import TradingSuitability

logger = logging.getLogger("tradecraftx.trading_suitability")

SUPPORTED_TRADING_TYPES = ("SWING", "LONG", "DAY")
SUITABILITY_STATUSES = ("SUITABLE", "NOT_SUITABLE", "REVIEW_REQUIRED", "NOT_EVALUATED")


@dataclass
class SuitabilityEvaluation:
    trading_type: str
    suitability_status: str
    evaluation_score: float | None
    reasons: list[str] = field(default_factory=list)
    evaluated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        return {
            "trading_type": self.trading_type,
            "suitability_status": self.suitability_status,
            "evaluation_score": self.evaluation_score,
            "reasons": list(self.reasons),
            "evaluated_at": self.evaluated_at,
        }


class TradingSuitabilityEvaluator(Protocol):
    trading_type: str

    def evaluate(
        self,
        *,
        symbol: str,
        exchange: str,
        trading_type: str,
        candles: list[dict[str, Any]] | None = None,
        config: Any = None,
    ) -> SuitabilityEvaluation:
        ...


class SwingSuitabilityEvaluator:
    trading_type = "SWING"

    def evaluate(
        self,
        *,
        symbol: str,
        exchange: str,
        trading_type: str,
        candles: list[dict[str, Any]] | None = None,
        config: Any = None,
    ) -> SuitabilityEvaluation:
        from core.services.swing_eligibility import get_swing_eligibility_service

        now = datetime.now(timezone.utc)
        if candles is None:
            return SuitabilityEvaluation(
                trading_type="SWING",
                suitability_status="NOT_EVALUATED",
                evaluation_score=None,
                reasons=["Missing OHLCV data"],
                evaluated_at=now,
            )

        svc = get_swing_eligibility_service()
        result = svc.evaluate(symbol, candles)
        reasons = list(result.get("reasons") or [])

        insufficient = any("insufficient ohlcv" in str(r).lower() for r in reasons)
        if insufficient:
            return SuitabilityEvaluation(
                trading_type="SWING",
                suitability_status="REVIEW_REQUIRED",
                evaluation_score=None,
                reasons=reasons,
                evaluated_at=now,
            )

        if result.get("swing_eligible") is True:
            return SuitabilityEvaluation(
                trading_type="SWING",
                suitability_status="SUITABLE",
                evaluation_score=None,
                reasons=reasons,
                evaluated_at=now,
            )

        return SuitabilityEvaluation(
            trading_type="SWING",
            suitability_status="NOT_SUITABLE",
            evaluation_score=None,
            reasons=reasons,
            evaluated_at=now,
        )


class NotImplementedSuitabilityEvaluator:
    def __init__(self, trading_type: str):
        self.trading_type = trading_type

    def evaluate(
        self,
        *,
        symbol: str,
        exchange: str,
        trading_type: str,
        candles: list[dict[str, Any]] | None = None,
        config: Any = None,
    ) -> SuitabilityEvaluation:
        return SuitabilityEvaluation(
            trading_type=self.trading_type,
            suitability_status="NOT_EVALUATED",
            evaluation_score=None,
            reasons=["Evaluation for this trading type is not implemented yet."],
            evaluated_at=datetime.now(timezone.utc),
        )


class TradingSuitabilityRegistry:
    def __init__(self) -> None:
        self._evaluators: dict[str, TradingSuitabilityEvaluator] = {}

    def register(self, evaluator: TradingSuitabilityEvaluator) -> None:
        self._evaluators[evaluator.trading_type.upper()] = evaluator

    def get(self, trading_type: str) -> TradingSuitabilityEvaluator | None:
        return self._evaluators.get(str(trading_type or "").upper())

    def supported_types(self) -> list[str]:
        return list(SUPPORTED_TRADING_TYPES)


def build_default_suitability_registry() -> TradingSuitabilityRegistry:
    registry = TradingSuitabilityRegistry()
    registry.register(SwingSuitabilityEvaluator())
    registry.register(NotImplementedSuitabilityEvaluator("LONG"))
    registry.register(NotImplementedSuitabilityEvaluator("DAY"))
    return registry


class TradingSuitabilityService:
    def __init__(self, db: Session | None = None, registry: TradingSuitabilityRegistry | None = None):
        self._db = db
        self._registry = registry or build_default_suitability_registry()

    @property
    def registry(self) -> TradingSuitabilityRegistry:
        return self._registry

    def _session(self) -> Session:
        if self._db is not None:
            return self._db
        return SessionLocal()

    @staticmethod
    def _normalize_symbol(symbol: str) -> str:
        return str(symbol or "").strip().upper()

    @staticmethod
    def _normalize_exchange(exchange: str | None) -> str:
        return str(exchange or "NSE").strip().upper() or "NSE"

    @staticmethod
    def _normalize_type(trading_type: str) -> str:
        t = str(trading_type or "").strip().upper()
        if t not in SUPPORTED_TRADING_TYPES:
            raise ValueError(
                f"Unsupported trading type '{trading_type}'. Supported: {', '.join(SUPPORTED_TRADING_TYPES)}"
            )
        return t

    def _get_or_create_row(
        self, db: Session, *, symbol: str, exchange: str, trading_type: str
    ) -> TradingSuitability:
        row = (
            db.query(TradingSuitability)
            .filter(
                TradingSuitability.symbol == symbol,
                TradingSuitability.exchange == exchange,
                TradingSuitability.trading_type == trading_type,
            )
            .first()
        )
        if row is None:
            row = TradingSuitability(
                symbol=symbol,
                exchange=exchange,
                trading_type=trading_type,
                suitability_status="NOT_EVALUATED",
            )
            db.add(row)
            db.flush()
        return row

    @staticmethod
    def _serialize_row(row: TradingSuitability) -> dict[str, Any]:
        reasons: list[str] = []
        if row.evaluation_reasons_json:
            try:
                parsed = json.loads(row.evaluation_reasons_json)
                if isinstance(parsed, list):
                    reasons = [str(r) for r in parsed]
            except Exception:
                reasons = []
        return {
            "symbol": row.symbol,
            "exchange": row.exchange,
            "trading_type": row.trading_type,
            "suitability_status": row.suitability_status,
            "evaluation_score": row.evaluation_score,
            "reasons": reasons,
            "evaluated_at": row.evaluated_at,
        }

    def get_symbol_suitability(
        self, symbol: str, exchange: str | None = "NSE"
    ) -> list[dict[str, Any]]:
        symbol_n = self._normalize_symbol(symbol)
        exchange_n = self._normalize_exchange(exchange)
        db = self._session()
        owns = self._db is None
        try:
            rows = (
                db.query(TradingSuitability)
                .filter(
                    TradingSuitability.symbol == symbol_n,
                    TradingSuitability.exchange == exchange_n,
                )
                .all()
            )
            by_type = {r.trading_type: r for r in rows}
            result: list[dict[str, Any]] = []
            for t in SUPPORTED_TRADING_TYPES:
                row = by_type.get(t)
                if row is not None:
                    result.append(self._serialize_row(row))
                else:
                    # Do not persist NOT_EVALUATED placeholders on read; return virtual.
                    result.append(
                        {
                            "symbol": symbol_n,
                            "exchange": exchange_n,
                            "trading_type": t,
                            "suitability_status": "NOT_EVALUATED",
                            "evaluation_score": None,
                            "reasons": (
                                ["Evaluation for this trading type is not implemented yet."]
                                if t in {"LONG", "DAY"}
                                else []
                            ),
                            "evaluated_at": None,
                        }
                    )
            return result
        finally:
            if owns:
                db.close()

    def get_suitability(
        self, symbol: str, trading_type: str, exchange: str | None = "NSE"
    ) -> dict[str, Any]:
        t = self._normalize_type(trading_type)
        for item in self.get_symbol_suitability(symbol, exchange=exchange):
            if item["trading_type"] == t:
                return item
        raise ValueError(f"Suitability not found for {symbol} {t}")

    def evaluate(
        self,
        symbol: str,
        trading_type: str,
        exchange: str | None = "NSE",
        candles: list[dict[str, Any]] | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        symbol_n = self._normalize_symbol(symbol)
        exchange_n = self._normalize_exchange(exchange)
        t = self._normalize_type(trading_type)
        evaluator = self._registry.get(t)
        if evaluator is None:
            evaluation = SuitabilityEvaluation(
                trading_type=t,
                suitability_status="NOT_EVALUATED",
                evaluation_score=None,
                reasons=["Evaluation for this trading type is not implemented yet."],
                evaluated_at=datetime.now(timezone.utc),
            )
        else:
            evaluation = evaluator.evaluate(
                symbol=symbol_n,
                exchange=exchange_n,
                trading_type=t,
                candles=candles,
            )

        if not persist:
            return {
                "symbol": symbol_n,
                "exchange": exchange_n,
                "trading_type": evaluation.trading_type,
                "suitability_status": evaluation.suitability_status,
                "evaluation_score": evaluation.evaluation_score,
                "reasons": list(evaluation.reasons),
                "evaluated_at": evaluation.evaluated_at,
            }

        db = self._session()
        owns = self._db is None
        try:
            row = self._get_or_create_row(
                db, symbol=symbol_n, exchange=exchange_n, trading_type=t
            )
            row.suitability_status = evaluation.suitability_status
            row.evaluation_score = evaluation.evaluation_score
            row.evaluation_reasons_json = json.dumps(list(evaluation.reasons))
            row.evaluated_at = evaluation.evaluated_at
            db.commit()
            db.refresh(row)
            return self._serialize_row(row)
        finally:
            if owns:
                db.close()


_suitability_service: TradingSuitabilityService | None = None


def get_trading_suitability_service() -> TradingSuitabilityService:
    global _suitability_service
    if _suitability_service is None:
        _suitability_service = TradingSuitabilityService()
    return _suitability_service
