from __future__ import annotations

import hashlib
import html
import json
import logging
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

import requests
from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from api import config
from api.dependencies import (
    get_broker_auth_state_service,
    get_broker_connection_service,
    get_current_user,
    get_session_manager,
)
from api.errors import ServiceError
from api.schemas.common import ErrorResponse
from core.auth.context import UserContext
from core.services.broker_auth_service import BrokerAuthStateService
from core.services.broker_connection_service import BrokerConnectionService
from core.session_manager import SessionManager

LOGGER = logging.getLogger("tradecraftx.brokers")

OAUTH_FLOW_COOKIE = "tradecraftx_oauth_flow"
OAUTH_ORIGIN_COOKIE = "tradecraftx_oauth_origin"
PUBLIC_OAUTH_ERRORS = {
    "invalid_state": "Authorization failed. Please try again.",
    "token_exchange_failed": "Broker connection could not be completed. Please try again.",
    "store_failed": "Broker connection could not be saved. Please try again.",
    "missing_token": "Broker connection could not be completed. Please try again.",
    "cancelled": "Broker authorization was cancelled. Please try again.",
}


def _visible_connections(connections, broker_name: str, connection_id: int | None = None):
    """Hide abandoned placeholder rows from status responses.

    An explicit ``connection_id`` is still returned so an in-flight OAuth poll
    can observe its pending connection before tokens have been saved.
    """
    return [
        conn
        for conn in connections
        if conn.broker_name == broker_name
        and (
            connection_id is not None
            or conn.encrypted_tokens is not None
            or conn.broker_user_id is not None
        )
        and (connection_id is None or conn.id == connection_id)
    ]


# --- Upstox Broker Connection ---

router = APIRouter(prefix="/brokers/upstox", tags=["brokers"])

UPSTOX_AUTH_URL = "https://api.upstox.com/v2/login/authorization/dialog"
UPSTOX_TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"


def _extract_jwt_expiration(token: str) -> Optional[datetime]:
    """Extract expiration timestamp from JWT token."""
    import base64
    import json
    try:
        token_parts = token.split(".")
        if len(token_parts) >= 2:
            padding = 4 - len(token_parts[1]) % 4
            if padding != 4:
                token_parts[1] += "=" * padding
            payload = base64.b64decode(token_parts[1])
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8")
            token_payload = json.loads(payload)
            exp_timestamp = token_payload.get("exp")
            if exp_timestamp:
                return datetime.fromtimestamp(exp_timestamp, timezone.utc)
    except Exception:
        pass
    return None


def _default_zerodha_expiry(now: Optional[datetime] = None) -> datetime:
    """Approximate Zerodha daily token expiry (next 6:00 AM IST)."""
    from zoneinfo import ZoneInfo

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    ist = ZoneInfo("Asia/Kolkata")
    now_ist = current.astimezone(ist)
    candidate = now_ist.replace(hour=6, minute=0, second=0, microsecond=0)
    if now_ist >= candidate:
        candidate = candidate + timedelta(days=1)
    return candidate.astimezone(timezone.utc)


class ConnectionStatus(BaseModel):
    connection_id: int
    broker_name: str
    connected: bool
    broker_user_id: Optional[str]
    token_updated_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    token_status: Literal["valid", "expired", "missing"] = "missing"


class BrokerConnectResponse(BaseModel):
    authorize_url: str
    state: str
    connection_id: int


class BrokerStatusResponse(BaseModel):
    connections: list[ConnectionStatus]


def _get_upstox_env() -> tuple[str, str, str]:
    client_id = config.UPSTOX_API_KEY
    client_secret = config.UPSTOX_API_SECRET
    redirect_uri = config.UPSTOX_REDIRECT_URI
    if not client_id or not client_secret or not redirect_uri:
        raise ServiceError(
            "Upstox API env vars missing",
            error_code="config_error",
            http_status=500,
        )
    return client_id, client_secret, redirect_uri


def _oauth_allowlist() -> tuple[str, ...]:
    origins = tuple(
        origin.rstrip("/")
        for origin in config.OAUTH_FRONTEND_ORIGINS
        if origin and origin.strip()
    )
    return origins or ("http://localhost:5173", "http://localhost:3000")


def _normalize_origin(value: str | None) -> str:
    if not value:
        return ""
    # Cookie values are URL-encoded to avoid Starlette's quoting of ':' and '/'.
    value = urllib.parse.unquote(str(value).strip().strip('"'))
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return ""
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return ""


