from __future__ import annotations

import json

import pytest
from sqlalchemy.orm import sessionmaker

from api.dependencies import get_current_user, get_ui_configuration_service, require_admin
from core.auth.context import UserContext
from core.services.ui_configuration_service import UiConfigurationService
from core.ui_config_registry import get_builtin_page_config
from db.models import UiPageConfiguration


def _admin_user() -> UserContext:
    return UserContext(
        user_id=1, email="admin@test.local", role="admin", trading_enabled=True, is_premium=True
    )


def _normal_user() -> UserContext:
    return UserContext(
        user_id=2, email="user@test.local", role="user", trading_enabled=True, is_premium=False
    )


@pytest.fixture
def ui_service(db_session):
    bind = db_session.get_bind()
    SessionTesting = sessionmaker(bind=bind)
    return UiConfigurationService(db_session_factory=SessionTesting)


@pytest.fixture
def authed_client(client, ui_service):
    app = client.app
    app.dependency_overrides[get_ui_configuration_service] = lambda: ui_service
    app.dependency_overrides[get_current_user] = lambda: _normal_user()
    yield client
    app.dependency_overrides.pop(get_ui_configuration_service, None)
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(require_admin, None)


@pytest.fixture
def admin_client(client, ui_service):
    app = client.app
    admin = _admin_user()
    app.dependency_overrides[get_ui_configuration_service] = lambda: ui_service
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[require_admin] = lambda: admin
    yield client
    app.dependency_overrides.pop(get_ui_configuration_service, None)
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(require_admin, None)


def test_read_builtin_defaults(admin_client):
    res = admin_client.get("/ui-config/jobs")
    assert res.status_code == 200
    body = res.json()
    assert body["pageId"] == "jobs"
    assert body["_meta"]["source"] == "default"
    assert body["defaultPageSize"] == 25


def test_trade_history_is_registered_as_searchable_configurable_page(admin_client):
    res = admin_client.get("/ui-config/trade_history")
    assert res.status_code == 200
    body = res.json()
    assert body["pageId"] == "trade_history"
    assert body["searchEnabled"] is True
    assert body["searchField"] == "symbol"
    assert body["defaultSort"] == {"field": "trade_date", "direction": "desc"}
    assert {c["id"] for c in body["columns"]} >= {"symbol", "trade_date", "side", "source"}


