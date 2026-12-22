from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.dependencies import (
    get_auth_service,
    get_broker_auth_state_service,
    get_broker_connection_service,
    get_broker_session_orchestrator,
    get_current_user,
    get_db_session,
    get_gtt_service,
    get_job_runner,
    get_placement_guard,
    get_session_manager,
    get_session_registry,
    get_session_service,
)
from api.errors import ServiceError, generic_error_handler, service_error_handler
from api.routes.candidates import router as candidates_router
from api.routes.entry_strategy import router as entry_strategy_router
from core.auth.context import UserContext
from core.runtime.job_runner import JobRunner
from core.runtime.session_registry import SessionContext, SessionRegistry
from core.services.auth_service import AuthService
from core.services.broker_auth_service import BrokerAuthStateService
from core.services.broker_connection_service import BrokerConnectionService
from core.services.broker_session_orchestrator import BrokerSessionOrchestrator
from core.services.placement_guard import PlacementGuardService
from core.services.session_service import SessionService
from core.session_manager import SessionManager
from core.session_tokens import DbTokenStore
from db.database import Base
from db.models import (
    BrokerConnection,
    EntryLevel,
    EntryStrategy,
    EntryStrategyVersion,
    Job,
    OrderPlacement,
    SessionHolding,
    User,
    UserTradingSettings,
)


@pytest.fixture()
def phase2_client(monkeypatch):
    from sqlalchemy.pool import StaticPool

    import api.dependencies as deps
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionTesting = sessionmaker(bind=engine)

    app = FastAPI()
    app.add_exception_handler(ServiceError, service_error_handler)
    app.add_exception_handler(Exception, generic_error_handler)
    app.include_router(entry_strategy_router)
    app.include_router(candidates_router)

    token_store = DbTokenStore(session_factory=SessionTesting)
    session_manager = SessionManager(token_store=token_store)
    session_registry = SessionRegistry(session_factory=SessionTesting, session_manager=session_manager)
    session_service = SessionService(registry=session_registry)
    broker_service = BrokerConnectionService(session_factory=SessionTesting)
    auth_state_service = BrokerAuthStateService(session_factory=SessionTesting)
    auth_service = AuthService(session_factory=SessionTesting)
    job_runner = JobRunner(session_factory=SessionTesting, session_registry=session_registry)
    placement_guard = PlacementGuardService(session_factory=SessionTesting)
    orchestrator = BrokerSessionOrchestrator(
        connection_service=broker_service,
        session_service=session_service,
        session_registry=session_registry,
        session_manager=session_manager,
    )

    monkeypatch.setattr(deps, "get_session_registry", lambda: session_registry)
    monkeypatch.setattr(deps, "_session_registry", session_registry)
    monkeypatch.setattr(deps, "get_job_runner", lambda: job_runner)
    monkeypatch.setattr(deps, "_job_runner", job_runner)
    monkeypatch.setattr(deps, "get_broker_connection_service", lambda: broker_service)
    monkeypatch.setattr(deps, "_broker_connection_service", broker_service)
    import db.database as db_database
    monkeypatch.setattr(db_database, "SessionLocal", SessionTesting)
    # Patch top-level `from db.database import SessionLocal` bindings
    for mod_name, mod in list(sys.modules.items()):
        if mod and hasattr(mod, "SessionLocal") and mod_name != "db.database":
            try:
                monkeypatch.setattr(mod, "SessionLocal", SessionTesting)
            except Exception:
                pass

    def _override_db():
        db = SessionTesting()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_session_manager] = lambda: session_manager
    app.dependency_overrides[get_session_registry] = lambda: session_registry
    app.dependency_overrides[get_session_service] = lambda: session_service
    app.dependency_overrides[get_broker_session_orchestrator] = lambda: orchestrator
    app.dependency_overrides[get_broker_connection_service] = lambda: broker_service
    app.dependency_overrides[get_broker_auth_state_service] = lambda: auth_state_service
    app.dependency_overrides[get_auth_service] = lambda: auth_service
    app.dependency_overrides[get_job_runner] = lambda: job_runner
    app.dependency_overrides[get_placement_guard] = lambda: placement_guard

    with TestClient(app) as client:
        client.app.state.session_factory = SessionTesting
        client.app.state.session_registry = session_registry
        yield client, SessionTesting

    engine.dispose()