def _origin_from_request(request: Request) -> str:
    """Find an allowlisted UI origin from the OAuth-initiating request."""
    allowlist = _oauth_allowlist()
    for candidate in (
        _normalize_origin(request.headers.get("origin")),
        _normalize_origin(str(request.base_url)),
    ):
        if candidate in allowlist:
            return candidate
    return ""


def _allowed_oauth_origin(request: Request | None = None) -> str:
    """Resolve the return origin only from trusted, server-known values."""
    allowlist = _oauth_allowlist()
    parsed_return = urllib.parse.urlparse(config.OAUTH_RETURN_URL)
    candidates = [
        _normalize_origin(request.cookies.get(OAUTH_ORIGIN_COOKIE))
        if request
        else "",
        _origin_from_request(request) if request else "",
        (
            f"{parsed_return.scheme}://{parsed_return.netloc}".rstrip("/")
            if parsed_return.scheme and parsed_return.netloc
            else ""
        ),
        (config.OAUTH_FRONTEND_ORIGIN or "").rstrip("/"),
    ]
    for candidate in candidates:
        if candidate in allowlist:
            return candidate
    return allowlist[0]


def _set_oauth_context_cookies(
    response: Response, request: Request, flow: str
) -> None:
    """Remember only non-sensitive navigation context for the callback."""
    origin = _origin_from_request(request) or _allowed_oauth_origin()
    for name, value in (
        (OAUTH_FLOW_COOKIE, flow),
        (OAUTH_ORIGIN_COOKIE, urllib.parse.quote(origin, safe="")),
    ):
        response.set_cookie(
            name,
            value,
            max_age=600,
            httponly=True,
            samesite="lax",
            secure=config.COOKIE_SECURE,
        )


def _oauth_return_url(
    *, flow: str, broker: str, success: bool, reason: str = "success", request: Request | None = None
) -> str:
    """Build a callback URL without ever accepting a client-supplied redirect."""
    query = urllib.parse.urlencode(
        {
            "oauth": "success" if success else "error",
            "broker": broker,
            "reason": reason if not success else "success",
        }
    )
    return f"{_allowed_oauth_origin(request)}{config.OAUTH_RETURN_PATH}?{query}"


def _flow_from_state(state_token: str) -> str:
    return "mobile" if str(state_token).startswith("mobile-") else "popup"


def _resolve_flow(
    *, request: Request, state_flow: str | None, query_flow: str | None
) -> str:
    if state_flow in {"mobile", "popup"}:
        return state_flow
    if query_flow in {"mobile", "popup"}:
        return query_flow
    cookie_flow = request.cookies.get(OAUTH_FLOW_COOKIE)
    return cookie_flow if cookie_flow in {"mobile", "popup"} else "popup"


def _public_oauth_message(reason: str) -> str:
    return PUBLIC_OAUTH_ERRORS.get(reason, "Broker connection could not be completed. Please try again.")


@router.get("/connect", response_model=BrokerConnectResponse)
def connect_upstox(
    request: Request,
    connection_id: Optional[int] = Query(default=None),
    flow: Literal["popup", "mobile"] = Query(default="popup"),
    current_user: UserContext = Depends(get_current_user),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    state_service: BrokerAuthStateService = Depends(get_broker_auth_state_service),
):
    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )
    connection = broker_service.ensure_connection(
        user_id=current_user.user_id,
        broker_name="upstox",
        connection_id=connection_id,
        allow_admin=current_user.is_admin(),
    )
    client_id, _, redirect_uri = _get_upstox_env()
    state = state_service.create_state(
        user_id=current_user.user_id,
        connection_id=connection.id,
        broker_name="upstox",
        flow=flow,
    )
    params = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )
    authorize_url = f"{UPSTOX_AUTH_URL}?{params}"
    response = JSONResponse(
        content={
            "authorize_url": authorize_url,
            "state": state,
            "connection_id": connection.id,
        }
    )
    _set_oauth_context_cookies(response, request, flow)
    return response


