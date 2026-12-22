"""Phase 4 SELL GTT protection reconciliation and upward revision tests."""

from __future__ import annotations

import copy
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.exit_config import ExitConfig
from core.services.exit_revision_service import (
    ExitRevisionError,
    ExitRevisionService,
    RevisionRequest,
)
from core.services.placement_guard import (
    PlacementConflictError,
    PlacementGuardService,
)
from db.database import Base

NOW = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Fake broker / session surface
# ---------------------------------------------------------------------------
def _candles(last: date | None = None):
    last = last or NOW.date()
    return [
        {
            "trade_date": last - timedelta(days=29 - index),
            "open": 100 + index,
            "high": 102 + index,
            "low": 99 + index,
            "close": 101 + index,
            "volume": 1000,
        }
        for index in range(30)
    ]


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


def _gtt(
    gtt_id: str = "GTT-1",
    *,
    symbol: str = "INFY",
    exchange: str = "NSE",
    trigger: float = 105.0,
    quantity: int = 100,
    status: str = "active",
    order_price: float = 104.0,
    updated_at: str = "2026-01-01T00:00:00Z",
    side: str = "SELL",
    child_order_id: str | None = None,
    instrument_token: str = "TOKEN-INFY",
):
    order = {
        "transaction_type": side,
        "quantity": quantity,
        "price": order_price,
    }
    if child_order_id:
        order["order_id"] = child_order_id
    return {
        "id": gtt_id,
        "status": status,
        "created_at": updated_at,
        "updated_at": updated_at,
        "condition": {
            "tradingsymbol": symbol,
            "exchange": exchange,
            "trigger_values": [trigger],
            "instrument_token": instrument_token,
        },
        "orders": [order],
    }


class FakeCache:
    def __init__(self, holdings=None, cmp: float | None = 110.0):
        self.holdings = holdings or [_holding()]
        self.cmp = cmp
        self.refreshed_holdings = 0
        self.refreshed_gtts = 0

    def refresh_holdings(self):
        self.refreshed_holdings += 1

    def refresh_gtt_cache(self):
        self.refreshed_gtts += 1

    def get_holdings(self):
        return self.holdings

    def get_cmp_manager(self):
        return self

    def get_cmp(self, exchange, symbol):  # noqa: ARG002 - fake surface
        return self.cmp


class FakeBroker:
    broker_name = "zerodha"
    GTT_TYPE_SINGLE = "single"

    def __init__(
        self,
        *,
        gtts=None,
        orders=None,
        broker_name: str = "zerodha",
        gtt_error: Exception | None = None,
        orders_error: Exception | None = None,
        modify_error: Exception | None = None,
        place_error: Exception | None = None,
        cancel_error: Exception | None = None,
    ):
        self.broker_name = broker_name
        self.gtts = copy.deepcopy(gtts or [])
        self.orders = copy.deepcopy(orders or [])
        self.gtt_error = gtt_error
        self.orders_error = orders_error
        self.modify_error = modify_error
        self.place_error = place_error
        self.cancel_error = cancel_error
        self.modify_calls = []
        self.place_calls = []
        self.cancel_calls = []

    def get_gtt_orders(self):
        if self.gtt_error:
            raise self.gtt_error
        return copy.deepcopy(self.gtts)

    def get_orders(self):
        if self.orders_error:
            raise self.orders_error
        return copy.deepcopy(self.orders)

    def modify_gtt(self, payload):
        self.modify_calls.append(copy.deepcopy(payload))
        if self.modify_error:
            raise self.modify_error
        gtt_id = str(payload["trigger_id"])
        for gtt in self.gtts:
            if str(gtt.get("id")) == gtt_id:
                gtt["condition"]["trigger_values"] = [payload["trigger_values"][0]]
                if payload.get("orders"):
                    gtt["orders"][0]["price"] = payload["orders"][0].get("price")
        return {"trigger_id": gtt_id}

    def place_gtt(self, **kwargs):
        self.place_calls.append(copy.deepcopy(kwargs))
        if self.place_error:
            raise self.place_error
        new_id = f"GTT-NEW-{len(self.place_calls)}"
        if "instrument_token" in kwargs and "trigger_price" in kwargs:
            self.gtts.append(
                _gtt(
                    new_id,
                    symbol="INFY",
                    trigger=float(kwargs["trigger_price"]),
                    quantity=int(kwargs["quantity"]),
                    instrument_token=str(kwargs["instrument_token"]),
                )
            )
            return {"status": "success", "data": {"gtt_order_id": new_id}}
        order = kwargs["orders"][0]
        trigger = float(kwargs["trigger_values"][0])
        self.gtts.append(
            _gtt(
                new_id,
                symbol=kwargs["tradingsymbol"],
                exchange=kwargs["exchange"],
                trigger=trigger,
                quantity=int(order["quantity"]),
                order_price=float(order.get("price") or trigger),
            )
        )
        return {"trigger_id": new_id}

    def cancel_gtt(self, gtt_id):
        self.cancel_calls.append(gtt_id)
        if self.cancel_error:
            raise self.cancel_error
        self.gtts = [gtt for gtt in self.gtts if str(gtt.get("id")) != str(gtt_id)]
        return {"status": "success"}


