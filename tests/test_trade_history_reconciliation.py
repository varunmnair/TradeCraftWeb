"""Phase 2: trade history reconciliation against current holdings."""

from __future__ import annotations

from core.services.trade_history_reconciliation import (
    OVERALL_COMPLETE,
    OVERALL_EMPTY,
    OVERALL_NOT_VERIFIED,
    OVERALL_PARTIAL,
    RELIABILITY_NOT_VERIFIED,
    RELIABILITY_REVIEW_REQUIRED,
    RELIABILITY_VERIFIED,
    STATUS_MATCHED,
    STATUS_MISMATCHED,
    STATUS_MISSING,
    STATUS_NOT_VERIFIED,
    TradeHistoryReconciliationService,
)


def make_trade(
    *,
    symbol="INFY",
    side="BUY",
    quantity=10,
    trade_date="2025-01-02",
    trade_id="T1",
    identity_confidence="broker_execution_id",
    ownership_status="VERIFIED",
    execution_time=None,
):
    return {
        "symbol": symbol,
        "side": side,
        "quantity": quantity,
        "price": 100.0,
        "trade_date": trade_date,
        "trade_id": trade_id,
        "order_id": None,
        "order_execution_time": execution_time,
        "execution_identity": f"bid:{trade_id}" if trade_id else "fp:abc",
        "identity_confidence": identity_confidence,
        "ownership_status": ownership_status,
    }


def holding(symbol="INFY", quantity=10, t1=0, exchange="NSE"):
    return {
        "symbol": symbol,
        "exchange": exchange,
        "quantity": quantity,
        "t1_quantity": t1,
    }


def reconcile(holdings, trades, account="ACC1"):
    return TradeHistoryReconciliationService().reconcile(
        user_id=1,
        broker="zerodha",
        broker_account_id=account,
        holdings=holdings,
        trades=trades,
        session_id="S1",
    )


class TestQuantityReconciliation:
    def test_matched_holding_is_complete(self):
        result = reconcile([holding()], [make_trade()])

        assert result["overall_status"] == OVERALL_COMPLETE
        assert result["reliability"] == RELIABILITY_VERIFIED
        assert result["matched_holdings"] == 1
        assert result["coverage_pct"] == 100.0
        assert result["symbols"][0]["status"] == STATUS_MATCHED
        assert result["symbols"][0]["quantity_difference"] == 0

    def test_mismatched_quantity_is_partial(self):
        result = reconcile([holding(quantity=12)], [make_trade(quantity=10)])

        entry = result["symbols"][0]
        assert result["overall_status"] == OVERALL_PARTIAL
        assert result["reliability"] == RELIABILITY_REVIEW_REQUIRED
        assert entry["status"] == STATUS_MISMATCHED
        assert entry["historical_net_quantity"] == 10
        assert entry["quantity_difference"] == 2
        assert any("quantity_mismatch" in warning for warning in result["warnings"])

    def test_holding_without_trades_is_missing(self):
        result = reconcile(
            [holding(), holding(symbol="TCS", quantity=5)],
            [make_trade()],
        )

        assert result["matched_holdings"] == 1
        assert result["missing_holdings"] == 1
        assert result["overall_status"] == OVERALL_PARTIAL
        assert any("missing_trade_history:TCS" in w for w in result["warnings"])

    def test_history_without_holding_is_reported_as_closed_or_extra(self):
        result = reconcile(
            [holding()],
            [make_trade(), make_trade(symbol="WIPRO", trade_id="T2")],
        )

        assert result["extra_trade_symbols"] == ["WIPRO"]
        assert any(
            "trade_history_without_current_holding:WIPRO" in warning
            for warning in result["warnings"]
        )

    def test_net_quantity_combines_buys_and_sells(self):
        trades = [
            make_trade(side="BUY", quantity=25, trade_id="T1"),
            make_trade(side="SELL", quantity=10, trade_id="T2"),
            make_trade(side="SELL", quantity=5, trade_id="T3"),
        ]
        result = reconcile([holding(quantity=10)], trades)

        entry = result["symbols"][0]
        assert entry["status"] == STATUS_MATCHED
        assert entry["historical_net_quantity"] == 10
        assert entry["buy_quantity"] == 25
        assert entry["sell_quantity"] == 15

    def test_matching_net_quantity_does_not_imply_verified_reliability(self):
        # A sell-before-buy sequence means acquisition history is incomplete,
        # even though the final net quantity happens to match.
        trades = [
            make_trade(side="SELL", quantity=20, trade_id="T1"),
            make_trade(side="BUY", quantity=30, trade_id="T2"),
        ]
        result = reconcile([holding(quantity=10)], trades)

        entry = result["symbols"][0]
        assert entry["status"] == STATUS_MATCHED
        assert entry["reliability"] == RELIABILITY_REVIEW_REQUIRED
        assert result["reliability"] == RELIABILITY_REVIEW_REQUIRED
        assert result["overall_status"] == OVERALL_PARTIAL
        assert any("sell_exceeds_buy_quantity" in w for w in result["warnings"])

    def test_corporate_action_or_transfer_is_flagged(self):
        result = reconcile([holding(quantity=5)], [make_trade(quantity=10)])

        assert result["symbols"][0]["status"] == STATUS_MISMATCHED
        assert any(
            "possible_corporate_action_or_transfer:INFY" in warning
            for warning in result["warnings"]
        )