def _render_html(
    message: str,
    success: bool,
    *,
    flow: str = "popup",
    broker: str = "broker",
    reason: str = "success",
    request: Request | None = None,
) -> HTMLResponse:
    """Render a callback page for desktop popups and mobile same-tab redirects."""
    color = "#0f9d58" if success else "#d93025"
    safe_message = html.escape(message)
    return_url = _oauth_return_url(
        flow=flow,
        broker=broker,
        success=success,
        reason=reason if not success else "success",
        request=request,
    )
    safe_return_url = json.dumps(return_url).replace("<", "\\u003c")
    safe_origin = json.dumps(_allowed_oauth_origin(request)).replace("<", "\\u003c")
    safe_broker = json.dumps(broker).replace("<", "\\u003c")
    safe_reason = json.dumps(reason).replace("<", "\\u003c")
    is_mobile = flow == "mobile"
    helper_text = (
        "Returning to TradeCraftX..."
        if is_mobile
        else "You may close this tab."
    )
    # A meta refresh is a second navigation path for mobile browsers that block
    # scripted redirects from cross-origin OAuth responses.
    refresh_tag = (
        f'<meta http-equiv="refresh" content="0;url={html.escape(return_url, quote=True)}">'
        if is_mobile
        else ""
    )
    body = f"""
    <html>
      <head>
        <title>Broker Connection</title>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        {refresh_tag}
      </head>
      <body style='font-family: sans-serif; padding: 2rem; max-width: 40rem; margin: 0 auto;'>
        <h2 style='color:{color};'>{safe_message}</h2>
        <p>{helper_text}</p>
        <p><a href={safe_return_url}>Return to TradeCraftX</a></p>
        <script>
        (function () {{
          var ok = {str(success).lower()};
          var mobile = {str(is_mobile).lower()};
          var topLevel = !window.opener;
          var returnUrl = {safe_return_url};
          var openerOrigin = {safe_origin};
          if (!mobile && !topLevel) {{
            try {{
              window.opener.postMessage({{
                type: 'tradecraftx-oauth-complete',
                success: ok,
                broker: {safe_broker},
                reason: {safe_reason}
              }}, openerOrigin);
            }} catch (e) {{}}
            window.close();
          }} else if (mobile || topLevel) {{
            window.location.replace(returnUrl);
          }}
        }})();
        </script>
      </body>
    </html>
    """
    return HTMLResponse(content=body, status_code=200 if success else 400)


