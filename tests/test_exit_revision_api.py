"""Phase 4 SELL revision API contracts and UI config regression tests."""

from __future__ import annotations

import pytest

from api.dependencies import get_current_user, get_placement_guard, get_session_registry
from api.routes import exit_candidates
from core.auth.context import UserContext
from core.ui_config_registry import BUILTIN_UI_PAGE_CONFIGS


class FakeContext:
    def __init__(self, *, connection_id=11, broker_name="zerodha"):
        self.session_id = "SESSION_1"
        self.broker_name = broker_name
        self.broker_user_id = "ACC1"
        self.trading_broker_connection_id = connection_id
        self.session_cache = None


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


class FakeGuard:
    def __init__(self):
        self.calls = []

    def replay_if_completed(self, **kwargs):  # noqa: ARG002
        return None


def _sign_in(client, registry, *, user_id=7, trading_enabled=True, active_connection_id=None):
    client.app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=user_id,
        email="owner@example.com",
        role="user",
        trading_enabled=trading_enabled,
        active_broker_connection_id=active_connection_id,
    )
    client.app.dependency_overrides[get_session_registry] = lambda: registry


def _protection_payload():
    return {
        "session_id": "SESSION_1",
        "broker": "zerodha",
        "broker_connection_id": 11,
        "generated_at": "2026-01-05T00:00:00Z",
        "rows": [
            {
                "gtt_id": "GTT-1",
                "symbol": "INFY",
                "exchange": "NSE",
                "protection_status": "REVISION_AVAILABLE",
                "protected_quantity": 100,
                "holding_quantity": 100,
                "unprotected_quantity": 0,
                "revision_available": True,
            }
        ],
        "warnings": [],
        "data_quality": "COMPLETE",
    }


def _review_payload():
    return {
        "status": "READY",
        "proposal": {
            "gtt_id": "GTT-1",
            "symbol": "INFY",
            "exchange": "NSE",
            "current_trigger": 105.0,
            "proposed_trigger": 107.0,
            "proposed_limit_price": 104.0,
            "revision_mode": "in_place",
        },
        "reasons": [],
        "reason_codes": [],
    }


def _confirm_payload():
    return {
        "status": "SUCCESS",
        "symbol": "INFY",
        "exchange": "NSE",
        "gtt_id": "GTT-1",
        "quantity": 100,
        "previous_trigger": 105.0,
        "requested_trigger": 107.0,
        "confirmed_trigger": 107.0,
        "revision_mode": "in_place",
        "broker_order_id": "GTT-1",
        "protection_status": "PROTECTED",
        "protection_lost": False,
        "message": "SELL GTT trigger raised.",
    }


# ---------------------------------------------------------------------------
# GET protection (read-only)
# ---------------------------------------------------------------------------
def test_sell_protection_is_read_only_and_does_not_require_trading(client, monkeypatch):
    registry = FakeRegistry(context=FakeContext())
    _sign_in(client, registry, trading_enabled=False)
    seen = {}

    def fake_protection(*, context):
        seen["context"] = context
        return _protection_payload()

    monkeypatch.setattr(exit_candidates._revision_service, "sell_protection", fake_protection)

    response = client.get("/exit-candidates/sell-protection?session_id=SESSION_1")

    assert response.status_code == 200
    body = response.json()
    assert body["data_quality"] == "COMPLETE"
    assert body["rows"][0]["protection_status"] == "REVISION_AVAILABLE"
    assert seen["context"].session_id == "SESSION_1"


def test_sell_protection_rejects_cross_connection_scope(client, monkeypatch):
    _sign_in(client, FakeRegistry(context=FakeContext(connection_id=11)))
    monkeypatch.setattr(
        exit_candidates._revision_service,
        "sell_protection",
        lambda *, context: _protection_payload(),
    )

    response = client.get(
        "/exit-candidates/sell-protection?session_id=SESSION_1&broker_connection_id=99"
    )

    assert response.status_code == 403
    assert response.json()["error_code"] == "BROKER_SCOPE_MISMATCH"


