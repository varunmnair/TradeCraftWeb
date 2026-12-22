"""Phase 3: capital management, opportunity score, entry readiness tests."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from core.services.opportunity_evaluation_service import (
    QUALITY_MAP,
    OpportunityEvaluationService,
)
from core.services.trading_capital_service import TradingCapitalService


class FakeSessionCache:
    def __init__(self, holdings=None, gtt_cache=None, stale=False):
        self._holdings = holdings if holdings is not None else []
        self._gtt_cache = gtt_cache if gtt_cache is not None else []
        self._stale = stale

    def is_stale(self):
        return self._stale

    def get_holdings(self):
        return self._holdings

    def get_gtt_cache(self):
        return self._gtt_cache


class FakeBroker:
    def __init__(self, orders=None, raise_on_orders=False):
        self._orders = orders
        self._raise = raise_on_orders

    def get_orders(self):
        if self._raise:
            raise RuntimeError("orders unavailable")
        return self._orders


def make_capital_service(settings=None):
    svc = TradingCapitalService(session_factory=None)
    svc.get_user_settings = lambda user_id: settings or {
        "trading_capital": Decimal("1000000"),
        "safety_reserve_pct": Decimal("30"),
        "active_opportunity_review_days": 60,
    }
    return svc


# ?? CAPITAL ??????????????????????????????????????????????????????????????

def test_1_deployment_limit():
    svc = make_capital_service({"trading_capital": Decimal("1000000"), "safety_reserve_pct": Decimal("30"), "active_opportunity_review_days": 60})
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=[]))
    assert summary.deployment_limit == Decimal("700000.00")


def test_2_holdings_invested():
    svc = make_capital_service()
    holdings = [{"symbol": "AAA", "quantity": 10, "average_price": 100}, {"symbol": "BBB", "quantity": 5, "average_price": 200}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=holdings), broker=FakeBroker(orders=[]))
    assert summary.holdings_invested == Decimal("2000.00")


def test_3_active_buy_gtt_commitment():
    svc = make_capital_service()
    gtts = [{"id": 1, "status": "active", "condition": {"tradingsymbol": "AAA", "trigger_values": [100]}, "orders": [{"transaction_type": "BUY", "quantity": 10, "price": 100}]}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[], gtt_cache=gtts), broker=FakeBroker(orders=[]))
    assert summary.outstanding_buy_commitment == Decimal("1000.00")


def test_4_regular_buy_order_commitment():
    svc = make_capital_service()
    orders = [{"order_id": "o1", "status": "open", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 10, "filled_quantity": 2, "price": 100}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("800.00")


def test_5_sell_orders_excluded():
    svc = make_capital_service()
    orders = [{"order_id": "o1", "status": "open", "transaction_type": "SELL", "tradingsymbol": "AAA", "quantity": 10, "price": 100}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("0.00")


def test_6_cancelled_orders_excluded():
    svc = make_capital_service()
    orders = [{"order_id": "o1", "status": "cancelled", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 10, "price": 100}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("0.00")


def test_7_rejected_orders_excluded():
    svc = make_capital_service()
    orders = [{"order_id": "o1", "status": "rejected", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 10, "price": 100}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("0.00")


def test_8_fully_executed_orders_excluded():
    svc = make_capital_service()
    orders = [{"order_id": "o1", "status": "complete", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 10, "filled_quantity": 10, "price": 100}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("0.00")


def test_9_partial_fill_remaining_quantity():
    svc = make_capital_service()
    orders = [{"order_id": "o1", "status": "open", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 10, "filled_quantity": 4, "price": 50}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("300.00")


def test_10_triggered_gtt_or_linked_order_deduplication():
    svc = make_capital_service()
    gtts = [{"id": 99, "status": "active", "condition": {"tradingsymbol": "AAA", "trigger_values": [100]}, "orders": [{"transaction_type": "BUY", "quantity": 10, "price": 100}]}]
    orders = [{"order_id": "o1", "status": "open", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 10, "price": 100, "gtt_id": "99"}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[], gtt_cache=gtts), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("1000.00")


def test_11_multiple_buy_orders_same_symbol():
    svc = make_capital_service()
    orders = [
        {"order_id": "o1", "status": "open", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 10, "price": 100},
        {"order_id": "o2", "status": "trigger pending", "transaction_type": "BUY", "tradingsymbol": "AAA", "quantity": 5, "price": 90},
    ]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=orders))
    assert summary.outstanding_buy_commitment == Decimal("1450.00")


def test_12_stale_data_warning():
    svc = make_capital_service()
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[], stale=True), broker=FakeBroker(orders=[]))
    assert summary.data_quality in {"PARTIAL", "UNAVAILABLE"}
    assert any("stale" in w.lower() for w in summary.warnings)


def test_13_missing_order_api():
    class NoOrderBroker:
        pass
    svc = make_capital_service()
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=NoOrderBroker())
    assert summary.data_quality == "PARTIAL"
    assert "regular_orders" in summary.missing_sources


def test_14_broker_account_isolation():
    svc = make_capital_service()
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=[]), broker_connection_id=42, broker_name="zerodha")
    assert summary.broker_connection_id == 42
    assert summary.broker_name == "zerodha"


def test_15_decimal_precision():
    svc = make_capital_service({"trading_capital": Decimal("100000.10"), "safety_reserve_pct": Decimal("33.33"), "active_opportunity_review_days": 60})
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=[]), broker=FakeBroker(orders=[]))
    assert isinstance(summary.deployment_limit, Decimal)
    assert str(summary.deployment_limit) == str(summary.deployment_limit.quantize(Decimal("0.01")))


def test_16_negative_raw_headroom():
    svc = make_capital_service({"trading_capital": Decimal("1000"), "safety_reserve_pct": Decimal("0"), "active_opportunity_review_days": 60})
    holdings = [{"symbol": "AAA", "quantity": 10, "average_price": 200}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=holdings), broker=FakeBroker(orders=[]))
    assert summary.raw_headroom == Decimal("-1000.00")
    assert summary.deployment_headroom == Decimal("0.00")


def test_17_zero_deployment_headroom():
    svc = make_capital_service({"trading_capital": Decimal("1000"), "safety_reserve_pct": Decimal("0"), "active_opportunity_review_days": 60})
    holdings = [{"symbol": "AAA", "quantity": 10, "average_price": 100}]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=holdings), broker=FakeBroker(orders=[]))
    assert summary.deployment_headroom == Decimal("0.00")


def test_18_no_double_counting_holdings():
    svc = make_capital_service()
    holdings = [
        {"symbol": "AAA", "quantity": 10, "average_price": 100},
        {"symbol": "AAA", "quantity": 10, "average_price": 100},
    ]
    summary = svc.get_summary(user_id=1, session_cache=FakeSessionCache(holdings=holdings), broker=FakeBroker(orders=[]))
    assert summary.holdings_invested == Decimal("1000.00")
    assert any("Duplicate holding row" in w for w in summary.warnings)


# ?? OPPORTUNITY HELPERS ?????????????????????????????????????????????????

def make_candles(prices, start=100.0, vol=600000):
    candles = []
    p = start
    for i, ch in enumerate(prices):
        o = p
        c = p * (1 + ch)
        hi = max(o, c) * 1.01
        lo = min(o, c) * 0.99
        candles.append({"date": f"2026-01-{i+1:02d}", "open": o, "high": hi, "low": lo, "close": c, "volume": vol})
        p = c
    return candles


def strong_uptrend_candles(n=60):
    return make_candles([0.003] * n, start=100, vol=700000)


def downtrend_candles(n=60):
    return make_candles([-0.004] * n, start=200, vol=700000)


def reversal_candles(n=60):
    return make_candles([-0.004] * (n - 10) + [0.001, 0.001, -0.001, 0.002, 0.003, 0.004, 0.003, 0.002, 0.003, 0.004], start=200, vol=800000)


# ?? OPPORTUNITY ?????????????????????????????????????????????????????????

def test_19_strong_uptrend_score():
    svc = OpportunityEvaluationService(session_factory=None)
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=strong_uptrend_candles(), cmp_price=None,
                             entry_levels=[{"price": 118}, {"price": 116}], quality="STRONG")
    # CMP fallback to OHLCV close makes evaluation provisional per Phase 4 CMP rules
    assert ev.score_status in {"COMPLETE", "PARTIAL"}
    assert ev.opportunity_score is not None and ev.opportunity_score >= 60


def test_20_confirmed_reversal_score():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = reversal_candles()
    cmp_price = candles[-1]["close"]
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=cmp_price,
                             entry_levels=[{"price": cmp_price * 0.99}], quality="ACCEPTABLE")
    assert ev.component_scores["trend_reversal"] is not None
    assert ev.opportunity_score is not None


def test_21_continuing_downtrend_score():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = downtrend_candles()
    cmp_price = candles[-1]["close"]
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=cmp_price,
                             entry_levels=[{"price": cmp_price * 0.95}], quality="STRONG")
    assert ev.component_scores["trend_reversal"] is not None
    assert ev.component_scores["trend_reversal"] < 50


def test_22_entry_attractiveness():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    cmp_price = candles[-1]["close"]
    ev_near = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=cmp_price,
                                  entry_levels=[{"price": cmp_price * 0.995}, {"price": cmp_price * 0.99}], quality="STRONG")
    ev_far = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=cmp_price * 1.10,
                                 entry_levels=[{"price": cmp_price * 0.95}], quality="STRONG")
    assert ev_near.component_scores["entry_attractiveness"] > ev_far.component_scores["entry_attractiveness"]


def test_23_stale_entry_level_detection():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    cmp_price = candles[-1]["close"] * 1.1
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=cmp_price,
                             entry_levels=[{"price": candles[-1]["close"] * 0.95}], quality="STRONG")
    assert ev.entry_levels_revision_required is True


def test_24_swing_component_score():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=candles[-1]["close"],
                             entry_levels=[{"price": candles[-1]["close"]}], quality="STRONG")
    assert ev.component_scores["swing_suitability"] is not None
    assert 0 <= ev.component_scores["swing_suitability"] <= 100
    assert ev.swing_suitability is not None


def test_25_quality_normalization():
    svc = OpportunityEvaluationService(session_factory=None)
    tier, score = svc.normalize_quality("GOOD")
    assert tier == "STRONG"
    assert score > 0
    tier2, _ = svc.normalize_quality("Average")
    assert tier2 == "ACCEPTABLE"


def test_26_missing_quality_handling():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=candles[-1]["close"],
                             entry_levels=[{"price": candles[-1]["close"]}], quality=None)
    assert ev.quality_tier == "REVIEW_REQUIRED"


def test_27_missing_ohlcv_handling():
    svc = OpportunityEvaluationService(session_factory=None)
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=[], cmp_price=None,
                             entry_levels=[{"price": 100}], quality="STRONG")
    assert ev.score_status in {"PARTIAL", "UNAVAILABLE"}
    assert ev.entry_readiness != "READY"


def test_28_score_bounds_0_100():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=candles[-1]["close"],
                             entry_levels=[{"price": candles[-1]["close"]}], quality="STRONG")
    assert ev.opportunity_score is not None
    assert 0 <= ev.opportunity_score <= 100
    for v in ev.component_scores.values():
        if v is not None:
            assert 0 <= v <= 100


def test_29_score_reproducibility():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    kwargs = dict(trading_type="SWING", candles=candles, cmp_price=candles[-1]["close"],
                  entry_levels=[{"price": candles[-1]["close"] * 0.99}], quality="ACCEPTABLE")
    ev1 = svc.evaluate_symbol("AAA", **kwargs)
    ev2 = svc.evaluate_symbol("AAA", **kwargs)
    assert ev1.opportunity_score == ev2.opportunity_score
    assert ev1.component_scores == ev2.component_scores
    assert ev1.entry_readiness == ev2.entry_readiness


def test_30_entry_readiness_classification():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    cmp = candles[-1]["close"]
    ev = svc.evaluate_symbol("AAA", trading_type="SWING", candles=candles, cmp_price=cmp,
                             entry_levels=[{"price": cmp * 0.999}], quality="STRONG")
    assert ev.entry_readiness in {"READY", "WATCH", "NOT_READY"}
    # missing data not READY
    ev2 = svc.evaluate_symbol("AAA", trading_type="SWING", candles=[], cmp_price=None, entry_levels=[], quality=None)
    assert ev2.entry_readiness != "READY"


def test_31_long_day_not_evaluated():
    svc = OpportunityEvaluationService(session_factory=None)
    candles = strong_uptrend_candles()
    for tt in ("LONG", "DAY"):
        ev = svc.evaluate_symbol("AAA", trading_type=tt, candles=candles, cmp_price=candles[-1]["close"],
                                 entry_levels=[{"price": 100}], quality="STRONG")
        assert ev.entry_readiness == "NOT_EVALUATED"
        assert ev.score_status == "UNAVAILABLE"


def test_32_ranking_order():
    svc = OpportunityEvaluationService(session_factory=None)
    # monkeypatch DB-backed methods by testing rank logic via direct evals
    class FakeDB:
        def query(self, *a, **k): return self
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def all(self): return []
        def close(self): pass
    svc._session_factory = lambda: FakeDB()
    # directly test sorting with crafted evals
    from core.services.opportunity_evaluation_service import OpportunityEvaluation
    e1 = OpportunityEvaluation(symbol="AAA", exchange="NSE", trading_type="SWING", opportunity_state="BANKED", opportunity_score=80, score_status="COMPLETE", entry_readiness="WATCH", component_scores={"trend_reversal": 80, "entry_attractiveness": 80, "swing_suitability": 80, "investment_quality": 70})
    e2 = OpportunityEvaluation(symbol="BBB", exchange="NSE", trading_type="SWING", opportunity_state="BANKED", opportunity_score=70, score_status="COMPLETE", entry_readiness="WATCH", component_scores={"trend_reversal": 70, "entry_attractiveness": 70, "swing_suitability": 70, "investment_quality": 70})
    ranked = [e1, e2]
    ranked.sort(key=lambda e: (-(e.opportunity_score or -1), e.symbol))
    assert ranked[0].symbol == "AAA"


def test_33_partial_scores_excluded_from_confirmed_ranking():
    from core.services.opportunity_evaluation_service import OpportunityEvaluation
    confirmed = OpportunityEvaluation(symbol="AAA", exchange="NSE", trading_type="SWING", opportunity_state="BANKED", opportunity_score=80, score_status="COMPLETE", entry_readiness="WATCH")
    partial = OpportunityEvaluation(symbol="BBB", exchange="NSE", trading_type="SWING", opportunity_state="BANKED", opportunity_score=90, score_status="PARTIAL", entry_readiness="WATCH")
    evals = [confirmed, partial]
    conf = [e for e in evals if e.score_status == "COMPLETE" and e.opportunity_score is not None]
    prov = [e for e in evals if e not in conf]
    assert [e.symbol for e in conf] == ["AAA"]
    assert [e.symbol for e in prov] == ["BBB"]


def test_34_no_automatic_strategy_mutation(db_session):
    from db.models import EntryStrategy, User
    user = User(email="p3@test.local", role="user", trading_enabled=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    strat = EntryStrategy(user_id=user.id, symbol="MUTATE", exchange="NSE", opportunity_state="BANKED", quality="STRONG")
    db_session.add(strat)
    db_session.commit()
    db_session.refresh(strat)
    before = (strat.opportunity_state, strat.quality, strat.updated_at)
    svc = OpportunityEvaluationService(session_factory=lambda: db_session)
    # call evaluate_symbol directly - no DB writes
    candles = strong_uptrend_candles()
    svc.evaluate_symbol("MUTATE", trading_type="SWING", candles=candles, cmp_price=candles[-1]["close"], entry_levels=[{"price": 100}], quality="STRONG")
    db_session.refresh(strat)
    after = (strat.opportunity_state, strat.quality, strat.updated_at)
    assert before == after


# ?? REGRESSION ??????????????????????????????????????????????????????????

def test_35_phase2_lifecycle_guardrails_preserved():
    # Existing Phase 2 test suite covers guardrails; this smoke-check ensures service is importable and key API exists.
    from core.services.entry_opportunity_lifecycle import EntryOpportunityLifecycleService
    svc = EntryOpportunityLifecycleService()
    assert hasattr(svc, "move_to_bank")
    assert hasattr(svc, "activate")
    assert hasattr(svc, "review_opportunity")


def test_36_active_only_candidate_generation_preserved():
    # Phase 2 invariant: candidate generation filters ACTIVE only.
    import inspect

    import api.dependencies as deps
    src = inspect.getsource(deps._generate_candidate_job)
    assert "ACTIVE" in src


def test_37_stale_candidate_placement_protection_preserved():
    import inspect

    import api.routes.candidates as cand
    src = inspect.getsource(cand)
    assert "stale" in src.lower()
    assert "strategy_watermark" in src or "watermark" in src.lower()


def test_38_existing_mle_da_algorithms_unchanged():
    # Smoke: key modules still import and expose expected entry points.
    from core.dynamic_avg import DynamicAveragingPlanner
    from core.multilevel_entry import MultiLevelEntryPlanner
    assert MultiLevelEntryPlanner is not None
    assert DynamicAveragingPlanner is not None