@router.get("/callback")
def upstox_callback(
    code: str,
    state: str,
    request: Request,
    flow: Literal["popup", "mobile"] | None = Query(default=None),
    state_service: BrokerAuthStateService = Depends(get_broker_auth_state_service),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    session_manager: SessionManager = Depends(get_session_manager),
):
    # State contains user_id, connection_id - no auth needed
    try:
        state_info = state_service.consume_state(state)
    except ValueError as exc:
        LOGGER.warning("Upstox callback: invalid state token: %s", exc)
        return _render_html(
            _public_oauth_message("invalid_state"),
            success=False,
            flow=_resolve_flow(request=request, state_flow=None, query_flow=flow),
            broker="upstox",
            reason="invalid_state",
            request=request,
        )

    resolved_flow = _resolve_flow(
        request=request,
        state_flow=_flow_from_state(state_info.state_token),
        query_flow=flow,
    )

    def render(message: str, success: bool, reason: str = "success") -> HTMLResponse:
        return _render_html(
            message,
            success,
            flow=resolved_flow,
            broker="upstox",
            reason=reason,
            request=request,
        )

    connection = broker_service.ensure_connection(
        user_id=state_info.user_id,
        broker_name="upstox",
        connection_id=state_info.connection_id,
        allow_admin=True,
    )

    # Always replace tokens on a successful OAuth callback. A previous token may be
    # stale/expired/invalid while still present in DB; short-circuiting here would
    # block reconnect and leave the stale token in place.
    existing_bundle = session_manager.get_token_bundle(
        "upstox", connection_id=connection.id
    )
    if existing_bundle and existing_bundle.access_token:
        LOGGER.info(
            "Upstox callback: replacing existing token for connection_id=%d, user_id=%d",
            connection.id,
            state_info.user_id,
        )

    client_id, client_secret, redirect_uri = _get_upstox_env()
    token_payload = {
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    LOGGER.info(
        "Upstox callback: client_id=%s, redirect_uri=%s", client_id, redirect_uri
    )
    try:
        response = requests.post(UPSTOX_TOKEN_URL, data=token_payload, timeout=30)
    except requests.RequestException as exc:
        LOGGER.error("Upstox callback: token exchange request failed: %s", exc)
        return render(
            _public_oauth_message("token_exchange_failed"),
            False,
            "token_exchange_failed",
        )

    response_text = response.text
    print(
        f"Upstox callback DEBUG: status={response.status_code}, body={response_text[:500]}"
    )
    LOGGER.info(
        "Upstox callback: token_response status=%d, body=%s",
        response.status_code,
        response_text[:1500],
    )

    if response.status_code >= 400:
        # Try to parse the error response for better debugging
        try:
            error_json = response.json()
            # Upstox error format: {"status":"error","errors":[{"errorCode":"...","message":"..."}]}
            errors_list = error_json.get("errors", [])
            if errors_list and len(errors_list) > 0:
                error_code = errors_list[0].get("errorCode", "")
                error_message = errors_list[0].get("message", "upstream error")
            else:
                error_code = error_json.get("code", "")
                error_message = error_json.get("message", "upstream error")
            print(
                f"Upstox callback DEBUG: error_code={error_code}, error_message={error_message}"
            )
            LOGGER.error(
                "Upstox token exchange failed: code=%s, message=%s",
                error_code,
                error_message,
            )
        except Exception:
            error_message = f"upstream error (status {response.status_code})"
            print("Upstox callback DEBUG: failed to parse error JSON")
        return render(
            _public_oauth_message("token_exchange_failed"),
            False,
            "token_exchange_failed",
        )
    token_data = response.json()
    expires_value = token_data.get("expires_in")
    expires_iso = None
    if expires_value is not None:
        try:
            expires_seconds = int(expires_value)
            expires_iso = (
                datetime.now(timezone.utc) + timedelta(seconds=expires_seconds)
            ).isoformat()
        except (ValueError, TypeError):
            expires_iso = None
    
    # If expires_in not provided, extract expiration from JWT token
    if not expires_iso and token_data.get("access_token"):
        import base64
        try:
            token_parts = token_data["access_token"].split(".")
            if len(token_parts) >= 2:
                # Add padding if needed
                padding = 4 - len(token_parts[1]) % 4
                if padding != 4:
                    token_parts[1] += "=" * padding
                payload = base64.b64decode(token_parts[1])
                if isinstance(payload, bytes):
                    payload = payload.decode("utf-8")
                import json
                token_payload = json.loads(payload)
                exp_timestamp = token_payload.get("exp")
                if exp_timestamp:
                    expires_iso = datetime.fromtimestamp(exp_timestamp, timezone.utc).isoformat()
        except Exception as e:
            LOGGER.warning("Failed to extract JWT expiration: %s", e)

    bundle_payload = {
        "access_token": token_data.get("access_token"),
        "extended_token": token_data.get("refresh_token"),
        "expires_at": expires_iso,
        "broker_user_id": token_data.get("user_id") or str(connection.user_id),
        "api_key": client_id,
        "api_secret": client_secret,
        "redirect_uri": redirect_uri,
        "obtained_at": datetime.now(timezone.utc).isoformat(),
        "raw_profile": token_data.get("profile"),
    }
    if not bundle_payload["access_token"]:
        return render(
            _public_oauth_message("missing_token"), False, "missing_token"
        )
    try:
        session_manager.store_tokens(
            "upstox",
            bundle_payload,
            connection_id=connection.id,
        )
    except Exception as exc:
        LOGGER.error(
            "Failed to store upstox tokens for connection_id=%d: %s", connection.id, exc
        )
        return render(_public_oauth_message("store_failed"), False, "store_failed")

    return render("✅ Upstox connected successfully. You may close this tab.", True)


@router.get("/status", response_model=BrokerStatusResponse)
def upstox_status(
    connection_id: Optional[int] = Query(default=None),
    current_user: UserContext = Depends(get_current_user),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    session_manager: SessionManager = Depends(get_session_manager),
):
    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )
    # Always show only the current user's connections - never return other users' connections
    LOGGER.info("upstox_status: current_user.user_id=%s", current_user.user_id)
    connections = broker_service.list_connections(
        user_id=current_user.user_id,
    )
    upstox_connections = _visible_connections(connections, "upstox", connection_id)
    if connection_id and not upstox_connections:
        raise ServiceError(
            "Connection not found", error_code="not_found", http_status=404
        )

    # Return ALL connections with their actual status (connected/expired/missing)
    statuses = []
    for conn in upstox_connections:
        bundle = session_manager.get_token_bundle("upstox", connection_id=conn.id)

        # Determine token status
        token_status: Literal["valid", "expired", "missing"] = "missing"
        is_connected = False
        expires_at_val = None

        if bundle is not None and bundle.access_token is not None:
            # Check token expiration
            expires_dt = None
            
            # First check bundle.expires_at
            if bundle.expires_at:
                expires_dt = bundle.expires_at
                if isinstance(expires_dt, str):
                    expires_dt = datetime.fromisoformat(expires_dt)
                if expires_dt.tzinfo is None:
                    expires_dt = expires_dt.replace(tzinfo=timezone.utc)
            
            # If no expires_at, extract from JWT token
            if not expires_dt:
                expires_dt = _extract_jwt_expiration(bundle.access_token)
            
            if expires_dt:
                expires_at_val = expires_dt.isoformat() if hasattr(expires_dt, 'isoformat') else str(expires_dt)
                if datetime.now(timezone.utc) >= expires_dt:
                    token_status = "expired"
                else:
                    token_status = "valid"
                    is_connected = True
            else:
                token_status = "expired"

        statuses.append(
            {
                "connection_id": conn.id,
                "broker_name": "upstox",
                "connected": is_connected,
                "broker_user_id": bundle.broker_user_id if bundle else None,
                "token_updated_at": (
                    conn.token_updated_at.isoformat()
                    if conn.token_updated_at
                    else None
                ),
                "expires_at": expires_at_val,
                "token_status": token_status,
            }
        )
    return {"connections": statuses}