class FakeContext:
    def __init__(
        self,
        *,
        broker=None,
        holdings=None,
        broker_name: str | None = None,
        cmp: float | None = 110.0,
    ):
        self.session_id = "SESSION_1"
        self.broker_name = broker_name or getattr(broker, "broker_name", "zerodha")
        self.broker_user_id = "ACC1"
        self.user_record_id = 7
        self.trading_broker_connection_id = 11
        self.broker = broker or FakeBroker()
        self.session_cache = FakeCache(holdings, cmp=cmp)


class FakeEvaluator:
    def __init__(self, *, atr: float | None = 2.0, suggestion: float | None = 107.0):
        self.atr = atr
        self.suggestion = suggestion

    def classify_trend(self, candles):  # noqa: ARG002 - fake surface
        return SimpleNamespace(metrics={"atr": self.atr})

    def calculate_trigger(self, *, cmp, atr, tick_size=None):  # noqa: ARG002
        return SimpleNamespace(trigger=self.suggestion)


class FakeGuard:
    def __init__(self):
        self.unresolved = False
        self.replay = None
        self.calls = []

    def replay_if_completed(self, **kwargs):  # noqa: ARG002
        return self.replay

    def has_unresolved_placement(self, **kwargs):  # noqa: ARG002
        return self.unresolved

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        return kwargs["operation"]()


def _service(
    *,
    atr: float | None = 2.0,
    suggestion: float | None = 107.0,
    candles=None,
    ohlcv_loader=None,
    now: datetime = NOW,
):
    data = _candles() if candles is None else candles
    loader = ohlcv_loader or (
        lambda symbols, days=200: {symbol.upper(): data for symbol in symbols}
    )
    return ExitRevisionService(
        config=ExitConfig(),
        evaluator=FakeEvaluator(atr=atr, suggestion=suggestion),
        ohlcv_loader=loader,
        now_fn=lambda: now,
    )


def _review(service, context, **request):
    request.setdefault("gtt_id", "GTT-1")
    return service.review(context=context, request=RevisionRequest(**request))


def _confirm(service, context, *, guard=None, **request):
    request.setdefault("gtt_id", "GTT-1")
    request.setdefault("proposed_trigger", 107.0)
    guard = guard or FakeGuard()
    return service.confirm(
        context=context,
        request=RevisionRequest(**request),
        placement_guard=guard,
        user_id=7,
        idempotency_key="idem-1",
        request_hash_value="hash-1",
        guard_context={
            "session_id": "SESSION_1",
            "broker_name": context.broker_name,
            "broker_connection_id": 11,
            "device_id": None,
        },
    )


def _guard():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    return PlacementGuardService(session_factory)


# ---------------------------------------------------------------------------
# Protection reconciliation
# ---------------------------------------------------------------------------
def test_protection_reports_revision_available_for_fully_protected_holding():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    payload = _service().sell_protection(context=context)

    assert payload["data_quality"] == "COMPLETE"
    assert payload["rows"][0]["protection_status"] == "REVISION_AVAILABLE"
    assert payload["rows"][0]["protected_quantity"] == 100
    assert payload["rows"][0]["holding_quantity"] == 100
    assert payload["rows"][0]["unprotected_quantity"] == 0
    assert payload["rows"][0]["revision_available"] is True
    assert payload["rows"][0]["suggested_trigger"] == 107.0
    assert payload["rows"][0]["atr"] == 2.0
    assert payload["rows"][0]["revision_mode"] == "in_place"


