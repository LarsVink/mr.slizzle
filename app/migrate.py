"""Moves a single-user database to one that holds many users. Everything in it becomes the owner's.

Runs at every start, inside the same transaction that creates missing tables: either all of it
happens or none of it. On a database that is already up to date it does nothing. It only adds
columns and widens primary keys; no existing value is changed or removed.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from app.models import Base, Owned
from app.tenant import OWNER_ID

log = logging.getLogger(__name__)

# The user becomes part of the key of these.
KEYED = {"kv": "key", "memory_notes": "path", "usage_daily": "day"}


def before_create(conn: Connection) -> None:
    if conn.dialect.name != "postgresql":
        return  # SQLite is only used for tests, which start empty
    tables = set(inspect(conn).get_table_names())
    if "settings" not in tables:
        return  # a new database
    conn.execute(text("SET LOCAL lock_timeout = '30s'"))

    def columns(table: str) -> set[str]:
        return {c["name"] for c in inspect(conn).get_columns(table)}

    owned = [m.local_table.name for m in Base.registry.mappers if issubclass(m.class_, Owned)]
    for table in owned:
        # settings and calendar_auth use the user's id as their own id, which is already 1 for the owner
        if table not in tables or table in ("settings", "calendar_auth") or "user_id" in columns(table):
            continue
        log.info("moving table %s to separate users", table)
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER NOT NULL DEFAULT {OWNER_ID}"))
        if table in KEYED:
            key = inspect(conn).get_pk_constraint(table)["name"]
            conn.execute(text(f'ALTER TABLE {table} DROP CONSTRAINT "{key}"'))
            conn.execute(text(f"ALTER TABLE {table} ADD PRIMARY KEY (user_id, {KEYED[table]})"))
        else:
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_user_id ON {table} (user_id)"))
    if "recent_messages" in tables and "seq" not in columns("recent_messages"):
        conn.execute(text("ALTER TABLE recent_messages ADD COLUMN seq INTEGER NOT NULL DEFAULT 0"))
        conn.execute(text("UPDATE recent_messages SET seq = id"))
    if "recent_messages" in tables and "replies" not in columns("recent_messages"):
        conn.execute(text("ALTER TABLE recent_messages ADD COLUMN replies JSON NOT NULL DEFAULT '[]'"))
    if "usage_daily" in tables and "messages" not in columns("usage_daily"):
        conn.execute(text("ALTER TABLE usage_daily ADD COLUMN messages INTEGER NOT NULL DEFAULT 0"))
    for table, column in (("commitments", "task_id"), ("reminders", "task_id"), ("reminders", "place_id")):
        if table in tables and column not in columns(table):
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER"))
    if "reminders" in tables:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reminders_task_id ON reminders (task_id)"))