# --- Zerodha API Models ---
class ZerodhaConnectResponse(BaseModel):
    authorize_url: str
    state: str
    connection_id: int


class ZerodhaConnectionStatus(BaseModel):
    connection_id: int
    user_id: int
    connected: bool
    broker_user_id: Optional[str] = None
    token_updated_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    token_status: Literal["valid", "expired", "missing"] = "missing"


class ZerodhaStatusResponse(BaseModel):
    connections: list[ZerodhaConnectionStatus]


# --- Zerodha Broker Connection ---

zerodha_router = APIRouter(prefix="/brokers/zerodha", tags=["brokers"])

KITE_AUTH_URL = "https://kite.zerodha.com/connect/login"
KITE_TOKEN_URL = "https://api.kite.trade/session/token"


def _get_kite_env() -> tuple[str, str, str]:
    api_key = config.KITE_API_KEY
    api_secret = config.KITE_API_SECRET
    redirect_uri = config.KITE_REDIRECT_URI
    if not api_key or not api_secret or not redirect_uri:
        raise ServiceError(
            "Kite API env vars missing",
            error_code="config_error",
            http_status=500,
        )
    return api_key, api_secret, redirect_uri


@zerodha_router.get(
    "/connect",
    response_model=ZerodhaConnectResponse,
    responses={
        409: {
            "model": ErrorResponse,
            "description": "Upstox connection required for market data",
        },
    },
)
def connect_zerodha(
    request: Request,
    connection_id: Optional[int] = Query(default=None),
    flow: Literal["popup", "mobile"] = Query(default="popup"),
    current_user: UserContext = Depends(get_current_user),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    state_service: BrokerAuthStateService = Depends(get_broker_auth_state_service),
    session_manager: SessionManager = Depends(get_session_manager),
):
    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )

    # No Upstox prerequisite - Zerodha can be connected independently
    # Market data (Upstox) is optional and separate from trading data (Zerodha)

    connection = broker_service.ensure_connection(
        user_id=current_user.user_id,
        broker_name="zerodha",
        connection_id=connection_id,
        allow_admin=current_user.is_admin(),
    )
    api_key, _, redirect_uri = _get_kite_env()
    state = state_service.create_state(
        user_id=current_user.user_id,
        connection_id=connection.id,
        broker_name="zerodha",
        flow=flow,
    )
    # Use redirect_params to include state in callback URL
    params = urllib.parse.urlencode(
        {
            "v": 3,
            "api_key": api_key,
            "redirect_params": urllib.parse.urlencode({"state": state}),
        }
    )
    authorize_url = f"{KITE_AUTH_URL}?{params}"
    response = JSONResponse(
        content={
            "authorize_url": authorize_url,
            "state": state,
            "connection_id": connection.id,
        }
    )
    _set_oauth_context_cookies(response, request, flow)
    return response


