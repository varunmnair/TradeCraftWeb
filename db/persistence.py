"""Small dialect-aware persistence helpers.

Business services should use session-based operations or this helper instead of
embedding database-specific SQL. The helper keeps SQLite ``ON CONFLICT`` and
MySQL ``ON DUPLICATE KEY UPDATE`` in one place while relying on the existing
model unique constraints for identity.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session


def upsert_records(
    session: Session,
    model: type,
    rows: Iterable[Mapping[str, Any]],
    *,
    key_columns: Sequence[str],
    update_columns: Sequence[str] | None = None,
) -> int:
    """Insert or update ``rows`` atomically using the model's unique key.

    ``key_columns`` must match an existing unique constraint. Returns the number
    of rows submitted. Existing unique constraints and business semantics stay
    in the model; only the dialect-specific statement is centralized here.
    """
    materialized = [dict(row) for row in rows]
    if not materialized:
        return 0

    keys = list(key_columns)
    if not keys:
        raise ValueError("key_columns must not be empty")

    updates = list(update_columns) if update_columns is not None else [
        name for name in materialized[0] if name not in keys
    ]

    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        statement = sqlite_insert(model).values(materialized)
        if updates:
            statement = statement.on_conflict_do_update(
                index_elements=keys,
                set_={name: getattr(statement.excluded, name) for name in updates},
            )
        else:
            statement = statement.on_conflict_do_nothing(index_elements=keys)
    elif dialect == "mysql":
        statement = mysql_insert(model).values(materialized)
        if updates:
            values = {name: getattr(statement.inserted, name) for name in updates}
            statement = statement.on_duplicate_key_update(**values)
        else:
            # MySQL requires an assignment; assign the first key to itself.
            statement = statement.on_duplicate_key_update(
                **{keys[0]: getattr(statement.inserted, keys[0])}
            )
    else:
        raise ValueError(f"Unsupported database dialect for upsert: {dialect}")

    session.execute(statement)
    return len(materialized)