def test_protection_reports_protected_when_no_revision_is_available():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    payload = _service(suggestion=105.5).sell_protection(context=context)

    row = payload["rows"][0]
    assert row["protection_status"] == "PROTECTED"
    assert row["revision_available"] is False
    assert row["revision_reason_code"] == "below_minimum_improvement"


def test_protection_reports_partial_holding_as_unprotected():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(quantity=60)]))

    payload = _service(suggestion=105.5).sell_protection(context=context)

    row = payload["rows"][0]
    assert row["protection_status"] == "UNPROTECTED"
    assert row["protected_quantity"] == 60
    assert row["holding_quantity"] == 100
    assert row["unprotected_quantity"] == 40


def test_protection_aggregates_open_sell_orders_from_broker_state():
    broker = FakeBroker(
        gtts=[_gtt(quantity=60)],
        orders=[
            {
                "order_id": "O2",
                "tradingsymbol": "INFY",
                "exchange": "NSE",
                "transaction_type": "SELL",
                "status": "OPEN",
                "quantity": 40,
                "pending_quantity": 40,
            }
        ],
    )
    context = FakeContext(broker=broker)

    payload = _service(suggestion=105.5).sell_protection(context=context)

    row = payload["rows"][0]
    assert row["protected_quantity"] == 100
    assert row["unprotected_quantity"] == 0
    assert row["protection_status"] == "PROTECTED"


def test_protection_deduplicates_linked_gtt_child_orders():
    broker = FakeBroker(
        gtts=[_gtt(quantity=100, child_order_id="O1")],
        orders=[
            {
                "order_id": "O1",
                "tradingsymbol": "INFY",
                "exchange": "NSE",
                "transaction_type": "SELL",
                "status": "OPEN",
                "quantity": 100,
                "pending_quantity": 100,
            }
        ],
    )
    context = FakeContext(broker=broker)

    payload = _service(suggestion=105.5).sell_protection(context=context)

    row = payload["rows"][0]
    assert row["protected_quantity"] == 100
    assert row["unprotected_quantity"] == 0


def test_protection_never_infers_from_local_placement_records():
    context = FakeContext(broker=FakeBroker())
    context.local_placements = [{"gtt_id": "GTT-LOCAL", "symbol": "INFY", "quantity": 100}]

    payload = _service().sell_protection(context=context)

    assert payload["rows"] == []
    assert payload["data_quality"] == "COMPLETE"


def test_protection_fails_closed_when_broker_gtt_list_is_unavailable():
    context = FakeContext(broker=FakeBroker(gtt_error=RuntimeError("gtt api down")))

    payload = _service().sell_protection(context=context)

    assert payload["rows"] == []
    assert payload["data_quality"] == "UNAVAILABLE"
    assert any("GTT" in warning for warning in payload["warnings"])


def test_protection_marks_status_unknown_when_order_book_is_unavailable():
    broker = FakeBroker(gtts=[_gtt()], orders_error=RuntimeError("order book down"))
    context = FakeContext(broker=broker)

    payload = _service().sell_protection(context=context)

    row = payload["rows"][0]
    assert row["protection_status"] == "STATUS_UNKNOWN"
    assert row["revision_available"] is False
    assert payload["data_quality"] == "PARTIAL"


def test_protection_marks_status_unknown_when_holding_is_missing():
    context = FakeContext(
        broker=FakeBroker(gtts=[_gtt(symbol="TCS")]),
        holdings=[_holding(tradingsymbol="INFY")],
    )

    payload = _service().sell_protection(context=context)

    row = payload["rows"][0]
    assert row["symbol"] == "TCS"
    assert row["protection_status"] == "STATUS_UNKNOWN"
    assert row["holding_quantity"] == 0
    assert "holding_not_found" in str(row["revision_reason_code"])


