"""Orchestration and API tests for Phase 1 Swing Exit Candidates."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from api.dependencies import (
    JOB_EXIT_CANDIDATE_GENERATE,
    _job_runner,
    get_current_user,
    get_job_runner,
    get_session_registry,
)
from core.auth.context import UserContext
from core.exit_candidates import (
    ExitAction,
    ExitReasonCode,
    ExitStrategy,
    ExitTradingType,
    ExitTrend,
    result_to_dict,
)
from core.exit_config import ExitConfig
from core.services.exit_candidate_service import (
    BrokerScopeMismatchError,
    ExitCandidateService,
)


def _candles(closes: list[float]) -> list[dict]:
    start = date(2025, 1, 1)
    return [
        {
            "trade_date": start + timedelta(days=index),
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 100_000,
        }
        for index, close in enumerate(closes)
    ]


def _strong_candles():
    return _candles([100 + index * 0.8 for index in range(60)])


def _weakening_candles():
    closes = [100 + index * 0.7 for index in range(45)]
    closes += [closes[-1] - step * 0.8 for step in range(1, 16)]
    return _candles(closes)


class FakeCmpManager:
    def __init__(self, cmps=None):
        self.cmps = cmps or {}

    def get_cmp(self, exchange, symbol):
        return self.cmps.get(symbol)


class FakeCache:
    def __init__(
        self,
        holdings,
        *,
        cmps=None,
        entry_levels=None,
        raise_on_holdings=False,
        raise_on_levels=False,
    ):
        self._holdings = holdings
        self._cmps = cmps or {}
        self._entry_levels = entry_levels or []
        self._raise_on_holdings = raise_on_holdings
        self._raise_on_levels = raise_on_levels

    def get_holdings(self):
        if self._raise_on_holdings:
            raise RuntimeError("holdings unavailable")
        return self._holdings

    def get_cmp_manager(self):
        return FakeCmpManager(self._cmps)

    def get_entry_levels(self):
        if self._raise_on_levels:
            raise RuntimeError("entry levels unavailable")
        return self._entry_levels


class FakeBroker:
    def __init__(self, *, gtts=None, orders=None, order_error=None):
        self._gtts = gtts or []
        self._orders = orders or []
        self._order_error = order_error
        self.gtt_calls = 0
        self.order_calls = 0
        self.write_calls: list[str] = []

    def get_gtt_orders(self):
        self.gtt_calls += 1
        return self._gtts

    def get_orders(self):
        self.order_calls += 1
        if self._order_error:
            raise RuntimeError(self._order_error)
        return self._orders

    def place_order(self, *args, **kwargs):
        self.write_calls.append("place_order")
        raise AssertionError("exit evaluation must never place orders")

    def place_gtt(self, *args, **kwargs):
        self.write_calls.append("place_gtt")
        raise AssertionError("exit evaluation must never place GTTs")

    def modify_gtt(self, *args, **kwargs):
        self.write_calls.append("modify_gtt")
        raise AssertionError("exit evaluation must never modify GTTs")

    def cancel_gtt(self, *args, **kwargs):
        self.write_calls.append("cancel_gtt")
        raise AssertionError("exit evaluation must never cancel GTTs")


class FakeContext:
    def __init__(
        self,
        *,
        holdings,
        broker=None,
        broker_name="zerodha",
        broker_user_id="ACC1",
        user_record_id=7,
        connection_id=11,
        cmps=None,
        entry_levels=None,
        raise_on_holdings=False,
        raise_on_levels=False,
    ):
        self.session_id = "SESSION_1"
        self.broker_name = broker_name
        self.broker_user_id = broker_user_id
        self.user_record_id = user_record_id
        self.trading_broker_connection_id = connection_id
        self.broker = broker or FakeBroker()
        self.session_cache = FakeCache(
            holdings,
            cmps=cmps,
            entry_levels=entry_levels,
            raise_on_holdings=raise_on_holdings,
            raise_on_levels=raise_on_levels,
        )


class FakeDb:
    def close(self):
        pass


def _holding(**overrides):
    values = {
        "tradingsymbol": "INFY",
        "exchange": "NSE",
        "quantity": 100,
        "t1_quantity": 0,
        "average_price": 100.0,
        "last_price": 110.0,
    }
    values.update(overrides)
    return values


def _trade(days_ago: int, *, side="BUY", quantity=100, price=100.0):
    return {
        "symbol": "INFY",
        "side": side,
        "quantity": quantity,
        "price": price,
        "trade_date": (date.today() - timedelta(days=days_ago)).isoformat(),
    }


def _service(*, trades=None, candles=None):
    return ExitCandidateService(
        config=ExitConfig(),
        session_factory=lambda: FakeDb(),
        trade_loader=lambda db, **kwargs: trades or [],
        ohlcv_loader=lambda symbols, days=None: {
            symbol: (candles or _strong_candles()) for symbol in symbols
        },
    )


def test_long_trading_type_returns_not_evaluated_without_broker_reads():
    broker = FakeBroker()
    context = FakeContext(holdings=[_holding()], broker=broker)

    result = _service().generate(context=context, trading_type=ExitTradingType.LONG)

    assert result.status == "NOT_EVALUATED"
    assert result.trading_type == ExitTradingType.LONG
    assert result.candidates == []
    assert broker.gtt_calls == 0
    assert broker.order_calls == 0


def test_day_trading_type_returns_not_evaluated_without_placeholder_candidates():
    result = _service().generate(
        context=FakeContext(holdings=[_holding()]),
        trading_type="DAY",
    )

    assert result.status == "NOT_EVALUATED"
    assert result.candidates == []
    assert "not implemented" in (result.message or "").lower()


def test_swing_generation_returns_explainable_candidate_without_writes():
    broker = FakeBroker()
    context = FakeContext(
        holdings=[_holding()],
        broker=broker,
        entry_levels=[{"symbol": "INFY", "Allocated": 20_000.0}],
    )

    result = _service(trades=[_trade(20)]).generate(
        context=context, trading_type=ExitTradingType.SWING
    )

    assert result.status == "SUCCESS"
    assert result.trading_type == ExitTradingType.SWING
    assert result.broker_connection_id == 11
    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.symbol == "INFY"
    assert candidate.holding_age_days == 20
    assert candidate.allocation_utilization_pct == 50.0
    assert candidate.reasons
    assert result.summary.total == 1
    assert broker.write_calls == []


def test_no_holdings_returns_success_with_no_candidates():
    result = _service().generate(context=FakeContext(holdings=[]), trading_type="SWING")

    assert result.status == "SUCCESS"
    assert result.candidates == []
    assert result.summary.total == 0


def test_holdings_failure_is_reported_without_candidates():
    result = _service().generate(
        context=FakeContext(holdings=[], raise_on_holdings=True),
        trading_type="SWING",
    )

    assert result.candidates == []
    assert result.data_quality.value == "UNAVAILABLE"
    assert "could not be loaded" in (result.message or "").lower()


def test_service_rejects_cross_connection_scope():
    context = FakeContext(holdings=[_holding()], connection_id=11)

    with pytest.raises(BrokerScopeMismatchError):
        _service().generate(
            context=context,
            trading_type="SWING",
            broker_connection_id=99,
        )


def test_request_connection_defaults_to_session_connection():
    result = _service().generate(
        context=FakeContext(holdings=[_holding()], connection_id=11),
        trading_type="SWING",
    )

    assert result.broker_connection_id == 11


def test_thesis_break_from_entry_strategy_is_applied():
    context = FakeContext(
        holdings=[_holding(last_price=110.0)],
        entry_levels=[{"symbol": "INFY", "Allocated": 20_000.0, "thesis_break_price": 111.0}],
    )

    result = _service(trades=[_trade(20)]).generate(context=context, trading_type="SWING")

    candidate = result.candidates[0]
    assert candidate.exit_action == ExitAction.FULL
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_PROTECTION
    assert ExitReasonCode.THESIS_BREAK.value in candidate.supporting_metrics["reason_codes"]


def test_da_history_drives_capital_recovery_for_weakening_trend():
    context = FakeContext(
        holdings=[_holding(last_price=99.0, average_price=100.0)],
        entry_levels=[],
    )
    trades = [
        _trade(40, quantity=50),
        _trade(30, quantity=50),
    ]

    result = _service(trades=trades, candles=_weakening_candles()).generate(
        context=context, trading_type="SWING"
    )

    candidate = result.candidates[0]
    assert candidate.exit_action == ExitAction.PARTIAL
    assert candidate.exit_strategy == ExitStrategy.CAPITAL_RECOVERY
    assert ExitReasonCode.DA_RECOVERY_ELIGIBLE.value in candidate.supporting_metrics["reason_codes"]
    assert candidate.suggested_sell_quantity == 50


def test_unavailable_order_state_makes_thesis_break_non_selectable():
    context = FakeContext(
        holdings=[_holding(last_price=110.0)],
        broker=FakeBroker(order_error="order book unavailable"),
        entry_levels=[{"symbol": "INFY", "Allocated": 20_000.0, "thesis_break_price": 111.0}],
    )

    result = _service(trades=[_trade(20)]).generate(context=context, trading_type="SWING")

    candidate = result.candidates[0]
    assert candidate.exit_action == ExitAction.REVIEW
    assert candidate.is_selectable is False
    assert (
        ExitReasonCode.SELL_ORDER_STATE_UNAVAILABLE.value
        in candidate.supporting_metrics["reason_codes"]
    )


def test_trade_quantity_mismatch_marks_age_unavailable():
    context = FakeContext(holdings=[_holding(quantity=100)])

    result = _service(trades=[_trade(20, quantity=50)]).generate(
        context=context, trading_type="SWING"
    )

    candidate = result.candidates[0]
    assert candidate.holding_age_days is None
    assert candidate.supporting_metrics["holding_age_reason"] == "trade_qty_mismatch"


# ----------------------------------------------------------------------
# API contract
# ----------------------------------------------------------------------
class FakeRegistry:
    def __init__(self, context=None, error=None):
        self.context = context
        self.error = error
        self.calls = []

    def require_access(self, session_id, user):
        self.calls.append((session_id, user))
        if self.error:
            raise ValueError(self.error)
        return self.context


class FakeJobRunner:
    def __init__(self, latest=None):
        self.latest = latest
        self.started = []

    def start_job(self, *, session_id, job_type, payload):
        self.started.append({"session_id": session_id, "job_type": job_type, "payload": payload})
        return 42

    def get_latest_result(self, *, session_id, job_type):
        return self.latest


def _owner_session(client, registry, user_id=7):
    client.app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=user_id, email="owner@example.com", role="user"
    )
    client.app.dependency_overrides[get_session_registry] = lambda: registry


def test_exit_candidate_job_handler_is_registered():
    assert JOB_EXIT_CANDIDATE_GENERATE in _job_runner._handlers


def test_generate_endpoint_queues_explicit_trading_type(client):
    context = FakeContext(holdings=[_holding()], connection_id=11)
    registry = FakeRegistry(context=context)
    job_runner = FakeJobRunner()
    _owner_session(client, registry)
    client.app.dependency_overrides[get_job_runner] = lambda: job_runner

    response = client.post(
        "/exit-candidates/generate",
        json={"session_id": "SESSION_1", "trading_type": "SWING"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "job_id": 42,
        "session_id": "SESSION_1",
        "trading_type": "SWING",
    }
    assert job_runner.started[0]["job_type"] == "exit_candidate_generate"
    assert job_runner.started[0]["payload"]["trading_type"] == "SWING"


def test_generate_endpoint_rejects_cross_connection_scope(client):
    context = FakeContext(holdings=[_holding()], connection_id=11)
    _owner_session(client, FakeRegistry(context=context))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner()

    response = client.post(
        "/exit-candidates/generate",
        json={
            "session_id": "SESSION_1",
            "trading_type": "SWING",
            "broker_connection_id": 99,
        },
    )

    assert response.status_code == 403
    assert response.json()["error_code"] == "BROKER_SCOPE_MISMATCH"


def test_generate_endpoint_requires_owned_session(client):
    _owner_session(client, FakeRegistry(error="Session owned by another user"))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner()

    response = client.post(
        "/exit-candidates/generate",
        json={"session_id": "SESSION_1", "trading_type": "SWING"},
    )

    assert response.status_code == 404
    assert response.json()["error_code"] == "session_not_found"


def test_generate_endpoint_rejects_unknown_trading_type(client):
    _owner_session(client, FakeRegistry(context=FakeContext(holdings=[])))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner()

    response = client.post(
        "/exit-candidates/generate",
        json={"session_id": "SESSION_1", "trading_type": "POSITIONAL"},
    )

    assert response.status_code == 422


def test_latest_endpoint_filters_by_trading_type(client):
    latest = result_to_dict(
        _service().generate(context=FakeContext(holdings=[_holding()]), trading_type="SWING")
    )
    _owner_session(client, FakeRegistry(context=FakeContext(holdings=[])))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner(latest=latest)

    matching = client.get("/exit-candidates/SESSION_1/latest?trading_type=SWING")
    mismatch = client.get("/exit-candidates/SESSION_1/latest?trading_type=LONG")

    assert matching.status_code == 200
    assert matching.json()["trading_type"] == "SWING"
    assert mismatch.status_code == 404
    assert mismatch.json()["error_code"] == "no_results"


def test_latest_endpoint_returns_explicit_not_evaluated_result(client):
    latest = {
        "session_id": "SESSION_1",
        "broker": "zerodha",
        "broker_connection_id": 11,
        "trading_type": "LONG",
        "status": "NOT_EVALUATED",
        "candidates": [],
        "summary": {},
        "data_quality": None,
        "evaluated_at": "2026-12-08T00:00:00Z",
        "message": "LONG exit evaluation is not implemented in Phase 1.",
    }
    _owner_session(client, FakeRegistry(context=FakeContext(holdings=[])))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner(latest=latest)

    response = client.get("/exit-candidates/SESSION_1/latest?trading_type=LONG")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "NOT_EVALUATED"
    assert payload["candidates"] == []


def test_latest_endpoint_requires_explicit_trading_type(client):
    _owner_session(client, FakeRegistry(context=FakeContext(holdings=[])))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner()

    response = client.get("/exit-candidates/SESSION_1/latest")

    assert response.status_code == 422