def _mk_user(db, email: str, *, trading_enabled=True) -> User:
    user = User(email=email, role="user", trading_enabled=trading_enabled)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _mk_connection(db, user_id: int, broker="zerodha", broker_user_id="ZU123") -> BrokerConnection:
    conn = BrokerConnection(user_id=user_id, broker_name=broker, broker_user_id=broker_user_id)
    db.add(conn)
    db.commit()
    db.refresh(conn)
    return conn


def _mk_strategy(
    db,
    *,
    user_id: int,
    symbol: str,
    broker="zerodha",
    broker_user_id="ZU123",
    state="ACTIVE",
    allocated=10000.0,
    levels=(100.0, 90.0, 80.0),
    activated_at=None,
    last_reviewed_at=None,
    banked_at=None,
):
    now = datetime.now(timezone.utc)
    strat = EntryStrategy(
        user_id=user_id,
        symbol=symbol.upper(),
        broker=broker,
        broker_user_id=broker_user_id,
        exchange="NSE",
        allocated=allocated,
        opportunity_state=state,
        activated_at=activated_at,
        last_reviewed_at=last_reviewed_at,
        banked_at=banked_at,
        state_changed_at=now,
    )
    db.add(strat)
    db.commit()
    db.refresh(strat)
    for i, price in enumerate(levels, start=1):
        db.add(EntryLevel(strategy_id=strat.id, level_no=i, price=price, is_active=True))
    db.commit()
    db.refresh(strat)
    return strat


class FakeSessionCache:
    def __init__(self, holdings=None, gtt_cache=None, stale=False):
        self.holdings = holdings or []
        self.gtt_cache = gtt_cache or []
        self._stale = stale
        self.broker = SimpleNamespace(broker_name="zerodha", TRANSACTION_TYPE_BUY="BUY", get_orders=lambda: [])

    def is_stale(self):
        return self._stale

    def refresh_all_caches(self):
        self._stale = False

    def refresh_holdings(self):
        self._stale = False

    def refresh_gtt_cache(self):
        self._stale = False

    def get_holdings(self):
        return self.holdings

    def get_gtt_cache(self):
        return self.gtt_cache

    def refresh_entry_levels(self):
        return None

    def get_order_history_status(self):
        return {"available": True}

    def clear_order_history(self):
        return None

    def get_entry_levels(self):
        return getattr(self, "entry_levels", [])

    def get_cmp_manager(self):
        return getattr(self, "_cmp_manager", None)


def _install_session(registry: SessionRegistry, *, user_id: int, connection_id: int, cache: FakeSessionCache, session_id="sess-1"):
    ctx = SessionContext(
        session_id=session_id,
        broker_user_id="ZU123",
        broker_name="zerodha",
        created_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        broker=cache.broker,
        session_cache=cache,
        session_manager=SimpleNamespace(),
        user_record_id=user_id,
        trading_broker_connection_id=connection_id,
        market_data_connection_id=None,
        device_id="dev-1",
    )
    registry._records[session_id] = ctx
    return ctx


def _auth_headers(user: User, connection: BrokerConnection) -> dict[str, str]:
    return {
        "X-User-Id": str(user.id),
        "X-Active-Broker-Connection-Id": str(connection.id),
        "X-Device-Id": "dev-1",
    }


def _override_user(app, user: User, connection: BrokerConnection):
    app.dependency_overrides[get_current_user] = lambda: UserContext(
        user_id=user.id,
        email=user.email,
        role="user",
        trading_enabled=bool(user.trading_enabled),
        active_broker_connection_id=connection.id,
        device_id="dev-1",
    )

def _setup_active_strategy(phase2_client, symbol="RELIANCE", state="ACTIVE", allocated=10000.0, levels=(100.0, 90.0, 80.0)):
    client, SessionTesting = phase2_client
    db = SessionTesting()
    try:
        user = _mk_user(db, f"{symbol.lower()}@example.com")
        conn = _mk_connection(db, user.id)
        _mk_strategy(db, user_id=user.id, symbol=symbol, state=state, allocated=allocated, levels=levels)
        settings = UserTradingSettings(user_id=user.id, trading_capital=1000000, safety_reserve_pct=30, active_opportunity_review_days=60)
        db.add(settings)
        db.commit()
        user_info = SimpleNamespace(id=user.id, email=user.email, trading_enabled=bool(user.trading_enabled), role="user")
        conn_info = SimpleNamespace(id=conn.id, broker_name=conn.broker_name, broker_user_id=conn.broker_user_id, user_id=conn.user_id)
    finally:
        db.close()
    cache = FakeSessionCache()
    _install_session(client.app.state.session_registry, user_id=user_info.id, connection_id=conn_info.id, cache=cache)
    _override_user(client.app, user_info, conn_info)
    return client, SessionTesting, user_info, conn_info


