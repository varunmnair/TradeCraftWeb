"""Read-only order-state tests for Swing Exit evaluation."""

from __future__ import annotations

from core.services.exit_order_state import (
    BrokerSellState,
    ExitOrderStateService,
    derive_sellable_quantity,
)


class FakeBroker:
    def __init__(self, *, gtts=None, orders=None, gtt_error=None, order_error=None):
        self._gtts = gtts
        self._orders = orders
        self._gtt_error = gtt_error
        self._order_error = order_error
        self.gtt_calls = 0
        self.order_calls = 0

    def get_gtt_orders(self):
        self.gtt_calls += 1
        if self._gtt_error:
            raise RuntimeError(self._gtt_error)
        return self._gtts

    def get_orders(self):
        self.order_calls += 1
        if self._order_error:
            raise RuntimeError(self._order_error)
        return self._orders


def _gtt(*, gtt_id="G1", symbol="INFY", side="SELL", qty=40, trigger=95.0, status="active"):
    return {
        "id": gtt_id,
        "status": status,
        "condition": {
            "exchange": "NSE",
            "tradingsymbol": symbol,
            "trigger_values": [trigger],
        },
        "orders": [
            {
                "transaction_type": side,
                "quantity": qty,
                "price": trigger,
            }
        ],
    }


def _order(
    *,
    order_id="O1",
    symbol="INFY",
    side="SELL",
    qty=30,
    status="open",
    trigger=96.0,
):
    return {
        "order_id": order_id,
        "tradingsymbol": symbol,
        "exchange": "NSE",
        "transaction_type": side,
        "quantity": qty,
        "filled_quantity": 0,
        "pending_quantity": qty,
        "status": status,
        "trigger_price": trigger,
    }


def test_zerodha_sellable_uses_settled_quantity():
    sellable, reliable, details = derive_sellable_quantity(
        {"quantity": 100, "t1_quantity": 25}, "zerodha"
    )

    assert sellable == 100
    assert reliable is True
    assert details["source"] == "settled_quantity"


def test_upstox_sellable_uses_authorised_quantity():
    sellable, reliable, details = derive_sellable_quantity(
        {"quantity": 100, "authorised_quantity": 80, "used_quantity": 5}, "upstox"
    )

    assert sellable == 75
    assert reliable is True
    assert details["source"] == "upstox_authorised_quantity"


def test_explicit_broker_sellable_quantity_wins():
    sellable, reliable, _ = derive_sellable_quantity(
        {"quantity": 100, "sellable_quantity": 60}, "zerodha"
    )

    assert sellable == 60
    assert reliable is True


def test_missing_quantity_is_unreliable():
    sellable, reliable, details = derive_sellable_quantity({}, "zerodha")

    assert sellable is None
    assert reliable is False
    assert details["source"] == "quantity_missing"


def test_active_sell_gtt_reserves_quantity_and_exposes_trigger():
    service = ExitOrderStateService()
    state = service.load_state(FakeBroker(gtts=[_gtt()], orders=[]))
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert snapshot.sellable_quantity == 100
    assert snapshot.reserved_sell_quantity == 40
    assert snapshot.existing_sell_trigger == 95.0
    assert snapshot.order_state_reliable is True


def test_terminal_gtt_does_not_reserve_quantity():
    service = ExitOrderStateService()
    state = service.load_state(FakeBroker(gtts=[_gtt(status="cancelled")], orders=[]))
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert snapshot.reserved_sell_quantity == 0
    assert snapshot.existing_sell_trigger is None


def test_buy_gtt_is_ignored():
    service = ExitOrderStateService()
    state = service.load_state(FakeBroker(gtts=[_gtt(side="BUY")], orders=[]))
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert snapshot.reserved_sell_quantity == 0


def test_open_regular_sell_order_reserves_quantity():
    service = ExitOrderStateService()
    state = service.load_state(FakeBroker(gtts=[], orders=[_order()]))
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert snapshot.reserved_sell_quantity == 30
    assert snapshot.existing_sell_trigger == 96.0


def test_gtt_and_regular_order_are_deduplicated_by_id():
    service = ExitOrderStateService()
    state = service.load_state(
        FakeBroker(
            gtts=[_gtt(gtt_id="SAME")],
            orders=[_order(order_id="SAME"), _order(order_id="O2", qty=10)],
        )
    )
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert snapshot.reserved_sell_quantity == 50


def test_completed_sell_order_and_other_symbol_do_not_reserve():
    service = ExitOrderStateService()
    state = service.load_state(
        FakeBroker(
            gtts=[],
            orders=[
                _order(order_id="O1", status="complete"),
                _order(order_id="O2", symbol="TCS"),
                _order(order_id="O3", side="BUY"),
            ],
        )
    )
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert snapshot.reserved_sell_quantity == 0


def test_unknown_order_status_reserves_conservatively():
    service = ExitOrderStateService()
    state = service.load_state(FakeBroker(gtts=[], orders=[_order(status="some_new_status")]))
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert snapshot.reserved_sell_quantity == 30
    assert snapshot.order_state_reliable is True


def test_order_api_failure_fails_closed():
    service = ExitOrderStateService()
    state = service.load_state(FakeBroker(gtts=[], orders=[], order_error="boom"))
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert state.orders_state_reliable is False
    assert snapshot.order_state_reliable is False
    assert "order_api_unavailable" in state.errors


def test_gtt_api_failure_fails_closed():
    service = ExitOrderStateService()
    state = service.load_state(FakeBroker(gtts=[], orders=[], gtt_error="boom"))
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="zerodha",
    )

    assert state.gtt_state_reliable is False
    assert snapshot.order_state_reliable is False


def test_upstox_order_book_response_objects_are_normalized():
    class Response:
        data = [_order(order_id="UP1", qty=25)]

    class OrderApi:
        def get_order_book(self, version):  # required arg, like Upstox SDK
            assert version == "v2"
            return Response()

    class Broker:
        order_api = OrderApi()

        def get_gtt_orders(self):
            return []

    service = ExitOrderStateService()
    state = service.load_state(Broker())
    snapshot = service.snapshot(
        state=state,
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 100},
        broker_name="upstox",
    )

    assert state.orders_state_reliable is True
    assert snapshot.reserved_sell_quantity == 25


def test_empty_state_can_be_constructed_without_broker_reads():
    snapshot = ExitOrderStateService().snapshot(
        state=BrokerSellState(),
        holding={"tradingsymbol": "INFY", "exchange": "NSE", "quantity": 10},
        broker_name="zerodha",
    )

    assert snapshot.sellable_quantity == 10
    assert snapshot.reserved_sell_quantity == 0
    assert snapshot.order_state_reliable is False
