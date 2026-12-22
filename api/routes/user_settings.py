from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from api.dependencies import get_current_user, get_db_session
from api.errors import ServiceError
from api.schemas.user_settings import (
    UserTradingSettingsResponse,
    UserTradingSettingsUpdateRequest,
)
from core.audit import log_audit
from core.auth.context import UserContext
from db.models import UserTradingSettings

router = APIRouter(prefix="/user", tags=["user-settings"])

DEFAULT_TRADING_CAPITAL = Decimal("1000000")
DEFAULT_SAFETY_RESERVE_PCT = Decimal("30")
DEFAULT_ACTIVE_OPPORTUNITY_REVIEW_DAYS = 60


def _defaults_response() -> UserTradingSettingsResponse:
    return UserTradingSettingsResponse(
        trading_capital=DEFAULT_TRADING_CAPITAL,
        safety_reserve_pct=DEFAULT_SAFETY_RESERVE_PCT,
        active_opportunity_review_days=DEFAULT_ACTIVE_OPPORTUNITY_REVIEW_DAYS,
        created_at=None,
        updated_at=None,
    )


def _to_response(row: UserTradingSettings) -> UserTradingSettingsResponse:
    return UserTradingSettingsResponse(
        trading_capital=Decimal(str(row.trading_capital)),
        safety_reserve_pct=Decimal(str(row.safety_reserve_pct)),
        active_opportunity_review_days=int(row.active_opportunity_review_days),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("/trading-settings", response_model=UserTradingSettingsResponse)
def get_trading_settings(
    db: Session = Depends(get_db_session),
    current_user: UserContext = Depends(get_current_user),
):
    if current_user.user_id is None:
        raise ServiceError("Unauthorized", error_code="unauthorized", http_status=401)

    row = (
        db.query(UserTradingSettings)
        .filter(UserTradingSettings.user_id == current_user.user_id)
        .first()
    )
    if not row:
        return _defaults_response()
    return _to_response(row)


@router.put("/trading-settings", response_model=UserTradingSettingsResponse)
def update_trading_settings(
    payload: UserTradingSettingsUpdateRequest,
    db: Session = Depends(get_db_session),
    current_user: UserContext = Depends(get_current_user),
):
    if current_user.user_id is None:
        raise ServiceError("Unauthorized", error_code="unauthorized", http_status=401)

    row = (
        db.query(UserTradingSettings)
        .filter(UserTradingSettings.user_id == current_user.user_id)
        .first()
    )
    created = False
    if row is None:
        row = UserTradingSettings(user_id=current_user.user_id)
        db.add(row)
        created = True

    row.trading_capital = payload.trading_capital
    row.safety_reserve_pct = payload.safety_reserve_pct
    row.active_opportunity_review_days = payload.active_opportunity_review_days

    db.commit()
    db.refresh(row)

    log_audit(
        action="user_trading_settings_updated",
        user=current_user,
        resource_type="user_trading_settings",
        resource_id=str(current_user.user_id),
        metadata={
            "created": created,
            "trading_capital": str(row.trading_capital),
            "safety_reserve_pct": str(row.safety_reserve_pct),
            "active_opportunity_review_days": row.active_opportunity_review_days,
        },
    )

    return _to_response(row)
