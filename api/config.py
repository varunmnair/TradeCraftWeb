"""Centralized configuration for TradeCraftX.

This module provides a single source of truth for all application configuration.
The APP_MODE environment variable controls behavior without changing core logic.
"""

from __future__ import annotations

import os
from typing import Any

# Load dotenv early
from dotenv import load_dotenv

load_dotenv()

from db.database import DATABASE_URL as RESOLVED_DATABASE_URL  # noqa: E402


class ConfigError(Exception):
    """Raised when required configuration is missing in production mode."""

    pass


def _get_env(key: str, default: str | None = None) -> str | None:
    """Get environment variable, returning default if not set."""
    return os.getenv(key, default)


def _get_bool_env(key: str, default: bool = False) -> bool:
    """Get boolean environment variable."""
    return _get_env(key, str(default)).lower() in ("1", "true", "yes")


# ============================================================================
# APP MODE - Primary Switch
# ============================================================================

APP_MODE = _get_env("APP_MODE", "dev").lower()
IS_DEV = APP_MODE == "dev"
IS_PROD = APP_MODE == "prod"

# Legacy support - these still work but are not required
# DEV_MODE and HOSTED_MODE can override for backward compatibility
_LEGACY_DEV_MODE = _get_bool_env("DEV_MODE", True)
_LEGACY_HOSTED_MODE = _get_bool_env("HOSTED_MODE", False)

# For now, allow legacy env vars to influence behavior if explicitly set
# This maintains backward compatibility
if "DEV_MODE" in os.environ:
    IS_DEV = _LEGACY_DEV_MODE
    IS_PROD = not _LEGACY_DEV_MODE
if "HOSTED_MODE" in os.environ:
    # HOSTED_MODE=1 implies prod mode
    if _LEGACY_HOSTED_MODE:
        IS_PROD = True
        IS_DEV = False

# ============================================================================
# Security Configuration
# ============================================================================