def test_trade_history_search_config_is_allowed(admin_client):
    res = admin_client.put(
        "/admin/ui-config/trade_history",
        json={"searchEnabled": True, "searchField": "symbol"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["searchEnabled"] is True
    assert body["searchField"] == "symbol"


def test_exit_candidates_ui_config_is_registered(admin_client):
    res = admin_client.get("/ui-config/exit_candidates")
    assert res.status_code == 200
    body = res.json()
    assert body["pageId"] == "exit_candidates"
    assert body["searchEnabled"] is False
    assert body["selectionEnabled"] is True
    assert body["defaultSort"] is None
    assert body["mobilePrimaryFields"] == [
        "symbol",
        "profit_pct",
        "trend",
        "recommendation",
        "urgency",
    ]
    columns = {column["id"]: column for column in body["columns"]}
    assert columns["symbol"]["required"] is True
    assert columns["recommendation"]["required"] is True
    assert columns["urgency"]["required"] is True
    assert {
        "profit_pct",
        "holding_age_days",
        "trend",
        "suggested_sell_quantity",
        "suggested_trigger",
    } <= set(columns)
    assert {
        "cmp",
        "average_price",
        "allocation_utilization_pct",
        "trigger_gap_pct",
        "estimated_proceeds",
        "data_quality",
        "evaluated_at",
    } <= set(columns)


@pytest.mark.parametrize("page_id", ["orders_buy", "orders_sell"])
def test_order_tab_ui_config_is_registered(admin_client, page_id):
    res = admin_client.get(f"/ui-config/{page_id}")
    assert res.status_code == 200
    body = res.json()
    assert body["pageId"] == page_id
    assert body["selectionEnabled"] is True
    columns = {column["id"]: column for column in body["columns"]}
    if page_id == "orders_sell":
        assert {
            "Symbol",
            "LTP",
            "Qty",
            "Trigger Price",
            "Order Price",
            "Trigger Gap (%)",
            "Status",
            "Broker",
            "GTT ID",
        } <= set(columns)
        assert columns["Symbol"]["required"] is True
        assert columns["Qty"]["required"] is True
        assert columns["Trigger Price"]["required"] is True
        assert columns["Status"]["required"] is True
        assert columns["GTT ID"]["required"] is True
    else:
        assert {
            "GTT ID",
            "Symbol",
            "Trigger Price",
            "LTP",
            "Variance (%)",
            "Qty",
            "Buy Amount",
            "Status",
        } <= set(columns)
        assert columns["Symbol"]["required"] is True


def test_exit_candidates_required_columns_cannot_be_hidden(admin_client):
    res = admin_client.put(
        "/admin/ui-config/exit_candidates",
        json={
            "columns": [
                {
                    "id": "recommendation",
                    "visible": False,
                    "sortable": True,
                    "filterable": True,
                    "position": 0,
                }
            ]
        },
    )
    assert res.status_code == 400


def test_save_configuration(admin_client):
    payload = {
        "defaultPageSize": 50,
        "allowedPageSizes": [25, 50, 100],
        "density": "comfortable",
        "columns": [
            {"id": "id", "visible": False, "sortable": True, "filterable": True, "position": 1},
            {
                "id": "job_type",
                "visible": True,
                "sortable": True,
                "filterable": True,
                "position": 0,
            },
        ],
    }
    res = admin_client.put("/admin/ui-config/jobs", json=payload)
    assert res.status_code == 200
    body = res.json()
    assert body["defaultPageSize"] == 50
    assert body["density"] == "comfortable"
    assert body["_meta"]["source"] == "saved"
    assert body["columns"][0]["id"] == "job_type"


def test_read_saved_configuration(admin_client):
    admin_client.put(
        "/admin/ui-config/jobs", json={"defaultPageSize": 50, "allowedPageSizes": [25, 50, 100]}
    )
    res = admin_client.get("/ui-config/jobs")
    assert res.status_code == 200
    assert res.json()["defaultPageSize"] == 50
    assert res.json()["_meta"]["source"] == "saved"


def test_reset_to_defaults(admin_client):
    admin_client.put(
        "/admin/ui-config/jobs", json={"defaultPageSize": 50, "allowedPageSizes": [25, 50, 100]}
    )
    res = admin_client.post("/admin/ui-config/jobs/reset")
    assert res.status_code == 200
    body = res.json()
    assert body["defaultPageSize"] == 25
    assert body["_meta"]["source"] == "default"


def test_unknown_page_rejection(admin_client):
    res = admin_client.get("/ui-config/unknown_page")
    assert res.status_code == 404
    res = admin_client.put("/admin/ui-config/unknown_page", json={"defaultPageSize": 25})
    assert res.status_code == 404


def test_unknown_column_handling(admin_client, ui_service):
    payload = {
        "columns": [
            {"id": "id", "visible": True, "sortable": True, "filterable": True, "position": 0},
            {
                "id": "not_a_real_column",
                "visible": False,
                "sortable": False,
                "filterable": False,
                "position": 1,
            },
        ]
    }
    res = admin_client.put("/admin/ui-config/jobs", json=payload)
    assert res.status_code == 200
    ids = [c["id"] for c in res.json()["columns"]]
    assert "not_a_real_column" not in ids
    assert "id" in ids


def test_required_column_protection(admin_client):
    # holdings.symbol is required in registry
    res = admin_client.put(
        "/admin/ui-config/holdings",
        json={
            "columns": [
                {
                    "id": "symbol",
                    "visible": False,
                    "sortable": True,
                    "filterable": True,
                    "position": 0,
                }
            ]
        },
    )
    assert res.status_code == 400


def test_unsupported_sorting_rejection(ui_service):
    import core.ui_config_registry as reg

    original = reg.BUILTIN_UI_PAGE_CONFIGS["jobs"]["columns"][0]["sortable"]
    try:
        reg.BUILTIN_UI_PAGE_CONFIGS["jobs"]["columns"][0]["sortable"] = False
        with pytest.raises(ValueError):
            ui_service.validate_update("jobs", {"columns": [{"id": "id", "sortable": True}]})
    finally:
        reg.BUILTIN_UI_PAGE_CONFIGS["jobs"]["columns"][0]["sortable"] = original


def test_unsupported_filtering_rejection(admin_client, ui_service):
    import core.ui_config_registry as reg

    original = reg.BUILTIN_UI_PAGE_CONFIGS["jobs"]["columns"][0]["filterable"]
    try:
        reg.BUILTIN_UI_PAGE_CONFIGS["jobs"]["columns"][0]["filterable"] = False
        with pytest.raises(ValueError):
            ui_service.validate_update("jobs", {"columns": [{"id": "id", "filterable": True}]})
    finally:
        reg.BUILTIN_UI_PAGE_CONFIGS["jobs"]["columns"][0]["filterable"] = original


def test_invalid_page_size_rejection(admin_client):
    res = admin_client.put("/admin/ui-config/jobs", json={"allowedPageSizes": [25, 50, 999]})
    assert res.status_code == 400
    res = admin_client.put("/admin/ui-config/jobs", json={"allowedPageSizes": []})
    assert res.status_code == 400
    res = admin_client.put(
        "/admin/ui-config/jobs", json={"defaultPageSize": 100, "allowedPageSizes": [25, 50]}
    )
    assert res.status_code == 400


def test_duplicate_position_normalization(ui_service):
    cfg = get_builtin_page_config("jobs")
    assert cfg is not None
    cfg["columns"][0]["position"] = 1
    cfg["columns"][1]["position"] = 1
    cfg["columns"][2]["position"] = 1
    normalized = ui_service.validate_and_normalize("jobs", cfg)
    positions = [c["position"] for c in normalized["columns"]]
    assert positions == sorted(positions)
    assert len(set(positions)) == len(positions)


def test_non_admin_update_rejection(authed_client):
    res = authed_client.put(
        "/admin/ui-config/jobs", json={"defaultPageSize": 50, "allowedPageSizes": [25, 50, 100]}
    )
    assert res.status_code == 403


def test_non_admin_can_read_effective_config(authed_client):
    res = authed_client.get("/ui-config/jobs")
    assert res.status_code == 200
    assert res.json()["pageId"] == "jobs"


def test_configuration_schema_version_handling(ui_service, db_session):
    # Simulate old saved config with missing schema/new fields
    old_payload = {
        "pageId": "jobs",
        "schemaVersion": 0,
        "columns": [
            {
                "id": "job_type",
                "visible": False,
                "sortable": True,
                "filterable": True,
                "position": 0,
            }
        ],
    }
    row = UiPageConfiguration(
        page_id="jobs", schema_version=0, configuration_json=json.dumps(old_payload)
    )
    db_session.add(row)
    db_session.commit()
    cfg = ui_service.get_effective_config("jobs")
    assert cfg["pageId"] == "jobs"
    # missing columns should be present with defaults
    ids = [c["id"] for c in cfg["columns"]]
    assert "id" in ids and "status" in ids
    # old override applied
    job_type = next(c for c in cfg["columns"] if c["id"] == "job_type")
    assert job_type["visible"] is False


def test_new_column_added_after_saved_config(ui_service, db_session):
    # Save config without a column that exists in builtin, then ensure it appears
    builtin = get_builtin_page_config("jobs")
    assert builtin is not None
    saved_cols = [c for c in builtin["columns"] if c["id"] != "progress"]
    payload = {
        "pageId": "jobs",
        "schemaVersion": 1,
        "defaultPageSize": 25,
        "allowedPageSizes": [25, 50, 100],
        "density": "compact",
        "selectionEnabled": True,
        "searchEnabled": False,
        "searchField": None,
        "defaultSort": {"field": "created_at", "direction": "desc"},
        "mobilePrimaryFields": ["job_type", "status"],
        "mobileDetailFields": ["id", "created_at"],
        "columns": [
            {
                "id": c["id"],
                "visible": c["visible"],
                "sortable": c["sortable"],
                "filterable": c["filterable"],
                "position": i,
            }
            for i, c in enumerate(saved_cols)
        ],
    }
    db_session.add(
        UiPageConfiguration(
            page_id="jobs", schema_version=1, configuration_json=json.dumps(payload)
        )
    )
    db_session.commit()
    cfg = ui_service.get_effective_config("jobs")
    ids = [c["id"] for c in cfg["columns"]]
    assert "progress" in ids


def test_holdings_history_column_is_optional_and_hidden_by_default(admin_client):
    res = admin_client.get("/ui-config/holdings")
    assert res.status_code == 200
    body = res.json()
    history = next(c for c in body["columns"] if c["id"] == "history")
    assert history["label"] == "History"
    assert history["dataType"] == "categorical"
    assert history["visible"] is False
    assert history["sortable"] is True
    assert history["filterable"] is True
    assert history["mobileDetail"] is True
    assert body["searchEnabled"] is False


def test_holdings_history_column_can_be_enabled_by_admin(admin_client):
    res = admin_client.put(
        "/admin/ui-config/holdings",
        json={
            "columns": [
                {"id": "history", "visible": True, "sortable": True, "filterable": True},
            ]
        },
    )
    assert res.status_code == 200
    body = res.json()
    history = next(c for c in body["columns"] if c["id"] == "history")
    assert history["visible"] is True


def test_saved_holdings_config_keeps_overrides_and_adds_history(ui_service, db_session):
    builtin = get_builtin_page_config("holdings")
    assert builtin is not None
    saved_columns = []
    for position, column in enumerate(c for c in builtin["columns"] if c["id"] != "history"):
        saved_columns.append(
            {
                "id": column["id"],
                "visible": False if column["id"] == "exit_action" else column["visible"],
                "sortable": column["sortable"],
                "filterable": column["filterable"],
                "position": position,
            }
        )
    payload = {
        "pageId": "holdings",
        "schemaVersion": 1,
        "defaultPageSize": 25,
        "allowedPageSizes": [25],
        "density": "comfortable",
        "selectionEnabled": False,
        "searchEnabled": False,
        "searchField": None,
        "defaultSort": {"field": "weighted_roi", "direction": "desc"},
        "mobilePrimaryFields": ["symbol", "exit_action", "profit_pct"],
        "mobileDetailFields": ["quantity", "average_price", "last_price", "invested", "profit"],
        "columns": saved_columns,
    }
    db_session.add(
        UiPageConfiguration(
            page_id="holdings",
            schema_version=1,
            configuration_json=json.dumps(payload),
        )
    )
    db_session.commit()

    cfg = ui_service.get_effective_config("holdings")

    assert cfg["_meta"]["source"] == "saved"
    assert cfg["density"] == "comfortable"
    assert cfg["allowedPageSizes"] == [25]
    by_id = {column["id"]: column for column in cfg["columns"]}
    assert by_id["exit_action"]["visible"] is False
    assert by_id["history"]["visible"] is False
    assert by_id["history"]["mobileDetail"] is True
    assert "history" not in cfg["mobileDetailFields"]


def test_database_failure_handling(admin_client, monkeypatch):
    class BrokenService:
        def get_effective_config(self, page_id):
            raise RuntimeError("db down")

        def save_config(self, page_id, config, user_id):
            raise RuntimeError("db down")

        def reset_config(self, page_id, user_id):
            raise RuntimeError("db down")

        def list_pages(self):
            raise RuntimeError("db down")

    admin_client.app.dependency_overrides[get_ui_configuration_service] = lambda: BrokenService()
    res = admin_client.get("/ui-config/jobs")
    assert res.status_code == 500
    res = admin_client.put(
        "/admin/ui-config/jobs", json={"defaultPageSize": 25, "allowedPageSizes": [25, 50, 100]}
    )
    assert res.status_code == 500
    res = admin_client.post("/admin/ui-config/jobs/reset")
    assert res.status_code == 500


def test_list_pages_includes_hierarchy_metadata_and_hides_legacy_buy_orders(admin_client):
    res = admin_client.get("/admin/ui-config/pages")
    assert res.status_code == 200
    pages = res.json()["pages"]
    ids = [p["page_id"] for p in pages]
    assert "buy_orders" not in ids  # legacy alias hidden from admin list
    assert "orders_buy" in ids and "orders_sell" in ids
    assert "entry_strategies" in ids and "entry_strategies_bank" in ids
    by_id = {p["page_id"]: p for p in pages}
    assert by_id["entry_strategies"]["page_group_id"] == "entry_strategies"
    assert by_id["entry_strategies"]["tab_label"] == "Active Opportunities"
    assert by_id["entry_strategies_bank"]["tab_label"] == "Opportunity Bank"
    assert by_id["orders_buy"]["page_label"] == "Orders"
    assert by_id["orders_buy"]["tab_label"] == "Buy Orders"
    assert by_id["orders_sell"]["tab_label"] == "Sell Orders"
    # single-table pages have no tab label
    assert by_id["holdings"]["tab_label"] is None


def test_legacy_buy_orders_id_still_supported_for_backward_compat(admin_client):
    # Hidden from admin list but still readable/savable by direct ID for backward compat.
    res = admin_client.get("/ui-config/buy_orders")
    assert res.status_code == 200
    assert res.json()["pageId"] == "buy_orders"


def test_entry_strategies_bank_registered_with_independent_defaults(admin_client):
    res = admin_client.get("/ui-config/entry_strategies_bank")
    assert res.status_code == 200
    body = res.json()
    assert body["pageId"] == "entry_strategies_bank"
    assert body["selectionEnabled"] is True
    cols = {c["id"]: c for c in body["columns"]}
    assert cols["symbol"]["required"] is True
    assert cols["opportunity_score"]["visible"] is True
    assert cols["entry_readiness"]["visible"] is True
    # active-focused columns default hidden in bank
    assert cols["entry1"]["visible"] is False
    assert cols["delta_pct"]["visible"] is False


def test_existing_entry_strategies_saved_config_preserved_and_bank_independent(admin_client, ui_service, db_session):
    # Simulate existing saved config for the legacy/active entry_strategies ID.
    old_payload = {
        "pageId": "entry_strategies",
        "schemaVersion": 1,
        "defaultPageSize": 50,
        "allowedPageSizes": [25, 50, 100],
        "density": "comfortable",
        "selectionEnabled": True,
        "searchEnabled": False,
        "searchField": None,
        "defaultSort": {"field": "symbol", "direction": "asc"},
        "mobilePrimaryFields": ["symbol", "cmp"],
        "mobileDetailFields": ["allocated"],
        "columns": [
            {"id": "symbol", "visible": True, "sortable": True, "filterable": True, "position": 0},
            {"id": "cmp", "visible": True, "sortable": True, "filterable": True, "position": 1},
            {"id": "delta_pct", "visible": False, "sortable": True, "filterable": True, "position": 2},
        ],
    }
    db_session.add(
        UiPageConfiguration(
            page_id="entry_strategies", schema_version=1, configuration_json=json.dumps(old_payload)
        )
    )
    db_session.commit()

    active = ui_service.get_effective_config("entry_strategies")
    bank = ui_service.get_effective_config("entry_strategies_bank")

    # Existing active customizations preserved.
    assert active["_meta"]["source"] == "saved"
    assert active["defaultPageSize"] == 50
    assert active["density"] == "comfortable"
    active_cols = {c["id"]: c for c in active["columns"]}
    assert active_cols["delta_pct"]["visible"] is False
    assert active_cols["symbol"]["visible"] is True

    # Bank remains independent defaults (no saved row).
    assert bank["_meta"]["source"] == "default"
    assert bank["defaultPageSize"] == 25
    bank_cols = {c["id"]: c for c in bank["columns"]}
    assert bank_cols["opportunity_score"]["visible"] is True
    assert bank_cols["entry1"]["visible"] is False


def test_save_entry_strategies_bank_does_not_affect_active(admin_client):
    # Save bank config
    res = admin_client.put(
        "/admin/ui-config/entry_strategies_bank",
        json={"defaultPageSize": 50, "allowedPageSizes": [25, 50, 100], "density": "comfortable"},
    )
    assert res.status_code == 200
    assert res.json()["defaultPageSize"] == 50

    # Active remains default
    active = admin_client.get("/ui-config/entry_strategies").json()
    assert active["defaultPageSize"] == 25
    assert active["density"] == "compact"
    # Bank saved
    bank = admin_client.get("/ui-config/entry_strategies_bank").json()
    assert bank["defaultPageSize"] == 50
    assert bank["density"] == "comfortable"


def test_reset_entry_strategies_bank_does_not_affect_active(admin_client):
    admin_client.put("/admin/ui-config/entry_strategies", json={"defaultPageSize": 50, "allowedPageSizes": [25, 50, 100]})
    admin_client.put("/admin/ui-config/entry_strategies_bank", json={"defaultPageSize": 100, "allowedPageSizes": [25, 50, 100]})

    res = admin_client.post("/admin/ui-config/entry_strategies_bank/reset")
    assert res.status_code == 200
    assert res.json()["defaultPageSize"] == 25

    active = admin_client.get("/ui-config/entry_strategies").json()
    assert active["defaultPageSize"] == 50  # unaffected
    bank = admin_client.get("/ui-config/entry_strategies_bank").json()
    assert bank["defaultPageSize"] == 25


def test_orders_buy_and_sell_configs_remain_independent(admin_client):
    admin_client.put("/admin/ui-config/orders_buy", json={"defaultPageSize": 50, "allowedPageSizes": [25, 50, 100]})
    admin_client.put("/admin/ui-config/orders_sell", json={"density": "comfortable"})

    buy = admin_client.get("/ui-config/orders_buy").json()
    sell = admin_client.get("/ui-config/orders_sell").json()
    assert buy["defaultPageSize"] == 50
    assert buy["density"] == "compact"
    assert sell["defaultPageSize"] == 25
    assert sell["density"] == "comfortable"
