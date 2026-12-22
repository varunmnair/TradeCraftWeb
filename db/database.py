"""
SQLAlchemy database utilities.

Database Configuration:
-----------------------
``DATABASE_URL`` is the single database selection mechanism.

Supported URLs:
- SQLite: ``sqlite:///./data/tradecraftx.db``
- MySQL:  ``mysql+pymysql://user:password@host:3306/tradecraftweb``

A plain ``mysql://`` URL is normalized to the PyMySQL driver so only one MySQL
driver is used. When ``DATABASE_URL`` is unset, the development default is
``sqlite:///./data/tradecraftx.db``.

Dialect-specific engine settings are centralized here. Business services use
the shared session factory and must not branch on the database backend.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import Table, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import declarative_base, sessionmaker

# Default database path - ./data/tradecraftx.db
DATA_DIR = Path("data")
DEFAULT_SQLITE_PATH = DATA_DIR / "tradecraftx.db"


class DatabaseConfigError(ValueError):
    """Raised when DATABASE_URL selects an unsupported database/driver."""


def normalize_database_url(url: str | None) -> str:
    """Return a supported, canonical database URL.

    ``mysql://`` is normalized to ``mysql+pymysql://``. MySQL connections are
    forced to ``utf8mb4``; credentials are preserved but never logged here.
    """
    if not url:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"
    if not url.strip():
        raise DatabaseConfigError("DATABASE_URL must not be blank")

    parsed = make_url(url)
    backend = parsed.get_backend_name()

    if backend == "sqlite":
        if parsed.database and parsed.database != ":memory:":
            database_path = Path(parsed.database)
            if not database_path.is_absolute():
                database_path.parent.mkdir(parents=True, exist_ok=True)
        return parsed.render_as_string(hide_password=False)

    if backend == "mysql":
        # One driver only. Plain mysql:// and other mysql+<driver> URLs are
        # normalized to PyMySQL rather than introducing competing drivers.
        if parsed.drivername != "mysql+pymysql":
            parsed = parsed.set(drivername="mysql+pymysql")
        parsed = parsed.update_query_dict({"charset": "utf8mb4"})
        return parsed.render_as_string(hide_password=False)

    raise DatabaseConfigError(
        "Unsupported DATABASE_URL dialect; use sqlite:///... or mysql+pymysql://..."
    )


def build_engine_kwargs(url: str, *, poolclass: type | None = None) -> dict[str, Any]:
    """Build conservative, dialect-specific SQLAlchemy engine arguments."""
    parsed = make_url(url)
    backend = parsed.get_backend_name()

    if backend == "sqlite":
        kwargs: dict[str, Any] = {"connect_args": {"check_same_thread": False}}
        if poolclass is None:
            kwargs.update(
                pool_size=5,
                max_overflow=10,
                pool_pre_ping=True,
            )
        return kwargs

    if backend == "mysql":
        kwargs = {
            "connect_args": {
                "connect_timeout": 10,
                "read_timeout": 30,
                "write_timeout": 30,
            }
        }
        if poolclass is None:
            # Conservative pool for a single application instance.
            kwargs.update(
                pool_size=5,
                max_overflow=5,
                pool_timeout=30,
                pool_recycle=1800,
                pool_pre_ping=True,
            )
        return kwargs

    raise DatabaseConfigError(
        "Unsupported DATABASE_URL dialect; use sqlite:///... or mysql+pymysql://..."
    )


def _set_sqlite_pragmas(dbapi_connection, connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
    finally:
        cursor.close()


def _set_mysql_time_zone(dbapi_connection, connection_record) -> None:
    """Keep ``func.now()`` and Python UTC writes on the same clock."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("SET time_zone = '+00:00'")
    finally:
        cursor.close()


def _set_mysql_table_defaults(target, connection, **kw) -> None:
    """Apply utf8mb4/InnoDB defaults to MySQL tables created by models/Alembic.

    MySQL reads table dialect options from ``Table.dialect_kwargs`` during DDL
    compilation; mutating that mapping here covers both ``create_all`` and
    Alembic ``op.create_table`` without per-model branches.
    """
    if connection.dialect.name != "mysql":
        return
    target.dialect_kwargs.setdefault("mysql_engine", "InnoDB")
    target.dialect_kwargs.setdefault("mysql_charset", "utf8mb4")
    target.dialect_kwargs.setdefault("mysql_collate", "utf8mb4_bin")


event.listen(Table, "before_create", _set_mysql_table_defaults)


def create_database_engine(
    url: str | None = None,
    *,
    poolclass: type | None = None,
    **overrides: Any,
):
    """Create an engine using the centralized dialect configuration."""
    resolved_url = normalize_database_url(url if url is not None else os.getenv("DATABASE_URL"))
    kwargs = build_engine_kwargs(resolved_url, poolclass=poolclass)
    kwargs.update(overrides)
    created_engine = create_engine(resolved_url, poolclass=poolclass, **kwargs)

    backend = make_url(resolved_url).get_backend_name()
    if backend == "sqlite":
        event.listen(created_engine, "connect", _set_sqlite_pragmas)
    elif backend == "mysql":
        event.listen(created_engine, "connect", _set_mysql_time_zone)

    return created_engine


# Determine database URL from the single supported environment variable.
DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL"))

# Shared application engine/session factory.
engine = create_database_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for models.
Base = declarative_base()


def get_db():
    """Dependency for FastAPI endpoints."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
