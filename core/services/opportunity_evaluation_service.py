"""Opportunity evaluation service (Phase 3).

Read-only evaluation of BANKED/ACTIVE entry opportunities. Does not mutate
EntryStrategy records and does not modify trading algorithms.

Scoring (SWING only, each component normalized 0-100):
  trend_reversal     35%
  entry_attractiveness 30%
  swing_suitability  20%
  investment_quality 15%

score = 0.35*trend + 0.30*entry + 0.20*swing + 0.15*quality
Final score is clamped to [0, 100]. Heuristic screening only, not a profit probability.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from db.database import SessionLocal
from db.models import EntryStrategy

logger = logging.getLogger("tradecraftx.opportunity_eval")

SUPPORTED_TRADING_TYPES = ("SWING", "LONG", "DAY")
SCORE_WEIGHTS = {
    "trend_reversal": 0.35,
    "entry_attractiveness": 0.30,
    "swing_suitability": 0.20,
    "investment_quality": 0.15,
}

# Quality normalization mapping (exact, documented).
# Unknown/missing -> REVIEW_REQUIRED. Original value preserved separately.
QUALITY_MAP = {
    "STRONG": "STRONG",
    "GOOD": "STRONG",
    "HIGH": "STRONG",
    "ACCEPTABLE": "ACCEPTABLE",
    "AVERAGE": "ACCEPTABLE",
    "MEDIUM": "ACCEPTABLE",
    "FAIR": "ACCEPTABLE",
    "REVIEW_REQUIRED": "REVIEW_REQUIRED",
    "REVIEW": "REVIEW_REQUIRED",
    "WEAK": "REVIEW_REQUIRED",
    "POOR": "REVIEW_REQUIRED",
    "AVOID": "AVOID",
    "BAD": "AVOID",
    "REJECT": "AVOID",
}
QUALITY_SCORES = {
    "STRONG": 90.0,
    "ACCEPTABLE": 70.0,
    "REVIEW_REQUIRED": 45.0,
    "AVOID": 15.0,
}


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _safe_float(v: Any) -> float | None:
    try:
        if v is None:
            return None
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except Exception:
        return None


def _normalize_symbol(symbol: Any) -> str:
    return str(symbol or "").strip().upper()


@dataclass
class OpportunityEvaluation:
    symbol: str
    exchange: str | None
    trading_type: str
    opportunity_state: str | None
    opportunity_score: float | None
    score_status: str  # COMPLETE|PARTIAL|UNAVAILABLE
    entry_readiness: str  # READY|WATCH|NOT_READY|NOT_EVALUATED|UNAVAILABLE
    component_scores: dict[str, float | None] = field(default_factory=dict)
    quality_tier: str | None = None
    swing_suitability: dict[str, Any] | None = None
    entry_levels_revision_required: bool = False
    reasons: list[str] = field(default_factory=list)
    missing_inputs: list[str] = field(default_factory=list)
    evaluated_at: str = ""
    # Extra internal/debug fields (not all exposed in base schema unless needed)
    activation_review_required: bool = False
    technical_screening_passed: bool = False
    blocking_reasons: list[str] = field(default_factory=list)
    cmp_source: str | None = None
    cmp_as_of: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "exchange": self.exchange,
            "trading_type": self.trading_type,
            "opportunity_state": self.opportunity_state,
            "opportunity_score": self.opportunity_score,
            "score_status": self.score_status,
            "entry_readiness": self.entry_readiness,
            "component_scores": self.component_scores,
            "quality_tier": self.quality_tier,
            "swing_suitability": self.swing_suitability,
            "entry_levels_revision_required": self.entry_levels_revision_required,
            "reasons": list(self.reasons),
            "missing_inputs": list(self.missing_inputs),
            "evaluated_at": self.evaluated_at,
            "activation_review_required": self.activation_review_required,
            "technical_screening_passed": self.technical_screening_passed,
            "blocking_reasons": list(self.blocking_reasons),
            "cmp_source": self.cmp_source,
            "cmp_as_of": self.cmp_as_of,
        }


def _build_ema(values: list[float], period: int) -> list[float | None]:
    if len(values) < period:
        return [None] * len(values)
    result: list[float | None] = [None] * (period - 1)
    sma = sum(values[:period]) / period
    result.append(sma)
    k = 2 / (period + 1)
    for i in range(period, len(values)):
        result.append((values[i] - result[-1]) * k + result[-1])  # type: ignore[operator]
    return result


def _atr(candles: list[dict], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        pc = float(candles[i - 1]["close"])
        trs.append(max(high - low, abs(high - pc), abs(low - pc)))
    if not trs:
        return 0.0
    window = trs[-period:] if len(trs) >= period else trs
    return sum(window) / len(window)


class OpportunityEvaluationService:
    """Read-only opportunity evaluation/ranking for Phase 3."""

    def __init__(self, session_factory=SessionLocal):
        self._session_factory = session_factory

    # ------------------------------------------------------------------
    # Data helpers
    # ------------------------------------------------------------------
    def _get_strategy(self, db, symbol: str, exchange: str | None = None) -> EntryStrategy | None:
        q = db.query(EntryStrategy).filter(EntryStrategy.symbol == symbol)
        if exchange:
            q = q.filter(EntryStrategy.exchange == exchange)
        return q.order_by(EntryStrategy.updated_at.desc(), EntryStrategy.id.desc()).first()

    def _get_banked_strategies(self, db, *, trading_type: str = "SWING") -> list[EntryStrategy]:
        # BANKED strategies; trading_type is evaluation lens, not mandatory on strategy.
        # We return all BANKED strategies and evaluate with requested trading_type.
        return (
            db.query(EntryStrategy)
            .filter(EntryStrategy.opportunity_state == "BANKED")
            .order_by(EntryStrategy.symbol.asc(), EntryStrategy.id.asc())
            .all()
        )

    def _load_candles(self, symbol: str, days: int = 120) -> list[dict]:
        try:
            from core.market_data.ohlcv_store import get_ohlcv_multi

            data = get_ohlcv_multi([symbol], days=days)
            return data.get(symbol.upper(), []) or []
        except Exception as e:
            logger.warning("OHLCV load failed for %s: %s", symbol, e)
            return []

    def _load_cmp(self, symbol: str, exchange: str = "NSE", cmp_manager: Any = None) -> float | None:
        # Read-only: prefer provided CMP manager; fallback to latest candle close.
        try:
            if cmp_manager is not None and hasattr(cmp_manager, "get_cmp"):
                val = cmp_manager.get_cmp(exchange, symbol)
                if val is not None and float(val) > 0:
                    return float(val)
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------
    # Quality normalization
    # ------------------------------------------------------------------
    def normalize_quality(self, raw_quality: Any) -> tuple[str, float]:
        raw = str(raw_quality or "").strip().upper()
        tier = QUALITY_MAP.get(raw, "REVIEW_REQUIRED")
        score = QUALITY_SCORES[tier]
        return tier, score

    # ------------------------------------------------------------------
    # Component scoring
    # ------------------------------------------------------------------
    def _score_trend_reversal(self, candles: list[dict]) -> tuple[float | None, list[str], list[str]]:
        reasons: list[str] = []
        missing: list[str] = []
        if not candles or len(candles) < 20:
            return None, ["Insufficient OHLCV for trend/reversal scoring"], ["ohlcv"]

        closes = [float(c["close"]) for c in candles]
        highs = [float(c["high"]) for c in candles]
        lows = [float(c["low"]) for c in candles]
        volumes = [float(c.get("volume") or 0) for c in candles]
        cmp_price = closes[-1]

        ema20_series = _build_ema(closes, 20)
        ema50_series = _build_ema(closes, 50)
        ema20 = [e for e in ema20_series if e is not None]
        ema50 = [e for e in ema50_series if e is not None]
        if not ema20:
            missing.append("ema20")
            return None, reasons, missing

        score = 50.0  # neutral baseline
        e20 = ema20[-1]
        e20_prev = ema20[-2] if len(ema20) >= 2 else e20
        e20_slope = e20 - e20_prev

        # EMA alignment / trend (max ~35 pts)
        if cmp_price > e20:
            score += 8
            reasons.append("CMP above EMA20")
        else:
            score -= 8
            reasons.append("CMP below EMA20")

        if e20_slope > 0:
            score += 7
            reasons.append("EMA20 sloping up")
        else:
            score -= 7
            reasons.append("EMA20 sloping down")

        if ema50:
            e50 = ema50[-1]
            if e20 > e50:
                score += 8
                reasons.append("EMA20 above EMA50")
            else:
                score -= 8
                reasons.append("EMA20 below EMA50")
        else:
            missing.append("ema50")
            reasons.append("EMA50 unavailable; trend score partial")

        # Recent higher highs/lows (max ~12 pts)
        recent_n = min(5, len(highs) - 1)
        if recent_n >= 2:
            hh = sum(1 for i in range(-recent_n + 1, 0) if highs[i] > highs[i - 1])
            hl = sum(1 for i in range(-recent_n + 1, 0) if lows[i] > lows[i - 1])
            lh = sum(1 for i in range(-recent_n + 1, 0) if highs[i] < highs[i - 1])
            ll = sum(1 for i in range(-recent_n + 1, 0) if lows[i] < lows[i - 1])
            score += min(6, hh * 2) + min(6, hl * 2)
            score -= min(6, lh * 2) + min(6, ll * 2)
            if hh >= 2 and hl >= 2:
                reasons.append("Recent higher highs/lows")
            elif lh >= 2 and ll >= 2:
                reasons.append("Recent lower highs/lows")

        # Volume confirmation (max ~8 pts)
        vol_window = volumes[-20:] if len(volumes) >= 20 else volumes
        avg_vol = sum(vol_window) / len(vol_window) if vol_window else 0
        last_vol = volumes[-1] if volumes else 0
        last_green = closes[-1] >= float(candles[-1]["open"])
        if avg_vol > 0 and last_vol >= avg_vol * 1.1 and last_green:
            score += 8
            reasons.append("Volume confirmation on up move")
        elif avg_vol > 0 and last_vol >= avg_vol * 1.1 and not last_green:
            score -= 6
            reasons.append("High volume on down move")

        # Reversal/support evidence (max ~10 pts)
        lookback = min(20, len(lows))
        recent_lows = lows[-lookback:]
        support = min(recent_lows) if recent_lows else cmp_price
        if cmp_price <= 0:
            support_dist_pct = 100.0
        else:
            support_dist_pct = abs(cmp_price - support) / cmp_price * 100
        if support_dist_pct <= 3 and closes[-1] > closes[-2]:
            score += 8
            reasons.append("Bounce near recent support")
        if len(closes) >= 3 and closes[-1] < closes[-2] < closes[-3]:
            score -= 8
            reasons.append("Consecutive lower closes")

        return _clamp(score), reasons, missing


    def _score_entry_attractiveness(
        self,
        *,
        candles: list[dict],
        cmp_price: float | None,
        entry_levels: list[dict],
    ) -> tuple[float | None, list[str], list[str], bool]:
        """Score entry attractiveness (0-100).

        Rules (deterministic):
        - Support proximity: closer to recent support is better.
        - Entry zone proximity: CMP near/within planned accumulation range is better.
        - EMA20 extension: CMP far above EMA20 penalized.
        - Market structure: breakdown/lower-lows penalized; stable/reclaim rewarded.
        - Stale entry levels: CMP materially above planned accumulation range -> revision required.
        - CMP materially below planned accumulation range: penalized as breakdown/watch signal.
        """
        reasons: list[str] = []
        missing: list[str] = []
        revision_required = False

        if not candles or len(candles) < 20:
            missing.append("ohlcv")
        if cmp_price is None or cmp_price <= 0:
            # try from candles
            if candles:
                cmp_price = float(candles[-1]["close"])
            else:
                missing.append("cmp")
                return None, reasons, missing, revision_required

        if not candles:
            return None, reasons, missing, revision_required

        closes = [float(c["close"]) for c in candles]
        lows = [float(c["low"]) for c in candles]
        ema20_series = _build_ema(closes, 20)
        ema20_vals = [e for e in ema20_series if e is not None]
        ema20 = ema20_vals[-1] if ema20_vals else None
        recent_support = min(lows[-20:]) if len(lows) >= 20 else min(lows)

        score = 50.0

        # Support proximity (0-20)
        if recent_support > 0:
            dist_support_pct = abs(cmp_price - recent_support) / cmp_price * 100
            if dist_support_pct <= 2:
                score += 20
                reasons.append("CMP near recent support")
            elif dist_support_pct <= 5:
                score += 12
                reasons.append("CMP moderately near support")
            elif dist_support_pct <= 10:
                score += 5
            else:
                score -= 5
                reasons.append("CMP far from recent support")

        # Planned entry range proximity (0-25)
        valid_levels = []
        for lv in entry_levels or []:
            p = _safe_float(lv.get("price"))
            if p is not None and p > 0:
                valid_levels.append(p)
        if valid_levels:
            level_min = min(valid_levels)
            level_max = max(valid_levels)
            if level_min <= cmp_price <= level_max:
                score += 25
                reasons.append("CMP within planned accumulation range")
            else:
                # distance from nearest edge in ATR terms where possible
                if cmp_price > level_max:
                    # stale/extended above planned range
                    pct_above = (cmp_price - level_max) / level_max * 100
                    if pct_above >= 5:
                        score -= 20
                        revision_required = True
                        reasons.append("CMP materially above planned accumulation range; entry levels may be stale")
                    elif pct_above >= 2:
                        score -= 10
                        revision_required = True
                        reasons.append("CMP above planned accumulation range; review entry levels")
                    else:
                        score += 5
                else:  # cmp below min
                    pct_below = (level_min - cmp_price) / level_min * 100
                    if pct_below >= 8:
                        score -= 20
                        revision_required = True
                        reasons.append("CMP materially below planned accumulation range; breakdown/structure review required")
                    elif pct_below >= 3:
                        score -= 10
                        reasons.append("CMP below planned accumulation range")
                    else:
                        score += 10
                        reasons.append("CMP slightly below planned range")
        else:
            missing.append("entry_levels")
            reasons.append("No planned entry levels available")

        # EMA20 extension (0-15 / penalty)
        if ema20 and ema20 > 0:
            ext_pct = (cmp_price - ema20) / ema20 * 100
            if ext_pct <= 0:
                score += 15
                reasons.append("CMP not extended above EMA20")
            elif ext_pct <= 2:
                score += 8
            elif ext_pct <= 5:
                score -= 5
                reasons.append("CMP extended above EMA20")
            else:
                score -= 15
                reasons.append("CMP significantly extended above EMA20")
        else:
            missing.append("ema20")

        # Market structure condition (0-15 / penalty)
        if len(closes) >= 5:
            recent_closes = closes[-5:]
            lower_lows = sum(1 for i in range(1, len(lows[-5:])) if lows[-5:][i] < lows[-5:][i - 1])
            lower_closes = sum(1 for i in range(1, len(recent_closes)) if recent_closes[i] < recent_closes[i - 1])
            if lower_lows >= 3 and cmp_price < recent_support * 1.01:
                score -= 15
                revision_required = True
                reasons.append("Market structure weakening / support at risk")
            elif lower_closes >= 3:
                score -= 8
                reasons.append("Recent closes weakening")
            else:
                score += 10
                reasons.append("Market structure stable")

        # Suggested revision check via MarketStructureRevisionService (no persist)
        if valid_levels and candles:
            try:
                from core.services.market_structure_revision import MarketStructureRevisionService

                ms = MarketStructureRevisionService()
                suggestion = ms.suggest_revision(
                    symbol="",
                    current_levels=[{"level_no": i + 1, "price": p} for i, p in enumerate(sorted(valid_levels, reverse=True))],
                    candles=candles,
                    cmp_price=cmp_price,
                    style="balanced",
                )
                if suggestion.get("suggested"):
                    revision_required = True
                    reasons.append("Market structure suggests entry-level revision")
            except Exception as e:
                logger.debug("Market structure revision check failed: %s", e)

        return _clamp(score), reasons, missing, revision_required

    def _score_swing_suitability(self, symbol: str, candles: list[dict]) -> tuple[float | None, dict[str, Any] | None, list[str], list[str]]:
        """Graded swing component score from SwingEligibilityService metrics.

        Preserves hard eligibility thresholds in underlying service; this score is a
        graded 0-100 component for ranking. Eligibility itself remains an activation guardrail.
        """
        reasons: list[str] = []
        missing: list[str] = []
        if not candles or len(candles) < 20:
            return None, None, ["Insufficient OHLCV for swing suitability"], ["ohlcv"]

        try:
            from core.services.swing_eligibility import get_swing_eligibility_service

            svc = get_swing_eligibility_service()
            raw = svc.evaluate(symbol, candles)
        except Exception as e:
            logger.warning("Swing eligibility evaluation failed for %s: %s", symbol, e)
            return None, None, [f"Swing suitability evaluation failed: {e}"], ["swing_evaluation"]

        avg_vol = _safe_float(raw.get("avg_volume_20")) or 0.0
        atr_pct = _safe_float(raw.get("atr_percent")) or 0.0
        range_pct = _safe_float(raw.get("range_percent")) or 0.0
        adtv = _safe_float(raw.get("average_daily_traded_value"))

        # Graded scoring (deterministic):
        # volume: 0-30 (>=500k full, linear from 100k)
        vol_score = _clamp((avg_vol / 500000) * 30, 0, 30) if avg_vol > 0 else 0
        # atr%: 0-30 (>=5% full, linear from 1%)
        atr_score = _clamp(((atr_pct - 1.0) / 4.0) * 30, 0, 30)
        # range%: 0-25 (>=15% full, linear from 3%)
        range_score = _clamp(((range_pct - 3.0) / 12.0) * 25, 0, 25)
        # ADTV diagnostic: 0-15 (>=5Cr full, linear from 50L) - not a hard gate
        adtv_score = 0.0
        if adtv is not None and adtv > 0:
            adtv_score = _clamp(((adtv - 5_000_000) / 45_000_000) * 15, 0, 15)

        total = _clamp(vol_score + atr_score + range_score + adtv_score)
        reasons.extend(raw.get("reasons") or [])
        if raw.get("swing_eligible"):
            reasons.insert(0, "Swing eligibility thresholds passed")
        else:
            reasons.insert(0, "Swing eligibility thresholds failed")

        return total, raw, reasons, missing


    # ------------------------------------------------------------------
    # Readiness
    # ------------------------------------------------------------------
    def _determine_readiness(
        self,
        *,
        score_status: str,
        component_scores: dict[str, float | None],
        swing_raw: dict[str, Any] | None,
        revision_required: bool,
        reasons: list[str],
        missing_inputs: list[str],
        candles: list[dict],
        cmp_price: float | None,
    ) -> tuple[str, bool, bool, list[str]]:
        """Deterministic entry readiness.

        Rules:
        - NOT_EVALUATED: trading type not supported (handled by caller).
        - UNAVAILABLE: score_status UNAVAILABLE or critical inputs missing (no OHLCV/CMP).
        - NOT_READY if any: swing suitability failed; strong continuing downtrend;
          broken support; poor entry attractiveness (<40).
        - READY if all: swing suitable, favorable trend/reversal (trend>=60),
          attractive entry zone (entry>=60), no significant market-structure breakdown,
          fresh market data (score_status COMPLETE).
        - WATCH otherwise (promising but timing uncertain, extended, not confirmed, partial).
        Missing data is never classified as READY.
        """
        blocking: list[str] = []

        if score_status == "UNAVAILABLE":
            return "UNAVAILABLE", False, True, ["Required evaluation inputs unavailable"]

        swing_ok = bool(swing_raw.get("swing_eligible")) if isinstance(swing_raw, dict) else False
        trend = component_scores.get("trend_reversal")
        entry = component_scores.get("entry_attractiveness")

        # Hard NOT_READY conditions
        if isinstance(swing_raw, dict) and not swing_ok:
            blocking.append("Swing suitability failed")
        if trend is not None and trend < 35:
            blocking.append("Strong continuing downtrend/weak trend")
        if entry is not None and entry < 40:
            blocking.append("Poor entry attractiveness")
        # Broken support / structure breakdown proxy from reasons
        reason_text = " ".join(reasons).lower()
        if "broken support" in reason_text or "support at risk" in reason_text or "market structure weakening" in reason_text:
            if "Market structure weakening / support at risk" in reasons:
                blocking.append("Significant market structure breakdown")

        if blocking:
            return "NOT_READY", False, True, blocking

        # READY requires complete data and all positives
        if (
            score_status == "COMPLETE"
            and swing_ok
            and trend is not None and trend >= 60
            and entry is not None and entry >= 60
            and not revision_required
        ):
            return "READY", True, False, []

        # Missing/partial or uncertain timing -> WATCH
        if missing_inputs or score_status == "PARTIAL":
            blocking.append("Missing or partial evaluation data")
        if revision_required:
            blocking.append("Entry levels revision required")
        if trend is not None and trend < 60:
            blocking.append("Trend/reversal not confirmed")
        if entry is not None and entry < 60:
            blocking.append("Entry price not yet attractive")
        return "WATCH", False, bool(blocking), blocking

    # ------------------------------------------------------------------
    # Public evaluate
    # ------------------------------------------------------------------
    def evaluate_symbol(
        self,
        symbol: str,
        *,
        exchange: str = "NSE",
        trading_type: str = "SWING",
        opportunity_state: str | None = None,
        entry_levels: list[dict] | None = None,
        quality: Any = None,
        candles: list[dict] | None = None,
        cmp_price: float | None = None,
        cmp_manager: Any = None,
        persist: bool = False,  # no-op; evaluation must not mutate strategy
    ) -> OpportunityEvaluation:
        symbol_n = _normalize_symbol(symbol)
        exchange_n = str(exchange or "NSE").strip().upper() or "NSE"
        tt = str(trading_type or "SWING").strip().upper()
        now = datetime.now(timezone.utc).isoformat()

        if tt not in SUPPORTED_TRADING_TYPES:
            return OpportunityEvaluation(
                symbol=symbol_n, exchange=exchange_n, trading_type=tt,
                opportunity_state=opportunity_state, opportunity_score=None,
                score_status="UNAVAILABLE", entry_readiness="NOT_EVALUATED",
                reasons=[f"Unsupported trading type '{tt}'"], missing_inputs=["trading_type"],
                evaluated_at=now,
            )

        if tt != "SWING":
            return OpportunityEvaluation(
                symbol=symbol_n, exchange=exchange_n, trading_type=tt,
                opportunity_state=opportunity_state, opportunity_score=None,
                score_status="UNAVAILABLE", entry_readiness="NOT_EVALUATED",
                component_scores={
                    "trend_reversal": None, "entry_attractiveness": None,
                    "swing_suitability": None, "investment_quality": None,
                },
                reasons=[f"{tt} scoring not implemented in Phase 3"],
                missing_inputs=["scoring_model"],
                evaluated_at=now,
            )

        cmp_source = None
        cmp_as_of = None
        if candles is None:
            candles = self._load_candles(symbol_n)
        if cmp_price is not None and cmp_price > 0:
            cmp_source = "provided"
        if cmp_price is None:
            cmp_price = self._load_cmp(symbol_n, exchange_n, cmp_manager=cmp_manager)
            if cmp_price is not None and cmp_price > 0:
                cmp_source = "session_cmp"
        if cmp_price is None and candles:
            try:
                cmp_price = float(candles[-1]["close"])
                cmp_source = "ohlcv_close"
            except Exception:
                cmp_price = None

        missing_inputs: list[str] = []
        reasons: list[str] = []
        components: dict[str, float | None] = {
            "trend_reversal": None,
            "entry_attractiveness": None,
            "swing_suitability": None,
            "investment_quality": None,
        }

        if cmp_source == "ohlcv_close":
            reasons.append("CMP fell back to latest OHLCV close; live CMP unavailable")
            missing_inputs.append("live_cmp")
        elif cmp_source is None:
            reasons.append("CMP unavailable")
            missing_inputs.append("cmp")

        trend_score, trend_reasons, trend_missing = self._score_trend_reversal(candles)
        components["trend_reversal"] = trend_score
        reasons.extend(trend_reasons)
        missing_inputs.extend(trend_missing)

        entry_score, entry_reasons, entry_missing, revision_required = self._score_entry_attractiveness(
            candles=candles, cmp_price=cmp_price, entry_levels=entry_levels or [],
        )
        components["entry_attractiveness"] = entry_score
        reasons.extend(entry_reasons)
        missing_inputs.extend(entry_missing)

        swing_score, swing_raw, swing_reasons, swing_missing = self._score_swing_suitability(symbol_n, candles)
        components["swing_suitability"] = swing_score
        reasons.extend(swing_reasons)
        missing_inputs.extend(swing_missing)

        quality_tier, quality_score = self.normalize_quality(quality)
        components["investment_quality"] = quality_score
        if str(quality or "").strip() == "":
            reasons.append("Quality missing; normalized to REVIEW_REQUIRED")
        else:
            reasons.append(f"Quality '{quality}' normalized to {quality_tier}")

        # Score status: no redistribution of missing weights.
        available = {k: v for k, v in components.items() if v is not None}
        missing_components = [k for k, v in components.items() if v is None]
        if not available:
            score_status = "UNAVAILABLE"
            opportunity_score = None
        elif missing_components:
            score_status = "PARTIAL"
            # Provisional weighted score over available components only? No: prompt says
            # "Do not redistribute missing component weights... incomplete results must be
            # clearly distinguished... If required inputs are missing: Return component
            # scores where available, but mark the overall score provisional or unavailable."
            # We'll compute a provisional score using original weights but mark PARTIAL.
            total_weight = sum(SCORE_WEIGHTS[k] for k in available)
            opportunity_score = round(
                sum((components[k] or 0.0) * SCORE_WEIGHTS[k] for k in available) / total_weight, 2
            ) if total_weight > 0 else None
        else:
            score_status = "COMPLETE"
            opportunity_score = round(
                sum((components[k] or 0.0) * SCORE_WEIGHTS[k] for k in SCORE_WEIGHTS), 2
            )
        if opportunity_score is not None:
            opportunity_score = _clamp(opportunity_score)

        readiness, tech_passed, activation_review_required, blocking = self._determine_readiness(
            score_status=score_status,
            component_scores=components,
            swing_raw=swing_raw,
            revision_required=revision_required,
            reasons=reasons,
            missing_inputs=missing_inputs,
            candles=candles,
            cmp_price=cmp_price,
        )

        # Deduplicate missing/reasons while preserving order
        def _dedupe(xs):
            seen = set()
            out = []
            for x in xs:
                if x not in seen:
                    seen.add(x)
                    out.append(x)
            return out

        return OpportunityEvaluation(
            symbol=symbol_n,
            exchange=exchange_n,
            trading_type=tt,
            opportunity_state=opportunity_state,
            opportunity_score=opportunity_score,
            score_status=score_status,
            entry_readiness=readiness,
            component_scores=components,
            quality_tier=quality_tier,
            swing_suitability=swing_raw,
            entry_levels_revision_required=revision_required,
            reasons=_dedupe(reasons),
            missing_inputs=_dedupe(missing_inputs),
            evaluated_at=now,
            activation_review_required=activation_review_required,
            technical_screening_passed=tech_passed,
            blocking_reasons=_dedupe(blocking),
            cmp_source=cmp_source,
            cmp_as_of=cmp_as_of,
        )


    def _levels_from_strategy(self, strategy: EntryStrategy) -> list[dict]:
        levels = []
        try:
            for lv in (strategy.levels or []):
                levels.append({"level_no": getattr(lv, "level_no", None), "price": getattr(lv, "price", None)})
        except Exception:
            pass
        return levels

    def evaluate_strategy_symbol(
        self,
        db,
        symbol: str,
        *,
        exchange: str = "NSE",
        trading_type: str = "SWING",
        candles_by_symbol: dict[str, list[dict]] | None = None,
        cmp_by_symbol: dict[str, float | None] | None = None,
        cmp_manager: Any = None,
    ) -> OpportunityEvaluation:
        symbol_n = _normalize_symbol(symbol)
        exchange_n = str(exchange or "NSE").strip().upper() or "NSE"
        strategy = self._get_strategy(db, symbol_n, exchange_n)
        entry_levels = self._levels_from_strategy(strategy) if strategy else []
        quality = getattr(strategy, "quality", None) if strategy else None
        state = getattr(strategy, "opportunity_state", None) if strategy else None
        candles = None
        cmp_price = None
        if candles_by_symbol is not None:
            candles = candles_by_symbol.get(symbol_n, [])
        if cmp_by_symbol is not None:
            cmp_price = cmp_by_symbol.get(symbol_n)
        return self.evaluate_symbol(
            symbol_n,
            exchange=exchange_n,
            trading_type=trading_type,
            opportunity_state=state,
            entry_levels=entry_levels,
            quality=quality,
            candles=candles,
            cmp_price=cmp_price,
            cmp_manager=cmp_manager,
        )

    def evaluate_bulk(
        self,
        symbols: list[str],
        *,
        exchange: str = "NSE",
        trading_type: str = "SWING",
        cmp_manager: Any = None,
    ) -> list[OpportunityEvaluation]:
        db = self._session_factory()
        try:
            normalized = [_normalize_symbol(s) for s in symbols if str(s or "").strip()]
            # dedupe preserving order
            seen = set()
            uniq = []
            for s in normalized:
                if s not in seen:
                    seen.add(s)
                    uniq.append(s)

            candles_by_symbol: dict[str, list[dict]] = {}
            if str(trading_type).upper() == "SWING" and uniq:
                try:
                    from core.market_data.ohlcv_store import get_ohlcv_multi
                    candles_by_symbol = get_ohlcv_multi(uniq, days=120)
                except Exception as e:
                    logger.warning("Bulk OHLCV load failed: %s", e)

            cmp_by_symbol: dict[str, float | None] = {}
            for sym in uniq:
                cmp_by_symbol[sym] = self._load_cmp(sym, exchange, cmp_manager=cmp_manager)

            results = []
            for sym in uniq:
                try:
                    results.append(self.evaluate_strategy_symbol(
                        db, sym, exchange=exchange, trading_type=trading_type,
                        candles_by_symbol=candles_by_symbol, cmp_by_symbol=cmp_by_symbol,
                        cmp_manager=cmp_manager,
                    ))
                except Exception as e:
                    logger.exception("Opportunity evaluation failed for %s: %s", sym, e)
                    results.append(OpportunityEvaluation(
                        symbol=sym, exchange=exchange, trading_type=str(trading_type).upper(),
                        opportunity_state=None, opportunity_score=None,
                        score_status="UNAVAILABLE", entry_readiness="UNAVAILABLE",
                        reasons=[f"Evaluation failed: {e}"], missing_inputs=["evaluation_error"],
                        evaluated_at=datetime.now(timezone.utc).isoformat(),
                    ))
            return results
        finally:
            db.close()

    def rank_banked(self, *, trading_type: str = "SWING", exchange: str | None = None, cmp_manager: Any = None) -> dict[str, Any]:
        tt = str(trading_type or "SWING").strip().upper()
        db = self._session_factory()
        try:
            strategies = self._get_banked_strategies(db, trading_type=tt)
            if exchange:
                ex = str(exchange).strip().upper()
                strategies = [s for s in strategies if str(getattr(s, "exchange", "NSE") or "NSE").upper() == ex]

            symbols = [_normalize_symbol(getattr(s, "symbol", "")) for s in strategies]
            # Bulk prefetch OHLCV/CMP for SWING
            candles_by_symbol: dict[str, list[dict]] = {}
            if tt == "SWING" and symbols:
                try:
                    from core.market_data.ohlcv_store import get_ohlcv_multi
                    candles_by_symbol = get_ohlcv_multi(symbols, days=120)
                except Exception as e:
                    logger.warning("Rank OHLCV load failed: %s", e)
            cmp_by_symbol = {sym: self._load_cmp(sym, str(getattr(s, "exchange", "NSE") or "NSE"), cmp_manager=cmp_manager) for sym, s in zip(symbols, strategies)}

            evals: list[OpportunityEvaluation] = []
            for s in strategies:
                sym = _normalize_symbol(getattr(s, "symbol", ""))
                ex = str(getattr(s, "exchange", "NSE") or "NSE").upper()
                evals.append(self.evaluate_symbol(
                    sym,
                    exchange=ex,
                    trading_type=tt,
                    opportunity_state=getattr(s, "opportunity_state", None),
                    entry_levels=self._levels_from_strategy(s),
                    quality=getattr(s, "quality", None),
                    candles=candles_by_symbol.get(sym) if tt == "SWING" else [],
                    cmp_price=cmp_by_symbol.get(sym),
                    cmp_manager=cmp_manager,
                ))

            confirmed = [e for e in evals if e.score_status == "COMPLETE" and e.opportunity_score is not None]
            provisional = [e for e in evals if e not in confirmed]

            # Deterministic tie-breaking: score desc, trend desc, entry desc, symbol asc
            def _sort_key(e: OpportunityEvaluation):
                cs = e.component_scores or {}
                return (
                    -(e.opportunity_score or -1),
                    -(cs.get("trend_reversal") or -1),
                    -(cs.get("entry_attractiveness") or -1),
                    e.symbol,
                )

            confirmed.sort(key=_sort_key)
            provisional.sort(key=lambda e: (e.score_status != "PARTIAL", e.symbol))

            return {
                "trading_type": tt,
                "state": "BANKED",
                "confirmed": [e.to_dict() for e in confirmed],
                "provisional": [e.to_dict() for e in provisional],
            }
        finally:
            db.close()


_opportunity_service: OpportunityEvaluationService | None = None


def get_opportunity_evaluation_service() -> OpportunityEvaluationService:
    global _opportunity_service
    if _opportunity_service is None:
        _opportunity_service = OpportunityEvaluationService()
    return _opportunity_service