def test_protection_marks_status_unknown_when_cmp_is_unavailable():
    holding = _holding()
    holding.pop("last_price")
    context = FakeContext(
        broker=FakeBroker(gtts=[_gtt()]), holdings=[holding], cmp=None
    )

    payload = _service().sell_protection(context=context)

    row = payload["rows"][0]
    assert row["cmp"] is None
    assert row["protection_status"] == "STATUS_UNKNOWN"
    assert row["revision_reason_code"] == "cmp_unavailable"


# ---------------------------------------------------------------------------
# Suggestion gates
# ---------------------------------------------------------------------------
def test_suggestion_requires_ohlcv():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    payload = _service(ohlcv_loader=lambda symbols, days=200: {}).sell_protection(
        context=context
    )

    row = payload["rows"][0]
    assert row["revision_available"] is False
    assert row["revision_reason_code"] == "ohlcv_unavailable"
    assert row["protection_status"] == "PROTECTED"


def test_suggestion_requires_fresh_ohlcv():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    payload = _service(candles=_candles(date(2025, 12, 20))).sell_protection(
        context=context
    )

    row = payload["rows"][0]
    assert row["revision_available"] is False
    assert row["revision_reason_code"] == "ohlcv_stale"


def test_suggestion_requires_atr():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    payload = _service(atr=None).sell_protection(context=context)

    row = payload["rows"][0]
    assert row["revision_available"] is False
    assert row["revision_reason_code"] == "atr_unavailable"


def test_suggestion_requires_minimum_trigger_improvement():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    payload = _service(suggestion=105.5).sell_protection(context=context)

    row = payload["rows"][0]
    assert row["revision_available"] is False
    assert row["revision_reason_code"] == "below_minimum_improvement"


def test_suggestion_requires_revision_interval_to_elapse():
    recent = (NOW - timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(updated_at=recent)]))

    payload = _service().sell_protection(context=context)

    row = payload["rows"][0]
    assert row["revision_available"] is False
    assert row["revision_reason_code"] == "revision_interval_not_elapsed"


def test_suggestion_is_available_after_revision_interval():
    old = (NOW - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(updated_at=old)]))

    payload = _service().sell_protection(context=context)

    assert payload["rows"][0]["revision_available"] is True


def test_suggestion_requires_a_valid_trigger():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(trigger=None)]))

    payload = _service().sell_protection(context=context)

    row = payload["rows"][0]
    assert row["current_trigger"] is None
    assert row["revision_available"] is False
    assert "trigger_unavailable" in str(row["revision_reason_code"])


def test_inactive_sell_gtt_is_not_a_revision_candidate():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(status="triggered")]))

    payload = _service().sell_protection(context=context)

    assert payload["rows"] == []


def test_buy_gtt_is_not_a_revision_candidate():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(side="BUY")]))

    payload = _service().sell_protection(context=context)

    assert payload["rows"] == []


# ---------------------------------------------------------------------------
# Review validation
# ---------------------------------------------------------------------------
def test_review_manual_upward_trigger_is_ready():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    review = _review(_service(), context, proposed_trigger=107.0)

    assert review["status"] == "READY"
    assert review["proposal"]["proposed_trigger"] == 107.0
    assert review["proposal"]["proposed_limit_price"] == 104.0
    assert review["proposal"]["revision_mode"] == "in_place"


def test_review_rejects_trigger_at_or_below_current_trigger():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    for proposed in (105.0, 104.0):
        review = _review(_service(), context, proposed_trigger=proposed)
        assert review["status"] == "BLOCKED"
        assert "proposed_trigger_not_above_current" in review["reason_codes"]


def test_review_rejects_trigger_at_or_above_cmp():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    for proposed in (110.0, 111.0):
        review = _review(_service(), context, proposed_trigger=proposed)
        assert review["status"] == "BLOCKED"
        assert "proposed_trigger_not_below_cmp" in review["reason_codes"]


def test_review_rejects_tick_misalignment():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    review = _review(_service(), context, proposed_trigger=107.03)

    assert review["status"] == "BLOCKED"
    assert "invalid_tick_size" in review["reason_codes"]


def test_review_rejects_limit_above_trigger():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    review = _review(_service(), context, proposed_trigger=107.0, proposed_limit_price=108.0)

    assert review["status"] == "BLOCKED"
    assert "limit_above_trigger" in review["reason_codes"]


