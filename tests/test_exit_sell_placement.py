"""Phase 3 SELL GTT placement safety and idempotency tests."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.dependencies import (
    JOB_EXIT_CANDIDATE_GENERATE,
    get_current_user,
    get_job_runner,
    get_placement_guard,
    get_session_registry,
)
from core.auth.context import UserContext
from core.services.exit_sell_placement_service import (
    ExitSellPlacementError,
    ExitSellPlacementService,
    SellOrderRequest,
)
from core.services.placement_guard import PlacementGuardService
from db.database import Base


def _candidate(**overrides):
    values = {
        "candidate_id": "CAND-INFY-11",
        "symbol": "INFY",
        "exchange": "NSE",
        "broker_connection_id": 11,
        "trading_type": "SWING",
        "exit_action": "FULL",
        "is_selectable": True,
        "suggested_sell_quantity": 100,
        "cmp": 110.0,
        "suggested_trigger": 105.0,
        "estimated_proceeds": 11000.0,
    }
    values.update(overrides)
    return values


def _result(**overrides):
    values = {
        "session_id": "SESSION_1",
        "broker": "zerodha",
        "broker_connection_id": 11,
        "trading_type": "SWING",
        "status": "SUCCESS",
        "evaluated_at": "2026-01-01T00:00:00Z",
        "candidates": [_candidate()],
    }
    values.update(overrides)
    return values


class FakeCache:
    def __init__(self, holdings, cmp=110.0):
        self.holdings = holdings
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

    def get_cmp(self, exchange, symbol):
        return self.cmp


class FakeBroker:
    broker_name = "zerodha"

    GTT_TYPE_SINGLE = "single"
    TRANSACTION_TYPE_SELL = "SELL"
    ORDER_TYPE_LIMIT = "LIMIT"
    PRODUCT_CNC = "CNC"

    def __init__(self, *, gtts=None, orders=None, place_error=None):
        self.gtts = gtts or []
        self.orders = orders or []
        self.place_error = place_error
        self.place_calls = []

    def get_gtt_orders(self):
        return self.gtts

    def get_orders(self):
        return self.orders

    def place_gtt(self, **kwargs):
        self.place_calls.append(kwargs)
        if self.place_error:
            raise self.place_error
        return {"trigger_id": "GTT-123"}


class FakeContext:
    def __init__(self, *, holdings=None, broker=None, broker_name="zerodha"):
        self.session_id = "SESSION_1"
        self.broker_name = broker_name
        self.broker_user_id = "ACC1"
        self.user_record_id = 7
        self.trading_broker_connection_id = 11
        self.broker = broker or FakeBroker()
        self.session_cache = FakeCache(holdings or [_holding()])


class FakeGuard:
    def __init__(self):
        self.calls = []
        self.result = None
        self.unresolved = False

    def replay_if_completed(self, **kwargs):
        return None

    def has_unresolved_placement(self, **kwargs):
        return self.unresolved

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        operation = kwargs["operation"]
        self.result = operation()
        return self.result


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


def _place(context, guard=None, *, orders=None, result=None, evaluated_at="2026-01-01T00:00:00Z"):
    guard = guard or FakeGuard()
    return guard, ExitSellPlacementService().place_sell_gtt_orders(
        context=context,
        latest_result=result or _result(),
        orders=orders
        or [
            SellOrderRequest(
                candidate_id="CAND-INFY-11", quantity=100, trigger_price=105.0, limit_price=104.0
            )
        ],
        evaluated_at=evaluated_at,
        placement_guard=guard,
        user_id=7,
        idempotency_key="idem-1",
        request_hash_value="hash-1",
        guard_context={"session_id": "SESSION_1", "broker_connection_id": 11},
    )


def test_successful_zerodha_sell_gtt_uses_sell_payload():
    broker = FakeBroker()
    context = FakeContext(broker=broker)

    guard, response = _place(context)

    assert response["results"][0]["status"] == "Success"
    assert response["results"][0]["broker_order_id"] == "GTT-123"
    assert len(broker.place_calls) == 1
    order = broker.place_calls[0]["orders"][0]
    assert order["transaction_type"] == "SELL"
    assert order["quantity"] == 100
    assert order["price"] == 104.0
    assert broker.place_calls[0]["trigger_values"] == [105.0]
    assert guard.calls[0]["idempotency_key"] == "idem-1"
    assert context.session_cache.refreshed_holdings == 1
    assert context.session_cache.refreshed_gtts == 1


def test_non_executable_candidate_is_rejected_without_broker_write():
    broker = FakeBroker()
    context = FakeContext(broker=broker)
    result = _result(candidates=[_candidate(is_selectable=False)])

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(context, result=result)

    assert exc.value.error_code == "candidate_not_executable"
    assert broker.place_calls == []


@pytest.mark.parametrize("action", ["HOLD_AND_PROTECT", "REVIEW", "NO_ACTION"])
def test_non_placeable_exit_actions_are_rejected(action):
    broker = FakeBroker()
    context = FakeContext(broker=broker)

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(context, result=_result(candidates=[_candidate(exit_action=action)]))

    assert exc.value.error_code == "candidate_not_placeable"
    assert broker.place_calls == []


def test_stale_evaluated_at_is_rejected():
    with pytest.raises(ExitSellPlacementError) as exc:
        _place(FakeContext(), evaluated_at="2025-12-31T00:00:00Z")

    assert exc.value.error_code == "stale_exit_candidate"


def test_candidate_result_from_other_broker_or_connection_is_rejected():
    broker = FakeBroker()
    context = FakeContext(broker=broker)

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(context, result=_result(broker="upstox"))

    assert exc.value.error_code == "broker_scope_mismatch"
    assert broker.place_calls == []

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(context, result=_result(broker_connection_id=12))

    assert exc.value.error_code == "broker_scope_mismatch"
    assert broker.place_calls == []


def test_candidate_evaluated_at_must_match_latest_result():
    broker = FakeBroker()
    result = _result(
        candidates=[_candidate(evaluated_at="2025-12-31T00:00:00Z")],
    )

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(FakeContext(broker=broker), result=result)

    assert exc.value.error_code == "stale_exit_candidate"
    assert broker.place_calls == []


def test_unknown_candidate_is_rejected():
    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            FakeContext(),
            orders=[SellOrderRequest(candidate_id="MISSING", quantity=1, trigger_price=105.0)],
        )

    assert exc.value.error_code == "stale_exit_candidate"


def test_duplicate_candidate_selection_is_rejected():
    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            FakeContext(),
            orders=[
                SellOrderRequest(candidate_id="CAND-INFY-11", quantity=1, trigger_price=105.0),
                SellOrderRequest(candidate_id="CAND-INFY-11", quantity=1, trigger_price=105.0),
            ],
        )

    assert exc.value.error_code == "duplicate_exit_candidate"


def test_quantity_above_sellable_is_rejected():
    broker = FakeBroker()
    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            FakeContext(broker=broker),
            orders=[
                SellOrderRequest(candidate_id="CAND-INFY-11", quantity=101, trigger_price=105.0)
            ],
        )

    assert exc.value.error_code == "quantity_exceeds_sellable"
    assert broker.place_calls == []


def test_t1_quantity_is_not_sellable_for_upstox():
    broker = FakeBroker()
    context = FakeContext(
        broker=broker,
        broker_name="upstox",
        holdings=[_holding(quantity=100, t1_quantity=100, authorised_quantity=None)],
    )

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            context,
            result=_result(broker="upstox"),
            orders=[SellOrderRequest(candidate_id="CAND-INFY-11", quantity=1, trigger_price=105.0)],
        )

    assert exc.value.error_code == "sell_quantity_unavailable"
    assert broker.place_calls == []


def test_existing_sell_gtt_blocks_duplicate_protection():
    broker = FakeBroker(
        gtts=[
            {
                "id": "EXISTING",
                "status": "active",
                "condition": {
                    "tradingsymbol": "INFY",
                    "exchange": "NSE",
                    "trigger_values": [106.0],
                },
                "orders": [{"transaction_type": "SELL", "quantity": 50, "price": 105.0}],
            }
        ]
    )

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(FakeContext(broker=broker))

    assert exc.value.error_code == "existing_sell_gtt_conflict"
    assert broker.place_calls == []


def test_existing_regular_sell_order_blocks_overlap():
    broker = FakeBroker(
        orders=[
            {
                "order_id": "O1",
                "tradingsymbol": "INFY",
                "exchange": "NSE",
                "transaction_type": "SELL",
                "status": "OPEN",
                "quantity": 50,
                "pending_quantity": 50,
            }
        ]
    )

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(FakeContext(broker=broker))

    assert exc.value.error_code == "existing_sell_order_conflict"
    assert broker.place_calls == []


def test_partial_fill_uses_pending_quantity_for_reservation():
    broker = FakeBroker(
        orders=[
            {
                "order_id": "O1",
                "tradingsymbol": "INFY",
                "exchange": "NSE",
                "transaction_type": "SELL",
                "status": "OPEN",
                "quantity": 100,
                "filled_quantity": 60,
                "pending_quantity": 40,
            }
        ]
    )

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            FakeContext(broker=broker),
            orders=[
                SellOrderRequest(candidate_id="CAND-INFY-11", quantity=61, trigger_price=105.0)
            ],
        )

    assert exc.value.error_code == "existing_sell_order_conflict"


def test_order_state_unavailable_fails_closed():
    class BrokenBroker(FakeBroker):
        def get_orders(self):
            raise RuntimeError("order book unavailable")

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(FakeContext(broker=BrokenBroker()))

    assert exc.value.error_code == "sell_order_state_unavailable"


def test_trigger_must_be_below_cmp():
    broker = FakeBroker()
    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            FakeContext(broker=broker),
            orders=[SellOrderRequest(candidate_id="CAND-INFY-11", quantity=1, trigger_price=110.0)],
        )

    assert exc.value.error_code == "invalid_trigger"
    assert broker.place_calls == []


def test_limit_must_not_exceed_trigger():
    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            FakeContext(),
            orders=[
                SellOrderRequest(
                    candidate_id="CAND-INFY-11", quantity=1, trigger_price=105.0, limit_price=106.0
                )
            ],
        )

    assert exc.value.error_code == "invalid_limit_price"


def test_invalid_tick_size_is_rejected():
    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            FakeContext(),
            orders=[
                SellOrderRequest(
                    candidate_id="CAND-INFY-11", quantity=1, trigger_price=105.01, limit_price=104.0
                )
            ],
        )

    assert exc.value.error_code == "invalid_tick_size"


def test_upstox_sell_gtt_places_trigger_only_order():
    broker = FakeBroker()
    context = FakeContext(
        broker=broker,
        broker_name="upstox",
        holdings=[_holding(authorised_quantity=100)],
    )

    _, response = _place(
        context,
        result=_result(broker="upstox"),
        orders=[SellOrderRequest(candidate_id="CAND-INFY-11", quantity=10, trigger_price=105.0)],
    )

    assert response["results"][0]["status"] == "Success"
    assert response["results"][0]["limit_price"] is None
    assert len(broker.place_calls) == 1
    order = broker.place_calls[0]["orders"][0]
    assert order["transaction_type"] == "SELL"
    assert "price" not in order


def test_upstox_nested_gtt_order_id_is_captured():
    class UpstoxBroker(FakeBroker):
        def place_gtt(self, **kwargs):
            self.place_calls.append(kwargs)
            return {"status": "success", "data": {"gtt_order_id": "UP-GTT-77"}}

    broker = UpstoxBroker()
    context = FakeContext(
        broker=broker,
        broker_name="upstox",
        holdings=[_holding(authorised_quantity=100)],
    )

    _, response = _place(
        context,
        result=_result(broker="upstox"),
        orders=[SellOrderRequest(candidate_id="CAND-INFY-11", quantity=10, trigger_price=105.0)],
    )

    assert response["results"][0]["status"] == "Success"
    assert response["results"][0]["broker_order_id"] == "UP-GTT-77"


def test_upstox_sell_gtt_rejects_unsupported_limit_without_broker_write():
    broker = FakeBroker()
    context = FakeContext(
        broker=broker,
        broker_name="upstox",
        holdings=[_holding(authorised_quantity=100)],
    )

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            context,
            result=_result(broker="upstox"),
            orders=[
                SellOrderRequest(
                    candidate_id="CAND-INFY-11",
                    quantity=10,
                    trigger_price=105.0,
                    limit_price=104.0,
                )
            ],
        )

    assert exc.value.error_code == "unsupported_broker_operation"
    assert broker.place_calls == []


def test_upstox_sell_gtt_rejects_fractional_trigger_tick():
    broker = FakeBroker()
    context = FakeContext(
        broker=broker,
        broker_name="upstox",
        holdings=[_holding(authorised_quantity=100)],
    )

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(
            context,
            result=_result(broker="upstox"),
            orders=[
                SellOrderRequest(candidate_id="CAND-INFY-11", quantity=10, trigger_price=105.5)
            ],
        )

    assert exc.value.error_code == "invalid_tick_size"
    assert broker.place_calls == []


def test_broker_rejection_is_reported_per_order():
    broker = FakeBroker(place_error=RuntimeError("RMS: insufficient holdings"))
    _, response = _place(FakeContext(broker=broker))

    result = response["results"][0]
    assert result["status"] == "Failed"
    assert "insufficient holdings" in result["message"]


def test_uncertain_broker_response_is_not_retried():
    broker = FakeBroker(place_error=RuntimeError("request timed out"))
    _, response = _place(FakeContext(broker=broker))

    result = response["results"][0]
    assert result["status"] == "Uncertain"
    assert len(broker.place_calls) == 1


def test_previous_uncertain_attempt_blocks_new_placement_until_session_reconciled():
    broker = FakeBroker()
    guard = FakeGuard()
    guard.unresolved = True

    with pytest.raises(ExitSellPlacementError) as exc:
        _place(FakeContext(broker=broker), guard=guard)

    assert exc.value.error_code == "uncertain_placement_requires_reconciliation"
    assert broker.place_calls == []
    assert guard.calls == []


def test_partial_placement_success_preserves_individual_outcomes():
    broker = FakeBroker()
    original = broker.place_gtt
    calls = {"count": 0}

    def flaky(**kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("rejected by broker")
        return original(**kwargs)

    broker.place_gtt = flaky
    context = FakeContext(
        broker=broker, holdings=[_holding(symbol="INFY"), _holding(tradingsymbol="TCS")]
    )
    result = _result(
        candidates=[_candidate(), _candidate(candidate_id="CAND-TCS-11", symbol="TCS")]
    )

    _, response = _place(
        context,
        result=result,
        orders=[
            SellOrderRequest(
                candidate_id="CAND-INFY-11", quantity=10, trigger_price=105.0, limit_price=104.0
            ),
            SellOrderRequest(
                candidate_id="CAND-TCS-11", quantity=10, trigger_price=105.0, limit_price=104.0
            ),
        ],
    )

    assert [r["status"] for r in response["results"]] == ["Success", "Failed"]
    assert calls["count"] == 2
    assert len(broker.place_calls) == 1


def test_candidate_generation_never_places_orders():
    # This is asserted structurally: the generation handler lives in api/dependencies
    # and the placement service is only called by the explicit /place route.
    from api import dependencies

    source = open(dependencies.__file__, encoding="utf-8").read()
    assert "place_sell_gtt_orders" not in source
    assert JOB_EXIT_CANDIDATE_GENERATE == "exit_candidate_generate"


# ----------------------------------------------------------------------
# Persisted idempotency
# ----------------------------------------------------------------------
def _guard():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionTesting = sessionmaker(bind=engine)
    return PlacementGuardService(SessionTesting)


def test_idempotency_replays_completed_placement_without_second_broker_call():
    broker = FakeBroker()
    context = FakeContext(broker=broker)
    guard = _guard()
    service = ExitSellPlacementService()
    kwargs = dict(
        context=context,
        latest_result=_result(),
        orders=[
            SellOrderRequest(
                candidate_id="CAND-INFY-11", quantity=10, trigger_price=105.0, limit_price=104.0
            )
        ],
        evaluated_at="2026-01-01T00:00:00Z",
        placement_guard=guard,
        user_id=7,
        idempotency_key="same-key",
        request_hash_value="same-hash",
        guard_context={"session_id": "SESSION_1", "broker_connection_id": 11},
    )

    first = service.place_sell_gtt_orders(**kwargs)
    second = service.place_sell_gtt_orders(**kwargs)

    assert first["results"][0]["status"] == "Success"
    assert second["replayed"] is True
    assert len(broker.place_calls) == 1
    # Replay must happen before live state revalidation; otherwise the newly
    # placed SELL GTT would be seen as an existing conflict on retry.
    assert context.session_cache.refreshed_gtts == 1


def test_same_key_with_different_payload_is_rejected():
    broker = FakeBroker()
    context = FakeContext(broker=broker)
    guard = _guard()
    service = ExitSellPlacementService()
    base = dict(
        context=context,
        latest_result=_result(),
        evaluated_at="2026-01-01T00:00:00Z",
        placement_guard=guard,
        user_id=7,
        idempotency_key="same-key",
        guard_context={"session_id": "SESSION_1", "broker_connection_id": 11},
    )
    service.place_sell_gtt_orders(
        **base,
        orders=[
            SellOrderRequest(
                candidate_id="CAND-INFY-11", quantity=10, trigger_price=105.0, limit_price=104.0
            )
        ],
        request_hash_value="hash-a",
    )

    from core.services.placement_guard import PlacementConflictError

    with pytest.raises(PlacementConflictError):
        service.place_sell_gtt_orders(
            **base,
            orders=[
                SellOrderRequest(
                    candidate_id="CAND-INFY-11", quantity=20, trigger_price=105.0, limit_price=104.0
                )
            ],
            request_hash_value="hash-b",
        )
    assert len(broker.place_calls) == 1


def test_concurrent_claim_allows_only_one_in_flight_request():
    guard = _guard()
    kwargs = dict(
        user_id=7,
        idempotency_key="concurrent",
        request_hash_value="hash",
        context={
            "session_id": "SESSION_1",
            "broker_name": "zerodha",
            "broker_connection_id": 11,
            "device_id": None,
        },
    )
    assert guard.claim(**kwargs)["claimed"] is True
    with pytest.raises(Exception):
        guard.claim(**kwargs)


# ----------------------------------------------------------------------
# API contract
# ----------------------------------------------------------------------
class FakeRegistry:
    def __init__(self, context):
        self.context = context

    def require_access(self, session_id, user):
        return self.context


class FakeJobRunner:
    def __init__(self, latest):
        self.latest = latest

    def get_latest_result(self, *, session_id, job_type):
        return self.latest


def _owner_session(client, registry, *, trading_enabled=True):
    client.app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=7,
        email="owner@example.com",
        role="user",
        trading_enabled=trading_enabled,
    )
    client.app.dependency_overrides[get_session_registry] = lambda: registry


def test_place_endpoint_returns_results(client):
    broker = FakeBroker()
    context = FakeContext(broker=broker)
    _owner_session(client, FakeRegistry(context))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner(_result())

    response = client.post(
        "/exit-candidates/place",
        json={
            "session_id": "SESSION_1",
            "trading_type": "SWING",
            "broker_connection_id": 11,
            "evaluated_at": "2026-01-01T00:00:00Z",
            "orders": [
                {
                    "candidate_id": "CAND-INFY-11",
                    "quantity": 10,
                    "trigger_price": 105.0,
                    "limit_price": 104.0,
                }
            ],
            "idempotency_key": "api-key-1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["results"][0]["status"] == "Success"
    assert payload["results"][0]["broker_order_id"] == "GTT-123"
    assert len(broker.place_calls) == 1


def test_place_endpoint_requires_trading_permission(client):
    context = FakeContext()
    _owner_session(client, FakeRegistry(context), trading_enabled=False)
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner(_result())

    response = client.post(
        "/exit-candidates/place",
        json={
            "session_id": "SESSION_1",
            "trading_type": "SWING",
            "evaluated_at": "2026-01-01T00:00:00Z",
            "orders": [{"candidate_id": "CAND-INFY-11", "quantity": 1, "trigger_price": 105.0}],
        },
    )

    assert response.status_code == 403


def test_place_endpoint_rejects_non_swing_trading_type(client):
    context = FakeContext()
    _owner_session(client, FakeRegistry(context))
    client.app.dependency_overrides[get_job_runner] = lambda: FakeJobRunner(_result())

    response = client.post(
        "/exit-candidates/place",
        json={
            "session_id": "SESSION_1",
            "trading_type": "LONG",
            "evaluated_at": "2026-01-01T00:00:00Z",
            "orders": [{"candidate_id": "CAND-INFY-11", "quantity": 1, "trigger_price": 105.0}],
        },
    )

    assert response.status_code == 409
    assert response.json()["error_code"] == "unsupported_trading_type"
