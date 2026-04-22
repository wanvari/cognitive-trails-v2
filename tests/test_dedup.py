from __future__ import annotations

import shutil
from pathlib import Path

from collectors import chat_history


def test_processing_same_claude_export_twice_is_idempotent(db_conn, copied_inbox: Path) -> None:
    fixture = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "claude_export.json"
    shutil.copy2(fixture, copied_inbox / fixture.name)
    first = chat_history.collect(db_conn, copied_inbox)
    archived = next((copied_inbox / "processed").glob("claude_export_*.json"))
    shutil.copy2(archived, copied_inbox / fixture.name)
    second = chat_history.collect(db_conn, copied_inbox)

    conversations = db_conn.execute("SELECT COUNT(*) AS count FROM conversations").fetchone()["count"]
    processed_exports = db_conn.execute("SELECT COUNT(*) AS count FROM processed_exports").fetchone()["count"]

    assert first.new == 10
    assert second.new == 0
    assert conversations == 10
    assert processed_exports == 1


def test_processing_overlap_export_adds_only_new_conversations(db_conn, copied_inbox: Path) -> None:
    fixture_root = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
    shutil.copy2(fixture_root / "claude_export.json", copied_inbox / "claude_export.json")
    chat_history.collect(db_conn, copied_inbox)
    shutil.copy2(
        fixture_root / "claude_export_overlap.json",
        copied_inbox / "claude_export_overlap.json",
    )
    summary = chat_history.collect(db_conn, copied_inbox)

    conversations = db_conn.execute("SELECT COUNT(*) AS count FROM conversations").fetchone()["count"]
    events = db_conn.execute("SELECT COUNT(*) AS count FROM events WHERE source = 'chat_claude'").fetchone()["count"]

    assert summary.new == 5
    assert conversations == 15
    assert events == 15


def test_processing_updated_export_refreshes_existing_conversation(db_conn, copied_inbox: Path) -> None:
    first_export = copied_inbox / "claude_export.json"
    first_export.write_text(
        """
[
  {
    "uuid": "conv-1",
    "name": "OpenClaw",
    "chat_messages": [
      {
        "sender": "human",
        "created_at": "2026-04-20T10:00:00Z",
        "text": "What Mac mini should I buy?"
      }
    ]
  }
]
""".strip(),
        encoding="utf-8",
    )
    first = chat_history.collect(db_conn, copied_inbox)
    db_conn.execute("UPDATE events SET processed = 1")

    second_export = copied_inbox / "claude_export_incremental.json"
    second_export.write_text(
        """
[
  {
    "uuid": "conv-1",
    "name": "OpenClaw",
    "chat_messages": [
      {
        "sender": "human",
        "created_at": "2026-04-20T10:00:00Z",
        "text": "What Mac mini should I buy?"
      },
      {
        "sender": "assistant",
        "created_at": "2026-04-20T10:01:00Z",
        "text": "You likely want at least 32GB RAM for local models."
      }
    ]
  }
]
""".strip(),
        encoding="utf-8",
    )
    second = chat_history.collect(db_conn, copied_inbox)

    conversation = db_conn.execute(
        "SELECT message_count, raw_content FROM conversations WHERE conversation_id = 'conv-1'"
    ).fetchone()
    event = db_conn.execute(
        "SELECT processed, raw_content FROM events WHERE source = 'chat_claude' AND external_id = 'conv-1'"
    ).fetchone()

    assert first.new == 1
    assert second.new == 0
    assert second.metadata["updated"] == 1
    assert conversation["message_count"] == 2
    assert "32GB RAM" in conversation["raw_content"]
    assert event["processed"] == 0
    assert "32GB RAM" in event["raw_content"]