def test_review_rejects_limit_for_trigger_only_broker():
    context = FakeContext(
        broker=FakeBroker(gtts=[_gtt()], broker_name="upstox"), broker_name="upstox"
    )

    review = _review(_service(), context, proposed_trigger=107.0, proposed_limit_price=106.0)

    assert review["status"] == "BLOCKED"
    assert "unsupported_limit_price" in review["reason_codes"]


def test_review_rejects_unknown_gtt():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    review = _review(_service(), context, gtt_id="MISSING", proposed_trigger=107.0)

    assert review["status"] == "BLOCKED"
    assert review["reason_codes"] == ["order_not_found"]


def test_review_rejects_inactive_gtt():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(status="triggered")]))

    review = _review(_service(), context, proposed_trigger=107.0)

    assert review["status"] == "BLOCKED"
    assert review["reason_codes"] == ["order_not_active"]


def test_review_rejects_non_sell_gtt():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(side="BUY")]))

    review = _review(_service(), context, proposed_trigger=107.0)

    assert review["status"] == "BLOCKED"
    assert review["reason_codes"] == ["active_order_required"]


def test_review_blocks_when_quantity_exceeds_sellable_holding():
    context = FakeContext(
        broker=FakeBroker(gtts=[_gtt(quantity=100)]),
        holdings=[_holding(quantity=50)],
    )

    review = _review(_service(), context, proposed_trigger=107.0)

    assert review["status"] == "BLOCKED"
    assert "holding_quantity_reduced" in review["reason_codes"]


def test_manual_revision_bypasses_stale_suggestion_gates():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt()]))

    review = _review(
        _service(suggestion=None, ohlcv_loader=lambda symbols, days=200: {}),
        context,
        proposed_trigger=107.0,
    )

    assert review["status"] == "READY"
    assert review["proposal"]["suggested_trigger"] is None


def test_manual_revision_still_requires_cmp():
    holding = _holding()
    holding.pop("last_price")
    context = FakeContext(
        broker=FakeBroker(gtts=[_gtt()]), holdings=[holding], cmp=None
    )

    review = _review(_service(), context, proposed_trigger=107.0)

    assert review["status"] == "STATUS_UNKNOWN"
    assert "cmp_unavailable" in review["reason_codes"]
    assert "proposed_trigger_not_below_cmp" in review["reason_codes"]


def test_review_never_writes_to_the_broker():
    broker = FakeBroker(gtts=[_gtt()])
    context = FakeContext(broker=broker)

    _review(_service(), context, proposed_trigger=107.0)

    assert broker.modify_calls == []
    assert broker.place_calls == []
    assert broker.cancel_calls == []


def test_upstox_review_requires_explicit_cancel_replace_approval():
    context = FakeContext(
        broker=FakeBroker(gtts=[_gtt()], broker_name="upstox"), broker_name="upstox"
    )

    review = _review(_service(), context, proposed_trigger=107.0)

    assert review["status"] == "READY"
    assert review["proposal"]["revision_mode"] == "cancel_replace"
    assert review["proposal"]["requires_explicit_approval"] is True


# ---------------------------------------------------------------------------
# Confirm / broker execution
# ---------------------------------------------------------------------------
def test_in_place_revision_success_is_verified_and_keeps_quantity():
    broker = FakeBroker(gtts=[_gtt()])
    context = FakeContext(broker=broker)
    guard = FakeGuard()

    result = _confirm(_service(), context, guard=guard, proposed_trigger=107.0)

    assert result["status"] == "SUCCESS"
    assert result["confirmed_trigger"] == 107.0
    assert result["confirmed_quantity"] == 100
    assert result["protection_status"] == "PROTECTED"
    assert result["protection_lost"] is False
    assert len(broker.modify_calls) == 1
    assert broker.modify_calls[0]["trigger_values"] == [107.0]
    assert broker.modify_calls[0]["orders"][0]["quantity"] == 100
    assert guard.calls[0]["idempotency_key"] == "idem-1"


def test_in_place_failure_keeps_existing_protection():
    broker = FakeBroker(gtts=[_gtt()], modify_error=RuntimeError("RMS rejected"))
    context = FakeContext(broker=broker)

    result = _confirm(_service(), context, proposed_trigger=107.0)

    assert result["status"] == "FAILED"
    assert result["protection_lost"] is False
    assert broker.gtts[0]["condition"]["trigger_values"] == [105.0]


