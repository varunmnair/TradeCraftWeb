from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from dotenv import load_dotenv
from sqlalchemy import pool

from alembic import context

# Alembic is invoked directly (`python -m alembic upgrade head`), so it must load
# .env itself before db.database resolves DATABASE_URL at import time.
load_dotenv()

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from db.database import DATABASE_URL, create_database_engine, normalize_database_url  # noqa: E402
from db.models import Base  # noqa: E402

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
target_metadata = Base.metadata


def _migration_url() -> str:
    """Resolve DATABASE_URL at migration time (tests may set it after import)."""
    raw = os.getenv("DATABASE_URL")
    return normalize_database_url(raw) if raw else DATABASE_URL


def run_migrations_offline() -> None:
    context.configure(
        url=_migration_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_database_engine(_migration_url(), poolclass=pool.NullPool)

    with connectable.connect() as connection:
        # MySQL Alembic version IDs in this repo exceed the default VARCHAR(32).
        # Pre-create a wider version table on fresh MySQL databases only.
        if connection.dialect.name == "mysql":
            connection.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS alembic_version ("
                "version_num VARCHAR(64) NOT NULL, "
                "PRIMARY KEY (version_num))"
            )
            # MySQL DDL commits implicitly, but SQLAlchemy may still track an
            # implicit transaction. Commit it before Alembic manages its own
            # per-migration transaction so version stamping is persisted.
            connection.commit()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