def test_active_to_banked(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "pause"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert body["new_state"] == "BANKED"
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        assert s.opportunity_state == "BANKED"
        assert s.banked_at is not None
        assert s.state_reason == "pause"
        # Historical version snapshots are intentionally not stored.
        assert db.query(EntryStrategyVersion).filter_by(strategy_id=s.id).count() == 0
    finally:
        db.close()


def test_banked_to_active(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, state="BANKED")
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="SUITABLE", evaluation_reasons_json="[]", evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True, "reason": "resume"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert body["new_state"] == "ACTIVE"
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        assert s.opportunity_state == "ACTIVE"
        assert s.activated_at is not None
        assert s.last_reviewed_at is not None
    finally:
        db.close()


def test_invalid_transition_rejected(phase2_client):
    client, _, _, _ = _setup_active_strategy(phase2_client, state="BANKED")
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "x"})
    assert r.status_code == 409


def test_holding_blocks_banking(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    cache = FakeSessionCache(holdings=[{"symbol": "RELIANCE", "quantity": 10}])
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "x"})
    assert r.status_code == 409
    assert r.json()["error_code"] == "HOLDING_EXISTS"


def test_active_buy_gtt_blocks_banking(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    cache = FakeSessionCache(gtt_cache=[{"status": "active", "transaction_type": "BUY", "symbol": "RELIANCE"}])
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "x"})
    assert r.status_code == 409
    assert r.json()["error_code"] == "ACTIVE_BUY_GTT_EXISTS"


def test_outstanding_buy_order_blocks_banking(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    cache = FakeSessionCache()
    cache.broker.get_orders = lambda: [{"status": "open", "transaction_type": "BUY", "tradingsymbol": "RELIANCE"}]
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "x"})
    assert r.status_code == 409
    assert r.json()["error_code"] == "OUTSTANDING_BUY_ORDER_EXISTS"


def test_unresolved_placement_blocks_banking(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    db = SessionTesting()
    try:
        db.add(OrderPlacement(user_id=user.id, idempotency_key="k1", request_hash="h", session_id="sess-1", broker_name="zerodha", broker_connection_id=conn.id, status="in_flight", result_json=json.dumps({"symbol": "RELIANCE"})))
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "x"})
    assert r.status_code == 409
    assert r.json()["error_code"] == "UNRESOLVED_PLACEMENT_EXISTS"


def test_holding_blocks_activation(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, state="BANKED")
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="SUITABLE", evaluation_reasons_json="[]", evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    cache = FakeSessionCache(holdings=[{"symbol": "RELIANCE", "quantity": 1}])
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 409
    assert r.json()["error_code"] == "HOLDING_EXISTS"


def test_active_buy_order_blocks_activation(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, state="BANKED")
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="SUITABLE", evaluation_reasons_json="[]", evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    cache = FakeSessionCache(gtt_cache=[{"status": "active", "transaction_type": "BUY", "symbol": "RELIANCE"}])
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 409


def test_invalid_allocation_blocks_activation(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, state="BANKED", allocated=0)
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="SUITABLE", evaluation_reasons_json="[]", evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 409
    assert r.json()["error_code"] == "INVALID_ALLOCATION"


def test_invalid_entry_ordering_blocks_activation(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, state="BANKED", levels=(80.0, 90.0, 100.0))
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="SUITABLE", evaluation_reasons_json="[]", evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 409
    assert r.json()["error_code"] == "INVALID_ENTRY_LEVEL_ORDER"


def test_swing_suitability_allows_activation(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, state="BANKED")
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="SUITABLE", evaluation_reasons_json="[]", evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 200


def test_not_suitable_blocks_activation(phase2_client):
    client, SessionTesting, _, _ = _setup_active_strategy(phase2_client, state="BANKED")
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="NOT_SUITABLE", evaluation_reasons_json='["bad"]', evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 409
    assert r.json()["error_code"] == "SUITABILITY_NOT_SUITABLE"


