"""SQLite helpers."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from schema import SCHEMA_SQL


class DatabaseError(RuntimeError):
    """Raised for critical database failures."""


def connect(db_path: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(db_path)
    except sqlite3.DatabaseError as exc:
        raise DatabaseError(
            "State database may be corrupted. Backup and delete "
            "`state/cognitive_trails.db` to reset. All collection deduplication "
            "state will be lost - reprocessing uploads from inbox may create duplicates."
        ) from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.commit()


@contextmanager
def session(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def fetch_collector_state(conn: sqlite3.Connection, source: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT source, last_run_at, last_event_timestamp, metadata FROM collector_state WHERE source = ?",
        (source,),
    ).fetchone()
    if not row:
        return {"source": source, "last_run_at": None, "last_event_timestamp": None, "metadata": {}}
    return {
        "source": row["source"],
        "last_run_at": row["last_run_at"],
        "last_event_timestamp": row["last_event_timestamp"],
        "metadata": json.loads(row["metadata"]) if row["metadata"] else {},
    }


def upsert_collector_state(
    conn: sqlite3.Connection,
    source: str,
    *,
    last_run_at: int | None,
    last_event_timestamp: int | None,
    metadata: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO collector_state(source, last_run_at, last_event_timestamp, metadata)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(source) DO UPDATE SET
            last_run_at = excluded.last_run_at,
            last_event_timestamp = excluded.last_event_timestamp,
            metadata = excluded.metadata
        """,
        (
            source,
            last_run_at,
            last_event_timestamp,
            json.dumps(metadata or {}, sort_keys=True),
        ),
    )
