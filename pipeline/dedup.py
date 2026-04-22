"""Deduplication helpers."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from utils import normalize_content, sha256_text


def compute_content_hash(raw_content: dict[str, Any] | str) -> str:
    return sha256_text(normalize_content(raw_content))


def derive_conversation_id(
    source: str,
    first_message: str | None,
    started_at: int | None,
) -> str:
    seed = json.dumps(
        {"source": source, "first_message": first_message or "", "started_at": started_at or 0},
        sort_keys=True,
    )
    return sha256_text(seed)


def event_exists(conn: sqlite3.Connection, source: str, content_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM events WHERE source = ? AND content_hash = ?",
        (source, content_hash),
    ).fetchone()
    return row is not None


def conversation_exists(conn: sqlite3.Connection, conversation_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM conversations WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchone()
    return row is not None