class TestT1AndHistoryWindow:
    def test_holding_quantity_includes_t1_without_double_counting(self):
        result = reconcile([holding(quantity=10, t1=5)], [make_trade(quantity=15)])

        entry = result["symbols"][0]
        assert entry["settled_quantity"] == 10
        assert entry["t1_quantity"] == 5
        assert entry["holding_quantity"] == 15
        assert entry["status"] == STATUS_MATCHED

    def test_missing_t1_is_treated_as_zero(self):
        result = reconcile(
            [{"symbol": "INFY", "exchange": "NSE", "quantity": 10}],
            [make_trade(quantity=10)],
        )
        assert result["symbols"][0]["t1_quantity"] == 0
        assert result["symbols"][0]["status"] == STATUS_MATCHED

    def test_history_older_than_400_days_is_included(self):
        result = reconcile(
            [holding(quantity=10)],
            [make_trade(trade_date="2019-01-02")],
        )
        assert result["symbols"][0]["status"] == STATUS_MATCHED
        assert result["symbols"][0]["historical_net_quantity"] == 10

    def test_symbol_suffix_is_normalized_for_matching(self):
        result = reconcile(
            [holding(symbol="INFY-EQ")],
            [make_trade(symbol="INFY")],
        )
        assert result["symbols"][0]["symbol"] == "INFY"
        assert result["symbols"][0]["status"] == STATUS_MATCHED


class TestReliability:
    def test_fingerprint_identity_is_not_verified(self):
        result = reconcile(
            [holding()],
            [
                make_trade(
                    trade_id=None,
                    identity_confidence="fingerprint",
                )
            ],
        )

        entry = result["symbols"][0]
        assert entry["status"] == STATUS_NOT_VERIFIED
        assert "fingerprint_execution_identity" in entry["reason"]
        assert result["overall_status"] == OVERALL_PARTIAL
        assert result["reliability"] == RELIABILITY_REVIEW_REQUIRED

    def test_ambiguous_identity_is_not_verified(self):
        result = reconcile(
            [holding()],
            [make_trade(identity_confidence="ambiguous")],
        )
        entry = result["symbols"][0]
        assert entry["status"] == STATUS_NOT_VERIFIED
        assert "ambiguous_execution_identity" in entry["reason"]
        assert result["reliability"] == RELIABILITY_REVIEW_REQUIRED

    def test_legacy_unverified_ownership_is_not_verified(self):
        result = reconcile(
            [holding()],
            [make_trade(ownership_status="LEGACY_UNVERIFIED")],
        )
        entry = result["symbols"][0]
        assert entry["status"] == STATUS_NOT_VERIFIED
        assert "legacy_unverified_ownership" in entry["reason"]

    def test_missing_execution_identity_is_not_verified(self):
        result = reconcile(
            [holding()],
            [make_trade(identity_confidence=None)],
        )
        assert result["symbols"][0]["status"] == STATUS_NOT_VERIFIED
        assert "missing_execution_identity" in result["symbols"][0]["reason"]


class TestOverallCompleteness:
    def test_empty_trade_history_reports_empty_overall(self):
        result = reconcile([holding()], [])

        assert result["overall_status"] == OVERALL_EMPTY
        assert result["reliability"] == RELIABILITY_NOT_VERIFIED
        assert result["matched_holdings"] == 0
        assert result["missing_holdings"] == 1
        assert result["coverage_pct"] == 0.0
        assert result["symbols"][0]["status"] == STATUS_MISSING

    def test_zero_holdings_is_handled_explicitly(self):
        result = reconcile([], [])

        assert result["overall_status"] == OVERALL_EMPTY
        assert result["total_holdings"] == 0
        assert result["coverage_pct"] == 0.0
        assert "no_holdings" in result["warnings"]

    def test_missing_holdings_snapshot_is_not_verified(self):
        result = reconcile(None, [make_trade()])

        assert result["overall_status"] == OVERALL_NOT_VERIFIED
        assert result["reliability"] == RELIABILITY_NOT_VERIFIED
        assert "holdings_unavailable" in result["warnings"]

    def test_partial_when_one_of_two_holdings_matches(self):
        result = reconcile(
            [holding(), holding(symbol="TCS", quantity=5)],
            [make_trade()],
        )

        assert result["overall_status"] == OVERALL_PARTIAL
        assert result["total_holdings"] == 2
        assert result["matched_holdings"] == 1
        assert result["missing_holdings"] == 1
        assert result["coverage_pct"] == 50.0

    def test_complete_requires_all_holdings_and_reliability(self):
        result = reconcile(
            [holding(), holding(symbol="TCS", quantity=5)],
            [
                make_trade(),
                make_trade(symbol="TCS", quantity=5, trade_id="T2"),
            ],
        )
        assert result["overall_status"] == OVERALL_COMPLETE
        assert result["reliability"] == RELIABILITY_VERIFIED
        assert result["coverage_pct"] == 100.0
