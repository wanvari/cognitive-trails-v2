from __future__ import annotations

import shutil
from pathlib import Path

from collectors import chat_history, chrome, obsidian
from db import fetch_collector_state
from pipeline.ingest import processed_export_exists
from utils import chrome_time_to_unix


def test_chrome_timestamp_conversion() -> None:
    assert chrome_time_to_unix(11644473600 * 1_000_000) == 0
    assert chrome_time_to_unix((11644473600 + 100) * 1_000_000) == 100


def test_chrome_exclusion_patterns() -> None:
    assert chrome.should_exclude_url("chrome://settings")
    assert chrome.should_exclude_url("http://localhost:3000")
    assert chrome.should_exclude_url("https://google.com/search?q=test")
    assert not chrome.should_exclude_url("https://en.wikipedia.org/wiki/Mechanism_design")


def test_chrome_collector_twice_collects_zero_new(db_conn, copied_chrome_profile: Path) -> None:
    first = chrome.collect(db_conn, copied_chrome_profile)
    second = chrome.collect(db_conn, copied_chrome_profile)
    assert first.new > 0
    assert second.new == 0
    state = fetch_collector_state(db_conn, "chrome")
    assert state["last_event_timestamp"] is not None


def test_claude_and_chatgpt_format_detection() -> None:
    claude_payload = chat_history._load_export_payload(  # noqa: SLF001
        Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "claude_export.json"
    )
    chatgpt_payload = chat_history._load_export_payload(  # noqa: SLF001
        Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "chatgpt_export.json"
    )
    assert chat_history.detect_format(claude_payload) == "claude"
    assert chat_history.detect_format(chatgpt_payload) == "chatgpt"


def test_unknown_chat_format_skips_without_crashing(db_conn, copied_inbox: Path) -> None:
    bad_file = copied_inbox / "unknown.json"
    bad_file.write_text('{"unexpected": "shape"}', encoding="utf-8")
    summary = chat_history.collect(db_conn, copied_inbox)
    assert summary.new == 0
    assert summary.errors
    assert bad_file.exists()


def test_processed_chat_exports_are_archived(db_conn, copied_inbox: Path) -> None:
    source = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "claude_export.json"
    shutil.copy2(source, copied_inbox / source.name)
    summary = chat_history.collect(db_conn, copied_inbox)
    assert summary.new == 10
    assert not (copied_inbox / source.name).exists()
    archived = list((copied_inbox / "processed").glob("claude_export_*.json"))
    assert len(archived) == 1
    assert processed_export_exists(db_conn, chat_history.file_sha256(archived[0])) is True


def test_claude_blank_title_falls_back_to_first_message() -> None:
    conversation = {
        "uuid": "conv-1",
        "name": "",
        "chat_messages": [
            {
                "sender": "human",
                "created_at": "2026-04-20T10:00:00Z",
                "text": "How should I structure a personal research system?",
            }
        ],
    }
    record, event = chat_history._conversation_to_records("claude", conversation)  # noqa: SLF001
    assert record.title == "How should I structure a personal research system?"
    assert "How should I structure a personal research system?" in event.raw_content["text"]


def test_claude_empty_conversations_are_skipped(db_conn, copied_inbox: Path) -> None:
    export_path = copied_inbox / "empty_conversation.json"
    export_path.write_text(
        """
[
  {
    "uuid": "empty-1",
    "name": "",
    "chat_messages": []
  }
]
""".strip(),
        encoding="utf-8",
    )
    summary = chat_history.collect(db_conn, copied_inbox)
    assert summary.new == 0
    assert db_conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_obsidian_does_not_reprocess_unchanged_notes(
    db_conn, copied_obsidian_vault: Path
) -> None:
    first = obsidian.collect(
        db_conn,
        copied_obsidian_vault,
        excluded_folders=["Templates", "Attachments"],
        excluded_tags=[],
    )
    second = obsidian.collect(
        db_conn,
        copied_obsidian_vault,
        excluded_folders=["Templates", "Attachments"],
        excluded_tags=[],
    )
    assert first.new > 0
    assert second.new == 0