def test_in_place_uncertain_response_is_not_retried():
    broker = FakeBroker(gtts=[_gtt()], modify_error=RuntimeError("request timed out"))
    context = FakeContext(broker=broker)

    result = _confirm(_service(), context, proposed_trigger=107.0)

    assert result["status"] == "UNCERTAIN"
    assert result["protection_lost"] is False
    assert len(broker.modify_calls) == 1


def test_cancel_replace_requires_explicit_approval():
    broker = FakeBroker(gtts=[_gtt()], broker_name="upstox")
    context = FakeContext(broker=broker, broker_name="upstox")

    with pytest.raises(ExitRevisionError) as exc:
        _confirm(
            _service(),
            context,
            proposed_trigger=107.0,
            allow_cancel_replace=False,
        )

    assert exc.value.error_code == "cancel_replace_approval_required"
    assert broker.cancel_calls == []
    assert broker.place_calls == []


def test_cancel_replace_success_cancels_and_verifies_replacement():
    broker = FakeBroker(gtts=[_gtt()], broker_name="upstox")
    context = FakeContext(broker=broker, broker_name="upstox")

    result = _confirm(
        _service(),
        context,
        proposed_trigger=107.0,
        allow_cancel_replace=True,
    )

    assert result["status"] == "SUCCESS"
    assert result["revision_mode"] == "cancel_replace"
    assert result["cancelled_gtt_id"] == "GTT-1"
    assert result["replacement_gtt_id"] == "GTT-NEW-1"
    assert result["confirmed_trigger"] == 107.0
    assert result["protection_status"] == "PROTECTED"
    assert broker.cancel_calls == ["GTT-1"]
    assert len(broker.place_calls) == 1


def test_cancel_replace_cancel_failure_does_not_place_replacement():
    broker = FakeBroker(
        gtts=[_gtt()], broker_name="upstox", cancel_error=RuntimeError("rejected")
    )
    context = FakeContext(broker=broker, broker_name="upstox")

    result = _confirm(
        _service(),
        context,
        proposed_trigger=107.0,
        allow_cancel_replace=True,
    )

    assert result["status"] == "FAILED"
    assert result["cancellation_status"] == "FAILED"
    assert result["protection_lost"] is False
    assert broker.place_calls == []


def test_cancel_replace_placement_failure_reports_lost_protection():
    broker = FakeBroker(
        gtts=[_gtt()], broker_name="upstox", place_error=RuntimeError("RMS rejected")
    )
    context = FakeContext(broker=broker, broker_name="upstox")

    result = _confirm(
        _service(),
        context,
        proposed_trigger=107.0,
        allow_cancel_replace=True,
    )

    assert result["status"] == "FAILED"
    assert result["replacement_status"] == "FAILED"
    assert result["protection_status"] == "UNPROTECTED"
    assert result["protection_lost"] is True


def test_cancel_replace_uncertain_placement_is_not_retried():
    broker = FakeBroker(
        gtts=[_gtt()], broker_name="upstox", place_error=RuntimeError("request timed out")
    )
    context = FakeContext(broker=broker, broker_name="upstox")

    result = _confirm(
        _service(),
        context,
        proposed_trigger=107.0,
        allow_cancel_replace=True,
    )

    assert result["status"] == "UNCERTAIN"
    assert result["replacement_status"] == "UNCERTAIN"
    assert result["protection_lost"] is False
    assert len(broker.place_calls) == 1


def test_revision_blocks_when_prior_placement_is_unresolved():
    broker = FakeBroker(gtts=[_gtt()])
    context = FakeContext(broker=broker)
    guard = FakeGuard()
    guard.unresolved = True

    with pytest.raises(ExitRevisionError) as exc:
        _confirm(_service(), context, guard=guard, proposed_trigger=107.0)

    assert exc.value.error_code == "uncertain_operation_requires_reconciliation"
    assert broker.modify_calls == []
    assert guard.calls == []