JWT_SECRET = _get_env("JWT_SECRET", "dev-secret-key" if IS_DEV else None)
JWT_ALGORITHM = _get_env("JWT_ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRES_SECONDS = int(_get_env("ACCESS_TOKEN_EXPIRES", "900"))
REFRESH_TOKEN_EXPIRES_SECONDS = int(
    _get_env("REFRESH_TOKEN_EXPIRES", "604800")
)  # 7 days

# Cookie settings
REFRESH_TOKEN_COOKIE_NAME = "refresh_token"
REFRESH_TOKEN_COOKIE_MAX_AGE = 60 * 60 * 24 * 7  # 7 days in seconds

# Cookie security - Secure in prod by default, can be overridden via env var
COOKIE_SECURE = _get_bool_env("COOKIE_SECURE", IS_PROD)
COOKIE_SAMESITE = (
    "lax" if not _get_env("COOKIE_SAMESITE") else _get_env("COOKIE_SAMESITE")
)

# Browser page to return to after a broker OAuth callback. Popup windows still
# close automatically; full-page mobile redirects land back on this route.
# Only origins in this explicit allowlist may receive a callback redirect.
OAUTH_RETURN_PATH = "/broker-connections"
_default_oauth_origin = "http://localhost:5173" if IS_DEV else ""
OAUTH_FRONTEND_ORIGIN = (_get_env("OAUTH_FRONTEND_ORIGIN", _default_oauth_origin) or "").rstrip("/")

# CORS origins are also explicitly trusted UI origins. This keeps the built UI
# served from the API origin working without requiring a second env variable.
_cors_origin_values = [
    origin.strip().rstrip("/")
    for origin in (_get_env("CORS_ALLOWED_ORIGINS") or "").split(",")
    if origin.strip() and origin.strip() != "*"
]
_explicit_oauth_origins = [
    origin.strip().rstrip("/")
    for origin in (_get_env("OAUTH_FRONTEND_ORIGINS") or "").split(",")
    if origin.strip()
]
if OAUTH_FRONTEND_ORIGIN:
    _explicit_oauth_origins.insert(0, OAUTH_FRONTEND_ORIGIN)

OAUTH_FRONTEND_ORIGINS = tuple(
    dict.fromkeys(_explicit_oauth_origins + _cors_origin_values)
) or ("http://localhost:5173", "http://localhost:3000")
if not OAUTH_FRONTEND_ORIGIN:
    OAUTH_FRONTEND_ORIGIN = OAUTH_FRONTEND_ORIGINS[0]

OAUTH_RETURN_URL = _get_env(
    "OAUTH_RETURN_URL",
    f"{OAUTH_FRONTEND_ORIGIN}{OAUTH_RETURN_PATH}",
)

# Token encryption - required in prod
TOKEN_ENCRYPTION_KEY = _get_env("TOKEN_ENCRYPTION_KEY")
ALLOW_INSECURE_TOKENS = _get_bool_env("ALLOW_INSECURE_TOKENS", IS_DEV)

# Validate production requirements
if IS_PROD:
    if not JWT_SECRET or JWT_SECRET == "dev-secret-key":
        raise ConfigError("JWT_SECRET must be set in production")
    if not TOKEN_ENCRYPTION_KEY and not ALLOW_INSECURE_TOKENS:
        raise ConfigError(
            "TOKEN_ENCRYPTION_KEY must be set in production, "
            "or set ALLOW_INSECURE_TOKENS=1 for development"
        )

# Warn about optional but important configs
_UPSTOX_TOKEN = _get_env("UPSTOX_ANALYTICS_TOKEN")
if not _UPSTOX_TOKEN:
    import logging
    logging.getLogger("tradecraftx.config").warning(
        "UPSTOX_ANALYTICS_TOKEN not set — OHLCV/market data features will fail silently"
    )

# ============================================================================
# Database Configuration
# ============================================================================

if IS_PROD and not _get_env("DATABASE_URL"):
    raise ConfigError("DATABASE_URL must be set in production")

# Canonical URL from db.database (plain mysql:// is normalized to PyMySQL and
# utf8mb4). Never log this value because it may contain credentials.
DATABASE_URL = RESOLVED_DATABASE_URL

# ============================================================================
# Broker API Keys
# ============================================================================

# Zerodha
KITE_API_KEY = _get_env("KITE_API_KEY")
KITE_API_SECRET = _get_env("KITE_API_SECRET")
KITE_REDIRECT_URI = _get_env(
    "KITE_REDIRECT_URI", "http://localhost:8000/brokers/zerodha/callback"
)

# Upstox
UPSTOX_API_KEY = _get_env("UPSTOX_API_KEY")
UPSTOX_API_SECRET = _get_env("UPSTOX_API_SECRET")
UPSTOX_REDIRECT_URI = _get_env(
    "UPSTOX_REDIRECT_URI", "http://localhost:8000/brokers/upstox/callback"
)

# ============================================================================
# Admin Bootstrap
# ============================================================================

BOOTSTRAP_ADMIN_EMAIL = _get_env("BOOTSTRAP_ADMIN_EMAIL")
BOOTSTRAP_ADMIN_PASSWORD = _get_env("BOOTSTRAP_ADMIN_PASSWORD")

# ============================================================================
# Logging Configuration
# ============================================================================

LOG_LEVEL = _get_env("LOG_LEVEL", "INFO" if IS_DEV else "INFO")

# =============================================================================
# Build / deployment metadata (safe to expose; never include secrets)
# =============================================================================

APP_VERSION = _get_env("APP_VERSION", "0.2.0")
BUILD_COMMIT = _get_env("BUILD_COMMIT", "dev")
BUILD_TIME = _get_env("BUILD_TIME", "")

# ============================================================================
# CORS Configuration
# ============================================================================

# In prod, be more restrictive with CORS
CORS_ALLOWED_ORIGINS = _get_env("CORS_ALLOWED_ORIGINS")
# Default: allow all in dev, restrict in prod
if IS_PROD and not CORS_ALLOWED_ORIGINS:
    CORS_ALLOWED_ORIGINS = ""  # Empty means no CORS - will be handled below
elif not CORS_ALLOWED_ORIGINS:
    CORS_ALLOWED_ORIGINS = "*"

# ============================================================================
# Error Handling
# ============================================================================

# Show detailed errors in dev, sanitize in prod
SHOW_DETAILED_ERRORS = IS_DEV


def get_cors_config() -> dict[str, Any]:
    """Get CORS configuration based on APP_MODE."""
    if CORS_ALLOWED_ORIGINS and CORS_ALLOWED_ORIGINS != "*":
        # Explicit origins set (comma-separated list or single origin)
        origins = [o.strip() for o in CORS_ALLOWED_ORIGINS.split(",") if o.strip()]
    elif CORS_ALLOWED_ORIGINS == "*":
        # Wildcard allowed
        origins = ["*"]
    elif IS_PROD:
        origins = []  # No CORS in prod unless explicitly configured
    else:
        # In dev, allow both localhost:5173 (vite) and localhost:3000 (react)
        origins = [
            "http://localhost:5173",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:3000",
        ]

    return {
        "allow_origins": origins,
        "allow_credentials": True,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
        "expose_headers": ["Content-Disposition"],
    }


def get_error_detail(exc: Exception) -> str:
    """Get error detail based on APP_MODE."""
    if SHOW_DETAILED_ERRORS:
        return str(exc)
    # In prod, return sanitized message
    return "An internal error occurred"