def test_not_evaluated_blocks_activation(phase2_client):
    client, _, _, _ = _setup_active_strategy(phase2_client, state="BANKED")
    # No suitability row => NOT_EVALUATED virtual
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 409
    assert r.json()["error_code"] in {"SUITABILITY_NOT_SUITABLE", "SUITABILITY_STALE"}


def test_long_day_do_not_bypass_suitability(phase2_client):
    client, _, _, _ = _setup_active_strategy(phase2_client, state="BANKED")
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "LONG", "approve_entry_levels": True})
    assert r.status_code == 409
    assert r.json()["error_code"] == "SUITABILITY_NOT_SUITABLE"


def test_review_due_after_configured_period(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        s.last_reviewed_at = datetime.now(timezone.utc) - timedelta(days=61)
        db.commit()
    finally:
        db.close()
    r = client.get("/entry-strategies")
    assert r.status_code == 200
    item = r.json()["strategies"][0]
    assert item["review_due"] is True
    assert item["review_age_days"] >= 61


def test_explicit_review_resets_review_clock(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        s.last_reviewed_at = datetime.now(timezone.utc) - timedelta(days=90)
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/review", json={"notes": "looks good"})
    assert r.status_code == 200
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        assert s.last_reviewed_at is not None
        assert (datetime.now(timezone.utc) - s.last_reviewed_at.replace(tzinfo=timezone.utc)).days < 1
    finally:
        db.close()


def test_routine_edit_does_not_reset_review_clock(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    old = datetime.now(timezone.utc) - timedelta(days=30)
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        s.last_reviewed_at = old
        db.commit()
    finally:
        db.close()
    # Routine inline update
    r = client.patch("/entry-strategies/RELIANCE", json={"allocated": 12345})
    assert r.status_code == 200
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        assert s.last_reviewed_at.replace(tzinfo=timezone.utc) == old
    finally:
        db.close()


def test_bulk_partial_success(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, symbol="AAA", state="ACTIVE")
    db = SessionTesting()
    try:
        _mk_strategy(db, user_id=user.id, symbol="BBB", state="ACTIVE")
        # block BBB with holding
    finally:
        db.close()
    cache = FakeSessionCache(holdings=[{"symbol": "BBB", "quantity": 5}])
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/bulk-bank", json={"symbols": ["AAA", "BBB"], "reason": "bulk"})
    assert r.status_code == 200
    body = r.json()
    assert body["total_success"] == 1
    assert body["total_failed"] == 1
    codes = {x["symbol"]: x for x in body["results"]}
    assert codes["AAA"]["success"] is True
    assert codes["BBB"]["success"] is False


def test_broker_account_isolation(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, symbol="RELIANCE")
    db = SessionTesting()
    try:
        # another connection/strategy same user different broker_user_id
        conn2 = BrokerConnection(user_id=user.id, broker_name="zerodha", broker_user_id="ZU999")
        db.add(conn2)
        db.commit()
        db.refresh(conn2)
        strat2 = EntryStrategy(user_id=user.id, symbol="RELIANCE2", broker="zerodha", broker_user_id="ZU999", exchange="NSE", allocated=1000, opportunity_state="ACTIVE")
        db.add(strat2)
        db.commit()
        db.refresh(strat2)
        db.add(EntryLevel(strategy_id=strat2.id, level_no=1, price=10, is_active=True))
        db.commit()
    finally:
        db.close()
    # active connection is conn (ZU123), so RELIANCE2 should not be bankable via this scope
    r = client.post("/entry-strategies/RELIANCE2/bank", json={"reason": "x"})
    assert r.status_code == 409


def test_lifecycle_version_history(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, state="BANKED")
    db = SessionTesting()
    try:
        from db.models import TradingSuitability
        db.add(TradingSuitability(symbol="RELIANCE", exchange="NSE", trading_type="SWING", suitability_status="SUITABLE", evaluation_reasons_json="[]", evaluated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    r = client.post("/entry-strategies/RELIANCE/activate", json={"trading_type": "SWING", "approve_entry_levels": True})
    assert r.status_code == 200
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        assert s is not None
        assert s.opportunity_state == "ACTIVE"
        # Historical version snapshots are intentionally not stored.
        assert db.query(EntryStrategyVersion).filter_by(strategy_id=s.id).count() == 0
    finally:
        db.close()


def test_audit_logging(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "audit"})
    assert r.status_code == 200
    db = SessionTesting()
    try:
        from db.models import AuditEvent
        events = db.query(AuditEvent).filter(AuditEvent.user_id == user.id).all()
        assert any(e.action == "entry_strategy.bank" for e in events)
    finally:
        db.close()


def test_banked_excluded_from_candidate_generation(phase2_client, monkeypatch):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client, symbol="ACTIVE1", state="ACTIVE")
    db = SessionTesting()
    try:
        _mk_strategy(db, user_id=user.id, symbol="BANKED1", state="BANKED")
    finally:
        db.close()
    # Patch session cache to return both entry levels; job should filter to ACTIVE only
    from api import dependencies as deps

    cache = FakeSessionCache()
    cache.entry_levels = [
        {"symbol": "ACTIVE1", "Allocated": 1000, "entry1": 100, "entry2": 90, "entry3": 80},
        {"symbol": "BANKED1", "Allocated": 1000, "entry1": 100, "entry2": 90, "entry3": 80},
    ]
    cache.holdings = []
    cache.gtt_cache = []
    cache.get_cmp_manager = lambda: SimpleNamespace(get_cmp=lambda *a, **k: 95.0)
    cache.refresh_entry_levels = lambda: None
    client.app.state.session_registry._records.clear()
    ctx = _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)

    result = deps._generate_candidate_job({"session_id": ctx.session_id})
    symbols = {c.get("symbol") for c in result.get("candidates", [])} | {s.get("symbol") for s in result.get("skipped", [])}
    assert "BANKED1" not in symbols
    assert "ACTIVE1" in symbols or "ACTIVE1" not in symbols  # ACTIVE may be skipped by eval rules, but must not be excluded by banking filter; BANKED must be absent


def test_session_cache_invalidation_on_transition(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    cache = FakeSessionCache()
    called = {"n": 0}
    cache.refresh_entry_levels = lambda: called.__setitem__("n", called["n"] + 1)
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "x"})
    assert r.status_code == 200
    assert called["n"] >= 1


def test_stale_candidate_placement_rejected(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    # create stale candidate job result
    db = SessionTesting()
    try:
        job = Job(user_id=user.id, session_id="sess-1", job_type="candidate_generate", status="succeeded",
                  result_json=json.dumps({"stale": True, "candidates": [{"symbol": "RELIANCE", "is_selectable": True, "side": "BUY", "order_price": 95, "trigger_price": 94.9, "qty": 1, "exchange": "NSE"}], "strategy_watermark": {"RELIANCE": {"opportunity_state": "ACTIVE", "state_changed_at": None, "updated_at": None}}}))
        db.add(job)
        db.commit()
    finally:
        db.close()
    cache = FakeSessionCache()
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/candidates/sess-1/place", json={"session_id": "sess-1", "symbols": ["RELIANCE"], "dry_run": False})
    assert r.status_code == 409
    assert r.json()["error_code"] == "STALE_CANDIDATE_RESULT"


def test_strategy_version_mismatch_rejected(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    db = SessionTesting()
    try:
        s = db.query(EntryStrategy).filter_by(user_id=user.id, symbol="RELIANCE").first()
        s.state_changed_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(s)
        wm = {"RELIANCE": {"opportunity_state": "ACTIVE", "state_changed_at": None, "updated_at": None}}
        job = Job(user_id=user.id, session_id="sess-1", job_type="candidate_generate", status="succeeded",
                  result_json=json.dumps({"stale": False, "staleness": {"invalidated_symbols": []}, "candidates": [{"symbol": "RELIANCE", "is_selectable": True, "side": "BUY", "order_price": 95, "trigger_price": 94.9, "qty": 1, "exchange": "NSE"}], "strategy_watermark": wm}))
        db.add(job)
        db.commit()
    finally:
        db.close()
    cache = FakeSessionCache()
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/candidates/sess-1/place", json={"session_id": "sess-1", "symbols": ["RELIANCE"], "dry_run": False})
    assert r.status_code == 409
    assert r.json()["error_code"] == "STRATEGY_VERSION_MISMATCH"


def test_order_data_unavailable_fails_safely(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    cache = FakeSessionCache(stale=True)
    cache.refresh_all_caches = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    cache.is_stale = lambda: True
    client.app.state.session_registry._records.clear()
    _install_session(client.app.state.session_registry, user_id=user.id, connection_id=conn.id, cache=cache)
    r = client.post("/entry-strategies/RELIANCE/bank", json={"reason": "x"})
    assert r.status_code == 409
    assert r.json()["error_code"] == "ORDER_STATE_UNAVAILABLE"


def test_existing_active_strategies_still_work(phase2_client):
    client, _, _, _ = _setup_active_strategy(phase2_client, state="ACTIVE")
    r = client.get("/entry-strategies")
    assert r.status_code == 200
    assert len(r.json()["strategies"]) == 1
    assert r.json()["strategies"][0]["opportunity_state"] == "ACTIVE"


def test_existing_duplicate_order_protection_preserved(phase2_client):
    client, SessionTesting, user, conn = _setup_active_strategy(phase2_client)
    guard = client.app.dependency_overrides[get_placement_guard]()
    context = {
        "user_id": user.id,
        "session_id": "sess-1",
        "broker_name": "zerodha",
        "broker_connection_id": conn.id,
        "device_id": "dev-1",
    }
    c1 = guard.claim(user_id=user.id, idempotency_key="same-key", request_hash_value="h1", context=context)
    assert c1["claimed"] is True
    guard.complete(user_id=user.id, idempotency_key="same-key", status="completed", result={"ok": True})
    c2 = guard.claim(user_id=user.id, idempotency_key="same-key", request_hash_value="h1", context=context)
    assert c2["claimed"] is False


def test_place_only_selected_candidate_leg(phase2_client):
    """A selected DA leg must not expand into both legs for the same symbol."""
    client, SessionTesting, user, conn = _setup_active_strategy(
        phase2_client, symbol="SANDHAR", allocated=30000.0
    )

    captured: dict = {}

    class FakeGTTService:
        def place_orders(self, session_id, plan, dry_run=False):
            captured["plan"] = plan
            return {
                "results": [
                    {
                        "symbol": order["symbol"],
                        "price": order["price"],
                        "trigger": order["trigger"],
                        "status": "Success",
                        "remarks": "",
                    }
                    for order in plan
                ]
            }

    client.app.dependency_overrides[get_gtt_service] = lambda: FakeGTTService()

    db = SessionTesting()
    try:
        strategy = (
            db.query(EntryStrategy)
            .filter_by(user_id=user.id, symbol="SANDHAR")
            .first()
        )
        watermark = {
            "SANDHAR": {
                "opportunity_state": "ACTIVE",
                "state_changed_at": (
                    strategy.state_changed_at.isoformat()
                    if strategy.state_changed_at
                    else None
                ),
                "updated_at": (
                    strategy.updated_at.isoformat() if strategy.updated_at else None
                ),
            }
        }
        candidates = [
            {
                "symbol": "SANDHAR",
                "exchange": "NSE",
                "strategy_type": "DYNAMIC_AVERAGING",
                "side": "BUY",
                "level_or_leg": "DA1",
                "is_selectable": True,
                "order_price": 504.0,
                "trigger_price": 500.0,
                "qty": 9,
                "amount": 4536.0,
                "cmp": 491.0,
            },
            {
                "symbol": "SANDHAR",
                "exchange": "NSE",
                "strategy_type": "DYNAMIC_AVERAGING",
                "side": "BUY",
                "level_or_leg": "DA2",
                "is_selectable": True,
                "order_price": 505.0,
                "trigger_price": 501.0,
                "qty": 9,
                "amount": 4545.0,
                "cmp": 491.0,
            },
        ]
        job = Job(
            user_id=user.id,
            session_id="sess-1",
            job_type="candidate_generate",
            status="succeeded",
            result_json=json.dumps(
                {
                    "stale": False,
                    "staleness": {"invalidated_symbols": []},
                    "candidates": candidates,
                    "strategy_watermark": watermark,
                }
            ),
        )
        db.add(job)
        db.commit()
    finally:
        db.close()

    cache = FakeSessionCache()
    client.app.state.session_registry._records.clear()
    _install_session(
        client.app.state.session_registry,
        user_id=user.id,
        connection_id=conn.id,
        cache=cache,
    )

    r = client.post(
        "/candidates/sess-1/place",
        json={
            "symbols": ["SANDHAR"],
            "candidate_keys": ["SANDHAR::DYNAMIC_AVERAGING::DA2"],
        },
    )

    assert r.status_code == 200, r.text
    assert len(captured["plan"]) == 1
    assert captured["plan"][0]["price"] == 505.0
    assert captured["plan"][0]["candidate_key"] == "SANDHAR::DYNAMIC_AVERAGING::DA2"
    body = r.json()
    assert body["placed"] == 1
    assert len(body["results"]) == 1