@zerodha_router.get("/callback")
def zerodha_callback(
    request_token: str,
    state: str,
    request: Request,
    flow: Literal["popup", "mobile"] | None = Query(default=None),
    state_service: BrokerAuthStateService = Depends(get_broker_auth_state_service),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    session_manager: SessionManager = Depends(get_session_manager),
):
    try:
        state_info = state_service.consume_state(state)
    except ValueError as exc:
        LOGGER.warning("Zerodha callback: invalid state token: %s", exc)
        return _render_html(
            _public_oauth_message("invalid_state"),
            success=False,
            flow=_resolve_flow(request=request, state_flow=None, query_flow=flow),
            broker="zerodha",
            reason="invalid_state",
            request=request,
        )

    resolved_flow = _resolve_flow(
        request=request,
        state_flow=_flow_from_state(state_info.state_token),
        query_flow=flow,
    )

    def render(message: str, success: bool, reason: str = "success") -> HTMLResponse:
        return _render_html(
            message,
            success,
            flow=resolved_flow,
            broker="zerodha",
            reason=reason,
            request=request,
        )

    connection = broker_service.ensure_connection(
        user_id=state_info.user_id,
        broker_name="zerodha",
        connection_id=state_info.connection_id,
        allow_admin=True,
    )

    # Always replace tokens on a successful OAuth callback. A previous token may be
    # stale/expired/invalid while still present in DB; short-circuiting here would
    # block reconnect and leave the stale token in place.
    existing_bundle = session_manager.get_token_bundle(
        "zerodha", connection_id=connection.id
    )
    if existing_bundle and existing_bundle.access_token:
        LOGGER.info(
            "Zerodha callback: replacing existing token for connection_id=%d, user_id=%d",
            connection.id,
            state_info.user_id,
        )

    api_key, api_secret, redirect_uri = _get_kite_env()
    checksum = hashlib.sha256(
        f"{api_key}{request_token}{api_secret}".encode("utf-8")
    ).hexdigest()
    token_payload = {
        "api_key": api_key,
        "request_token": request_token,
        "checksum": checksum,
    }
    try:
        response = requests.post(KITE_TOKEN_URL, data=token_payload, timeout=30)
        response.raise_for_status()
        token_data = response.json()
    except requests.RequestException as exc:
        LOGGER.error("Zerodha callback: token exchange request failed: %s", exc)
        return render(
            _public_oauth_message("token_exchange_failed"),
            False,
            "token_exchange_failed",
        )
    except (ValueError, requests.HTTPError) as exc:
        LOGGER.error("Zerodha callback: invalid token response: %s", exc)
        return render(
            _public_oauth_message("token_exchange_failed"),
            False,
            "token_exchange_failed",
        )

    # Debug: log what we got
    import logging

    logging.debug(f"Kite token response: {token_data}")

    # Kite returns access_token inside "data" field
    access_token = (
        token_data.get("data", {}).get("access_token")
        if isinstance(token_data, dict)
        else None
    )
    if not access_token:
        LOGGER.error("Zerodha callback: token response did not contain an access token")
        return render(
            _public_oauth_message("missing_token"), False, "missing_token"
        )

    bundle_payload = {
        "access_token": access_token,
        "public_token": token_data.get("data", {}).get("public_token"),
        "broker_user_id": token_data.get("data", {}).get("user_id"),
        "api_key": api_key,
        "api_secret": api_secret,
        "redirect_uri": redirect_uri,
        "obtained_at": datetime.now(timezone.utc).isoformat(),
        "raw_profile": token_data.get("data", {}),
    }
    
    # Extract expiration from Zerodha token (check both JWT exp and kite expiry_timestamp)
    expires_iso = None
    kite_data = token_data.get("data", {})
    
    # Method 1: Check for kite expiry_timestamp (Zerodha specific)
    expiry_ts = kite_data.get("expiry_timestamp")
    if expiry_ts:
        try:
            expires_iso = datetime.fromtimestamp(int(expiry_ts), timezone.utc).isoformat()
        except (ValueError, TypeError):
            pass
    
    # Method 2: Extract from JWT if available
    if not expires_iso and access_token:
        import base64
        try:
            token_parts = access_token.split(".")
            if len(token_parts) >= 2:
                padding = 4 - len(token_parts[1]) % 4
                if padding != 4:
                    token_parts[1] += "=" * padding
                payload = base64.b64decode(token_parts[1])
                if isinstance(payload, bytes):
                    payload = payload.decode("utf-8")
                import json
                token_payload = json.loads(payload)
                exp_timestamp = token_payload.get("exp")
                if exp_timestamp:
                    expires_iso = datetime.fromtimestamp(exp_timestamp, timezone.utc).isoformat()
        except Exception as e:
            LOGGER.warning("Failed to extract JWT expiration for Zerodha: %s", e)
    
    if expires_iso:
        bundle_payload["expires_at"] = expires_iso
    else:
        # Zerodha tokens are opaque and may not include explicit expiry. Use the
        # next 6:00 AM IST daily expiry as a conservative default.
        expires_dt = _default_zerodha_expiry()
        bundle_payload["expires_at"] = expires_dt.isoformat()
        LOGGER.info(
            "Zerodha callback: no explicit token expiry; defaulted to %s",
            bundle_payload["expires_at"],
        )

    LOGGER.info(
        "Zerodha token exchange successful, storing tokens for connection_id=%d",
        connection.id,
    )

    try:
        session_manager.store_tokens(
            "zerodha",
            bundle_payload,
            connection_id=connection.id,
        )
        LOGGER.info(
            "Zerodha tokens stored successfully for connection_id=%d", connection.id
        )
    except Exception as e:
        LOGGER.error(
            "Failed to store zerodha tokens for connection_id=%d: %s", connection.id, e
        )
        return render(
            _public_oauth_message("store_failed"), False, "store_failed"
        )

    return render("✅ Zerodha connected successfully. You may close this tab.", True)


