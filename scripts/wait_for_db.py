"""Bounded startup check for the configured database.

Used by Docker startup before Alembic migrations. Does not log credentials.
"""

from __future__ import annotations

import os
import sys
import time

from sqlalchemy import text
from sqlalchemy.engine import make_url

# Ensure repo root is importable when run as `python scripts/wait_for_db.py`.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from db.database import create_database_engine, normalize_database_url


def main() -> int:
    raw_url = os.getenv("DATABASE_URL")
    if raw_url is None or not raw_url.strip():
        # Preserve existing local/default behavior (SQLite default resolved by db.database).
        print("DATABASE_URL not set; using application default database configuration.", flush=True)
        return 0

    try:
        url = normalize_database_url(raw_url)
        backend = make_url(url).get_backend_name()
    except Exception as exc:
        print(f"Invalid DATABASE_URL configuration: {exc}", flush=True)
        return 2

    if backend == "sqlite":
        print("SQLite database configured; skipping external DB wait.", flush=True)
        return 0

    timeout_seconds = int(os.getenv("DB_WAIT_TIMEOUT_SECONDS", "60"))
    interval_seconds = float(os.getenv("DB_WAIT_INTERVAL_SECONDS", "2"))
    deadline = time.time() + max(1, timeout_seconds)
    attempt = 0

    safe_target = f"{backend}://{make_url(url).host or 'unknown-host'}:{make_url(url).port or ''}/{make_url(url).database or ''}"
    print(f"Waiting for database readiness ({safe_target})...", flush=True)

    while True:
        attempt += 1
        try:
            engine = create_database_engine(url)
            try:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
            finally:
                engine.dispose()
            print(f"Database is ready (attempt {attempt}).", flush=True)
            return 0
        except Exception as exc:
            if time.time() >= deadline:
                print(
                    f"Database not ready after {attempt} attempts ({timeout_seconds}s): {type(exc).__name__}",
                    flush=True,
                )
                return 1
            print(
                f"Database not ready (attempt {attempt}): {type(exc).__name__}; retrying in {interval_seconds}s",
                flush=True,
            )
            time.sleep(interval_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
