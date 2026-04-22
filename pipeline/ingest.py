"""Database write helpers for collected data."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable

from models import ConversationRecord, RawEvent
from utils import now_ts, sha256_bytes


def insert_events(conn: sqlite3.Connection, events: Iterable[RawEvent]) -> tuple[int, int]:
    inserted = 0
    skipped = 0
    for event in events:
        try:
            conn.execute(
                """
                INSERT INTO events(source, external_id, content_hash, timestamp, collected_at, raw_content)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event.source,
                    event.external_id,
                    event.content_hash,
                    event.timestamp,
                    now_ts(),
                    json.dumps(event.raw_content, ensure_ascii=False, sort_keys=True)
                    if not isinstance(event.raw_content, str)
                    else event.raw_content,
                ),
            )
            inserted += 1
        except sqlite3.IntegrityError:
            skipped += 1
    return inserted, skipped


def insert_conversations(
    conn: sqlite3.Connection, conversations: Iterable[ConversationRecord]
) -> tuple[int, int]:
    inserted = 0
    skipped = 0
    for conversation in conversations:
        try:
            conn.execute(
                """
                INSERT INTO conversations(conversation_id, source, title, started_at, message_count, raw_content)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation.conversation_id,
                    conversation.source,
                    conversation.title,
                    conversation.started_at,
                    conversation.message_count,
                    conversation.raw_content,
                ),
            )
            inserted += 1
        except sqlite3.IntegrityError:
            skipped += 1
    return inserted, skipped


def processed_export_exists(conn: sqlite3.Connection, file_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM processed_exports WHERE file_hash = ?",
        (file_hash,),
    ).fetchone()
    return row is not None


def record_processed_export(
    conn: sqlite3.Connection,
    *,
    filename: str,
    file_hash: str,
    conversation_count: int,
    new_conversations: int,
) -> None:
    conn.execute(
        """
        INSERT INTO processed_exports(filename, file_hash, processed_at, conversation_count, new_conversations)
        VALUES (?, ?, ?, ?, ?)
        """,
        (filename, file_hash, now_ts(), conversation_count, new_conversations),
    )


def file_sha256(path: Path) -> str:
    return sha256_bytes(path.read_bytes())