@zerodha_router.get("/status", response_model=ZerodhaStatusResponse)
def zerodha_status(
    connection_id: Optional[int] = Query(default=None),
    current_user: UserContext = Depends(get_current_user),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    session_manager: SessionManager = Depends(get_session_manager),
):
    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )

    # Always show only the current user's connections - never return other users' connections
    connections = broker_service.list_connections(
        user_id=current_user.user_id,
    )
    zerodha_connections = _visible_connections(connections, "zerodha", connection_id)
    if connection_id and not zerodha_connections:
        raise ServiceError(
            "Connection not found", error_code="not_found", http_status=404
        )

    # Return ALL connections with their actual status (connected/expired/missing)
    statuses = []
    for conn in zerodha_connections:
        try:
            bundle = session_manager.get_token_bundle("zerodha", connection_id=conn.id)
            
            # Determine token status
            token_status: Literal["valid", "expired", "missing"] = "missing"
            is_connected = False
            expires_at_val = None
            broker_user_id = None

            if bundle is not None and bundle.access_token is not None:
                broker_user_id = bundle.broker_user_id
                # Check token expiration
                expires_dt = None
                
                # First check bundle.expires_at
                if bundle.expires_at:
                    expires_dt = bundle.expires_at
                    if isinstance(expires_dt, str):
                        expires_dt = datetime.fromisoformat(expires_dt)
                    if expires_dt.tzinfo is None:
                        expires_dt = expires_dt.replace(tzinfo=timezone.utc)
                
                # If no expires_at, extract from JWT token
                if not expires_dt:
                    expires_dt = _extract_jwt_expiration(bundle.access_token)
                
                if expires_dt:
                    expires_at_val = expires_dt.isoformat() if hasattr(expires_dt, 'isoformat') else str(expires_dt)
                    if datetime.now(timezone.utc) >= expires_dt:
                        token_status = "expired"
                    else:
                        token_status = "valid"
                        is_connected = True
                else:
                    token_status = "expired"
        except Exception as e:
            LOGGER.error(f"Error getting zerodha bundle for connection {conn.id}: {e}")
            token_status = "missing"
            is_connected = False
            broker_user_id = None
            expires_at_val = None

        statuses.append(
            {
                "connection_id": conn.id,
                "user_id": conn.user_id,
                "connected": is_connected,
                "broker_user_id": broker_user_id,
                "token_updated_at": (
                    conn.token_updated_at.isoformat()
                    if conn.token_updated_at
                    else None
                ),
                "expires_at": expires_at_val,
                "token_status": token_status,
            }
        )
    return {"connections": statuses}


