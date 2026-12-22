"""Phase 2: reconciliation API authentication and response contract."""

from __future__ import annotations

from api.dependencies import get_current_user, get_session_registry
from core.auth.context import UserContext
from db.models import UserTrade

USER_ID = 90333
OTHER_USER_ID = 90334

_DEFAULT_HOLDINGS = object()


class FakeCache:
    def __init__(self, holdings):
        self._holdings = holdings
        self.last_refreshed = 0

    def get_holdings(self):
        return self._holdings


class FakeContext:
    session_id = "SESSION_1"
    broker_name = "zerodha"
    broker_user_id = "ACC1"

    def __init__(self, holdings):
        self.session_cache = FakeCache(holdings)


class FakeRegistry:
    def __init__(self, owner_user_id, holdings=_DEFAULT_HOLDINGS):
        self.owner_user_id = owner_user_id
        self.last_user = None
        self.holdings = (
            [{"symbol": "INFY", "exchange": "NSE", "quantity": 10, "t1_quantity": 0}]
            if holdings is _DEFAULT_HOLDINGS
            else holdings
        )

    def require_access(self, session_id, user):
        self.last_user = user
        if user.user_id != self.owner_user_id:
            raise ValueError("Session owned by another user")
        return FakeContext(self.holdings)


def seed_trade(db_session, *, user_id=USER_ID, account="ACC1", trade_id="T1"):
    db_session.add(
        UserTrade(
            user_id=user_id,
            broker="zerodha",
            broker_account_id=account,
            symbol="INFY",
            trade_date="2025-01-02",
            side="BUY",
            quantity=10,
            price=1500,
            trade_id=trade_id,
            execution_identity=f"bid:{trade_id}",
            identity_confidence="broker_execution_id",
            ownership_status="VERIFIED",
            source="zerodha_csv",
        )
    )
    db_session.flush()


def test_reconciliation_requires_session_ownership(db_session, client):
    seed_trade(db_session)
    registry = FakeRegistry(owner_user_id=USER_ID)
    client.app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=OTHER_USER_ID, email="other@example.com", role="user"
    )
    client.app.dependency_overrides[get_session_registry] = lambda: registry

    response = client.get("/trade-history/SESSION_1/reconciliation")

    assert response.status_code == 403
    assert registry.last_user.user_id == OTHER_USER_ID


def test_reconciliation_returns_structured_result(db_session, client):
    seed_trade(db_session)
    client.app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=USER_ID, email="owner@example.com", role="user"
    )
    client.app.dependency_overrides[get_session_registry] = lambda: FakeRegistry(
        owner_user_id=USER_ID
    )

    response = client.get("/trade-history/SESSION_1/reconciliation")

    assert response.status_code == 200
    payload = response.json()
    assert payload["session_id"] == "SESSION_1"
    assert payload["broker_account"] == "ACC1"
    assert payload["total_holdings"] == 1
    assert payload["matched_holdings"] == 1
    assert payload["overall_status"] == "COMPLETE"
    assert payload["reliability"] == "VERIFIED"
    assert payload["coverage_pct"] == 100.0
    assert payload["symbols"][0]["symbol"] == "INFY"
    assert payload["symbols"][0]["status"] == "MATCHED"


def test_reconciliation_scopes_trades_to_session_account(db_session, client):
    # A different account's execution must never leak into this session.
    seed_trade(db_session, account="OTHER_ACCOUNT", trade_id="OTHER")
    client.app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=USER_ID, email="owner@example.com", role="user"
    )
    client.app.dependency_overrides[get_session_registry] = lambda: FakeRegistry(
        owner_user_id=USER_ID
    )

    response = client.get("/trade-history/SESSION_1/reconciliation")

    assert response.status_code == 200
    payload = response.json()
    assert payload["symbols"][0]["status"] == "MISSING"
    assert payload["symbols"][0]["historical_net_quantity"] == 0
    assert payload["overall_status"] == "EMPTY"


def _set_owner_session(client, registry):
    client.app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=USER_ID, email="owner@example.com", role="user"
    )
    client.app.dependency_overrides[get_session_registry] = lambda: registry


def test_reconciliation_returns_partial_coverage_and_symbol_statuses(db_session, client):
    seed_trade(db_session)
    holdings = [
        {"symbol": "INFY", "exchange": "NSE", "quantity": 10, "t1_quantity": 0},
        {"symbol": "TCS", "exchange": "NSE", "quantity": 5, "t1_quantity": 0},
    ]
    _set_owner_session(client, FakeRegistry(USER_ID, holdings=holdings))

    response = client.get("/trade-history/SESSION_1/reconciliation")

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_status"] == "PARTIAL"
    assert payload["total_holdings"] == 2
    assert payload["matched_holdings"] == 1
    assert payload["missing_holdings"] == 1
    assert payload["coverage_pct"] == 50.0
    by_symbol = {entry["symbol"]: entry for entry in payload["symbols"]}
    assert by_symbol["INFY"]["status"] == "MATCHED"
    assert by_symbol["TCS"]["status"] == "MISSING"
    assert by_symbol["INFY"]["exchange"] == "NSE"


def test_reconciliation_zero_holdings_returns_empty_contract(db_session, client):
    _set_owner_session(client, FakeRegistry(USER_ID, holdings=[]))

    response = client.get("/trade-history/SESSION_1/reconciliation")

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_status"] == "EMPTY"
    assert payload["total_holdings"] == 0
    assert payload["matched_holdings"] == 0
    assert payload["symbols"] == []
    assert "no_holdings" in payload["warnings"]


def test_reconciliation_missing_holdings_snapshot_is_not_verified(db_session, client, monkeypatch):
    _set_owner_session(client, FakeRegistry(USER_ID, holdings=None))
    monkeypatch.setattr("api.routes.trade_history._load_holdings", lambda context: None)

    response = client.get("/trade-history/SESSION_1/reconciliation")

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_status"] == "NOT_VERIFIED"
    assert payload["reliability"] == "NOT_VERIFIED"
    assert "holdings_unavailable" in payload["warnings"]


def test_reconciliation_empty_trade_history_is_not_complete(db_session, client):
    _set_owner_session(client, FakeRegistry(USER_ID))

    response = client.get("/trade-history/SESSION_1/reconciliation")

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_status"] == "EMPTY"
    assert payload["matched_holdings"] == 0
    assert payload["missing_holdings"] == 1
    assert payload["symbols"][0]["status"] == "MISSING"