def test_sell_protection_requires_owned_session(client):
    _sign_in(client, FakeRegistry(error="Session owned by another user"))

    response = client.get("/exit-candidates/sell-protection?session_id=SESSION_1")

    assert response.status_code == 404
    assert response.json()["error_code"] == "session_not_found"


# ---------------------------------------------------------------------------
# POST review
# ---------------------------------------------------------------------------
def test_review_revision_requires_trading_permission(client, monkeypatch):
    called = {"review": 0}

    def fake_review(*, context, request):  # noqa: ARG001
        called["review"] += 1
        return _review_payload()

    monkeypatch.setattr(exit_candidates._revision_service, "review", fake_review)
    _sign_in(client, FakeRegistry(context=FakeContext()), trading_enabled=False)

    response = client.post(
        "/exit-candidates/review-revision",
        json={"session_id": "SESSION_1", "gtt_id": "GTT-1", "proposed_trigger": 107.0},
    )

    assert response.status_code == 403
    assert response.json()["error_code"] == "trading_disabled"
    assert called["review"] == 0


def test_review_revision_returns_validated_proposal(client, monkeypatch):
    captured = {}

    def fake_review(*, context, request):
        captured["request"] = request
        return _review_payload()

    monkeypatch.setattr(exit_candidates._revision_service, "review", fake_review)
    _sign_in(client, FakeRegistry(context=FakeContext()))

    response = client.post(
        "/exit-candidates/review-revision",
        json={
            "session_id": "SESSION_1",
            "gtt_id": "GTT-1",
            "proposed_trigger": 107.0,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "READY"
    assert body["proposal"]["proposed_trigger"] == 107.0
    assert captured["request"].gtt_id == "GTT-1"
    assert captured["request"].proposed_trigger == 107.0


def test_review_revision_maps_service_error(client, monkeypatch):
    from core.services.exit_revision_service import ExitRevisionError

    def fake_review(*, context, request):  # noqa: ARG001
        raise ExitRevisionError(
            "Trigger must be above the current trigger.",
            error_code="revision_rejected",
            http_status=409,
        )

    monkeypatch.setattr(exit_candidates._revision_service, "review", fake_review)
    _sign_in(client, FakeRegistry(context=FakeContext()))

    response = client.post(
        "/exit-candidates/review-revision",
        json={"session_id": "SESSION_1", "gtt_id": "GTT-1", "proposed_trigger": 100.0},
    )

    assert response.status_code == 409
    assert response.json()["error_code"] == "revision_rejected"


# ---------------------------------------------------------------------------
# POST revise
# ---------------------------------------------------------------------------
def test_revise_requires_trading_permission(client, monkeypatch):
    called = {"confirm": 0}

    def fake_confirm(**kwargs):  # noqa: ARG001
        called["confirm"] += 1
        return _confirm_payload()

    monkeypatch.setattr(exit_candidates._revision_service, "confirm", fake_confirm)
    _sign_in(client, FakeRegistry(context=FakeContext()), trading_enabled=False)

    response = client.post(
        "/exit-candidates/revise",
        json={"session_id": "SESSION_1", "gtt_id": "GTT-1", "proposed_trigger": 107.0},
    )

    assert response.status_code == 403
    assert called["confirm"] == 0


def test_revise_rejects_cross_connection_scope(client, monkeypatch):
    called = {"confirm": 0}

    def fake_confirm(**kwargs):  # noqa: ARG001
        called["confirm"] += 1
        return _confirm_payload()

    monkeypatch.setattr(exit_candidates._revision_service, "confirm", fake_confirm)
    _sign_in(client, FakeRegistry(context=FakeContext(connection_id=11)))

    response = client.post(
        "/exit-candidates/revise",
        json={
            "session_id": "SESSION_1",
            "broker_connection_id": 99,
            "gtt_id": "GTT-1",
            "proposed_trigger": 107.0,
        },
    )

    assert response.status_code == 403
    assert response.json()["error_code"] == "BROKER_SCOPE_MISMATCH"
    assert called["confirm"] == 0


def test_revise_returns_result_and_passes_idempotency_context(client, monkeypatch):
    captured = {}

    def fake_confirm(**kwargs):
        captured.update(kwargs)
        return _confirm_payload()

    monkeypatch.setattr(exit_candidates._revision_service, "confirm", fake_confirm)
    _sign_in(client, FakeRegistry(context=FakeContext()))
    guard = FakeGuard()
    client.app.dependency_overrides[get_placement_guard] = lambda: guard

    response = client.post(
        "/exit-candidates/revise",
        headers={"Idempotency-Key": "client-key-1"},
        json={
            "session_id": "SESSION_1",
            "broker_connection_id": 11,
            "gtt_id": "GTT-1",
            "proposed_trigger": 107.0,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "SUCCESS"
    assert body["confirmed_trigger"] == 107.0
    assert body["protection_status"] == "PROTECTED"
    assert captured["idempotency_key"] == "client-key-1"
    assert captured["guard_context"]["broker_connection_id"] == 11
    assert captured["placement_guard"] is guard
    assert captured["user_id"] == 7


def test_revise_maps_duplicate_idempotency_conflict(client, monkeypatch):
    from core.services.placement_guard import PlacementConflictError

    def fake_confirm(**kwargs):  # noqa: ARG001
        raise PlacementConflictError("Idempotency key was already used.")

    monkeypatch.setattr(exit_candidates._revision_service, "confirm", fake_confirm)
    _sign_in(client, FakeRegistry(context=FakeContext()))

    response = client.post(
        "/exit-candidates/revise",
        json={
            "session_id": "SESSION_1",
            "gtt_id": "GTT-1",
            "proposed_trigger": 107.0,
            "idempotency_key": "dup-key",
        },
    )

    assert response.status_code == 409
    assert response.json()["error_code"] == "duplicate_revision"


def test_revise_refreshes_session_gtt_cache_after_success(client, monkeypatch):
    class Cache:
        def __init__(self):
            self.refreshes = 0

        def refresh_gtt_cache(self):
            self.refreshes += 1

    context = FakeContext()
    context.session_cache = Cache()
    monkeypatch.setattr(
        exit_candidates._revision_service,
        "confirm",
        lambda **kwargs: _confirm_payload(),  # noqa: ARG005
    )
    _sign_in(client, FakeRegistry(context=context))

    response = client.post(
        "/exit-candidates/revise",
        json={"session_id": "SESSION_1", "gtt_id": "GTT-1", "proposed_trigger": 107.0},
    )

    assert response.status_code == 200
    assert context.session_cache.refreshes == 1


# ---------------------------------------------------------------------------
# UI config
# ---------------------------------------------------------------------------
def _columns(page_id):
    return {column["id"]: column for column in BUILTIN_UI_PAGE_CONFIGS[page_id]["columns"]}


def test_sell_orders_config_exposes_protection_and_revision_columns():
    config = BUILTIN_UI_PAGE_CONFIGS["orders_sell"]
    columns = _columns("orders_sell")

    assert {"Suggested Trigger", "Protection Status", "ATR"} <= set(columns)
    assert columns["Protection Status"]["required"] is True
    assert columns["Protection Status"]["mobilePrimary"] is True
    assert columns["Suggested Trigger"]["mobilePrimary"] is True
    assert columns["ATR"]["mobileDetail"] is True
    assert set(config["mobilePrimaryFields"]) == {
        "Symbol",
        "LTP",
        "Trigger Price",
        "Protection Status",
        "Suggested Trigger",
    }
    assert {"Qty", "ATR", "GTT ID", "Unprotected Qty"} <= set(config["mobileDetailFields"])


def test_sell_orders_config_preserves_mandatory_identity_and_safety_fields():
    columns = _columns("orders_sell")

    for field in ("Symbol", "Qty", "Trigger Price", "Protection Status", "Status", "GTT ID"):
        assert columns[field]["required"] is True, field


def test_buy_orders_config_is_unchanged_by_revision_columns():
    columns = _columns("orders_buy")

    assert "Suggested Trigger" not in columns
    assert "Protection Status" not in columns
    assert {"Symbol", "Status", "Trigger Price"} <= set(columns)