def test_concurrent_revision_for_same_gtt_is_rejected():
    broker = FakeBroker(gtts=[_gtt()])
    context = FakeContext(broker=broker)
    service = _service()
    key = (7, "SESSION_1", "GTT-1")
    held_lock = threading.Lock()
    held_lock.acquire()
    with ExitRevisionService._locks_guard:
        ExitRevisionService._locks[key] = held_lock
    try:
        with pytest.raises(ExitRevisionError) as exc:
            _confirm(service, context, proposed_trigger=107.0)
    finally:
        held_lock.release()
        with ExitRevisionService._locks_guard:
            ExitRevisionService._locks.pop(key, None)

    assert exc.value.error_code == "revision_in_progress"
    assert broker.modify_calls == []


def test_completed_revision_replays_without_a_second_broker_write():
    broker = FakeBroker(gtts=[_gtt()])
    context = FakeContext(broker=broker)
    guard = _guard()
    service = _service()
    request = RevisionRequest(gtt_id="GTT-1", proposed_trigger=107.0)
    kwargs = dict(
        context=context,
        request=request,
        placement_guard=guard,
        user_id=7,
        idempotency_key="same-key",
        request_hash_value="same-hash",
        guard_context={
            "session_id": "SESSION_1",
            "broker_name": "zerodha",
            "broker_connection_id": 11,
            "device_id": None,
        },
    )

    first = service.confirm(**kwargs)
    second = service.confirm(**kwargs)

    assert first["status"] == "SUCCESS"
    assert second["status"] == "SUCCESS"
    assert second["replayed"] is True
    assert len(broker.modify_calls) == 1


def test_same_idempotency_key_with_different_payload_is_rejected():
    broker = FakeBroker(gtts=[_gtt()])
    context = FakeContext(broker=broker)
    guard = _guard()
    service = _service()
    base = dict(
        context=context,
        placement_guard=guard,
        user_id=7,
        idempotency_key="same-key",
        guard_context={
            "session_id": "SESSION_1",
            "broker_name": "zerodha",
            "broker_connection_id": 11,
            "device_id": None,
        },
    )
    service.confirm(
        **base,
        request=RevisionRequest(gtt_id="GTT-1", proposed_trigger=107.0),
        request_hash_value="hash-a",
    )

    with pytest.raises(PlacementConflictError):
        service.confirm(
            **base,
            request=RevisionRequest(gtt_id="GTT-1", proposed_trigger=108.0),
            request_hash_value="hash-b",
        )

    assert len(broker.modify_calls) == 1


def test_failed_revision_cannot_retry_with_a_lower_trigger():
    broker = FakeBroker(gtts=[_gtt()], modify_error=RuntimeError("RMS rejected"))
    context = FakeContext(broker=broker)
    service = _service()
    guard = FakeGuard()

    first = _confirm(service, context, guard=guard, proposed_trigger=107.0)
    assert first["status"] == "FAILED"

    broker.modify_error = None
    with pytest.raises(ExitRevisionError) as exc:
        _confirm(service, context, guard=guard, proposed_trigger=104.0)

    assert exc.value.error_code == "proposed_trigger_not_above_current"
    assert len(broker.modify_calls) == 1


def test_trigger_gap_pct_is_calculated_from_cmp_and_trigger():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(trigger=100.0)]), cmp=110.0)

    payload = _service(suggestion=101.0).sell_protection(context=context)

    row = payload["rows"][0]
    assert row["trigger_gap_pct"] == 9.09
    assert row["suggested_gap_pct"] == 8.18


def test_triggered_gtt_is_not_a_revision_candidate():
    context = FakeContext(broker=FakeBroker(gtts=[_gtt(status="triggered")]))

    payload = _service().sell_protection(context=context)

    assert payload["rows"] == []


def test_unsupported_broker_cannot_revise_sell_gtt():
    broker = FakeBroker(gtts=[_gtt()])
    broker.broker_name = "fyers"
    context = FakeContext(broker=broker, broker_name="fyers")

    review = _review(_service(), context)

    assert review["status"] == "UNSUPPORTED"
    assert review["proposal"]["revision_mode"] == "unsupported"
    assert "broker_unsupported" in review["reason_codes"]

    with pytest.raises(ExitRevisionError) as exc:
        _confirm(_service(), context, proposed_trigger=107.0)

    assert exc.value.error_code == "broker_unsupported"
    assert broker.modify_calls == []
    assert broker.cancel_calls == []