@zerodha_router.post("/disconnect")
def zerodha_disconnect(
    current_user: UserContext = Depends(get_current_user),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    session_manager: SessionManager = Depends(get_session_manager),
):
    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )

    # Get connection ID before disconnecting
    connections = broker_service.list_connections(
        user_id=current_user.user_id,
    )
    zerodha_conns = [c for c in connections if c.broker_name == "zerodha"]
    connection_id = zerodha_conns[0].id if zerodha_conns else None

    # Disconnect broker tokens
    session_manager.disconnect(
        "zerodha",
        user_id=current_user.user_id,
    )

    # Evict any sessions using this connection
    if connection_id:
        from api.dependencies import get_session_registry

        registry = get_session_registry()
        evicted = registry.evict_by_connection(connection_id)
        LOGGER.info(f"Evicted {evicted} sessions after Zerodha disconnect")

    return {"disconnected": True, "broker": "zerodha"}


class TradebookUploadResponse(BaseModel):
    rows_ingested: int
    symbols_covered: int
    errors: list[str]


@zerodha_router.post("/tradebook/upload", response_model=TradebookUploadResponse)
async def zerodha_tradebook_upload(
    file: UploadFile = File(...),
    current_user: UserContext = Depends(get_current_user),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
):
    """Upload Zerodha tradebook CSV."""
    from api.dependencies import get_trades_service

    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )

    content = await file.read()
    text_content = content.decode("utf-8")

    # Account identity is stable via BrokerConnection.broker_user_id. Only
    # scope automatically when exactly one Zerodha account is connected.
    connections = [
        connection
        for connection in broker_service.list_connections(
            user_id=current_user.user_id
        )
        if connection.broker_name == "zerodha" and connection.broker_user_id
    ]
    broker_account_id = (
        connections[0].broker_user_id if len(connections) == 1 else None
    )

    trades_service = get_trades_service()
    result = trades_service.upload_zerodha_tradebook(
        current_user.user_id,
        text_content,
        broker_account_id=broker_account_id,
    )

    return TradebookUploadResponse(**result)


@router.post("/disconnect")
def upstox_disconnect(
    current_user: UserContext = Depends(get_current_user),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
    session_manager: SessionManager = Depends(get_session_manager),
):
    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )

    # Get connection ID before disconnecting
    connections = broker_service.list_connections(
        user_id=current_user.user_id,
    )
    upstox_conns = [c for c in connections if c.broker_name == "upstox"]
    connection_id = upstox_conns[0].id if upstox_conns else None

    # Disconnect broker tokens
    session_manager.disconnect(
        "upstox",
        user_id=current_user.user_id,
    )

    # Evict any sessions using this connection
    if connection_id:
        from api.dependencies import get_session_registry

        registry = get_session_registry()
        evicted = registry.evict_by_connection(connection_id)
        LOGGER.info(f"Evicted {evicted} sessions after Upstox disconnect")

    return {"disconnected": True, "broker": "upstox"}


@router.post("/trades/sync")
def upstox_trades_sync(
    days: int = Query(default=400, ge=1, le=400),
    current_user: UserContext = Depends(get_current_user),
    session_manager: SessionManager = Depends(get_session_manager),
    broker_service: BrokerConnectionService = Depends(get_broker_connection_service),
):
    """Sync Upstox orders/trades to user_trades table."""
    if not current_user.user_id:
        raise ServiceError(
            "User context missing", error_code="unauthorized", http_status=401
        )

    from api.dependencies import JOB_TRADES_SYNC, get_job_runner

    connections = broker_service.list_connections(
        user_id=current_user.user_id,
    )
    upstox_conns = [
        c
        for c in connections
        if c.broker_name == "upstox" and c.user_id == current_user.user_id
    ]
    if not upstox_conns:
        raise ServiceError(
            "No Upstox connection found", error_code="no_connection", http_status=404
        )

    connection = upstox_conns[0]
    token_bundle = session_manager.get_token_bundle(
        "upstox", connection_id=connection.id
    )
    if not token_bundle:
        raise ServiceError(
            "Upstox not connected", error_code="not_connected", http_status=409
        )

    job_runner = get_job_runner()
    job_id = job_runner.start_job(
        session_id=f"trades-sync-{current_user.user_id}",
        job_type=JOB_TRADES_SYNC,
        payload={
            "user_id": current_user.user_id,
            "connection_id": connection.id,
            "days": days,
        },
    )

    return {"job_id": job_id}
