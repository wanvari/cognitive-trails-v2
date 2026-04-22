"""AI chat history collector for Claude and ChatGPT exports."""

from __future__ import annotations

import json
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from db import fetch_collector_state, upsert_collector_state
from models import CollectionSummary, ConversationRecord, RawEvent
from pipeline.dedup import compute_content_hash, conversation_exists, derive_conversation_id
from pipeline.ingest import (
    file_sha256,
    insert_conversations,
    insert_events,
    processed_export_exists,
    record_processed_export,
)
from utils import now_ts


def _parse_isoish_timestamp(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).replace("Z", "+00:00")
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return None


def _load_export_payload(path: Path) -> Any:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            json_members = [name for name in archive.namelist() if name.lower().endswith(".json")]
            if not json_members:
                raise ValueError(f"No JSON file found inside archive: {path.name}")
            preferred_member = next(
                (
                    name
                    for name in json_members
                    if Path(name).name.lower() == "conversations.json"
                ),
                json_members[0],
            )
            with archive.open(preferred_member) as handle:
                return json.loads(handle.read().decode("utf-8"))
    return json.loads(path.read_text(encoding="utf-8"))


def detect_format(payload: Any) -> str:
    if isinstance(payload, list) and payload:
        sample = payload[0]
        if all(key in sample for key in ("uuid", "name", "chat_messages")):
            return "claude"
        if all(key in sample for key in ("id", "title", "mapping")):
            return "chatgpt"
    raise ValueError(f"Unrecognized chat export format. Sample: {str(payload)[:300]}")


def _flatten_claude_messages(conversation: dict[str, Any]) -> tuple[str, int | None, int]:
    messages = conversation.get("chat_messages", []) or []
    ordered = sorted(messages, key=lambda item: _parse_isoish_timestamp(item.get("created_at")) or 0)
    lines: list[str] = []
    started_at: int | None = None
    for message in ordered:
        timestamp = _parse_isoish_timestamp(message.get("created_at"))
        if started_at is None and timestamp is not None:
            started_at = timestamp
        sender = message.get("sender") or message.get("role") or "unknown"
        text = message.get("text") or message.get("content") or ""
        lines.append(f"{sender}: {text}")
    return "\n".join(lines).strip(), started_at, len(ordered)


def _flatten_chatgpt_messages(conversation: dict[str, Any]) -> tuple[str, int | None, int]:
    mapping = conversation.get("mapping", {}) or {}
    extracted: list[tuple[int, str]] = []
    for node in mapping.values():
        message = node.get("message") or {}
        if not message:
            continue
        author = ((message.get("author") or {}).get("role")) or "unknown"
        content = message.get("content") or {}
        parts = content.get("parts") or []
        text = " ".join(part for part in parts if isinstance(part, str)).strip()
        if not text:
            continue
        created_at = message.get("create_time")
        timestamp = _parse_isoish_timestamp(created_at) or 0
        extracted.append((timestamp, f"{author}: {text}"))
    extracted.sort(key=lambda item: item[0])
    started_at = extracted[0][0] if extracted else None
    return "\n".join(text for _, text in extracted).strip(), started_at, len(extracted)


def _fallback_title(text: str, *, limit: int = 80) -> str | None:
    for line in text.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        if ":" in cleaned:
            _, _, cleaned = cleaned.partition(":")
            cleaned = cleaned.strip()
        if not cleaned:
            continue
        return cleaned[:limit]
    return None


def _conversation_to_records(
    source: str,
    conversation: dict[str, Any],
) -> tuple[ConversationRecord, RawEvent]:
    if source == "claude":
        text, started_at, message_count = _flatten_claude_messages(conversation)
        conversation_id = conversation.get("uuid") or derive_conversation_id(
            source, text.splitlines()[0] if text else "", started_at
        )
        title = conversation.get("name")
    else:
        text, started_at, message_count = _flatten_chatgpt_messages(conversation)
        conversation_id = conversation.get("id") or derive_conversation_id(
            source, text.splitlines()[0] if text else "", started_at
        )
        title = conversation.get("title")

    title = title or _fallback_title(text) or ""

    record = ConversationRecord(
        conversation_id=conversation_id,
        source=source,
        title=title,
        started_at=started_at,
        message_count=message_count,
        raw_content=json.dumps(conversation, ensure_ascii=False, sort_keys=True),
    )
    event_payload = {
        "conversation_id": conversation_id,
        "source": source,
        "title": title,
        "started_at": started_at or 0,
        "message_count": message_count,
        "text": text,
    }
    event = RawEvent(
        source=f"chat_{source}" if source != "chatgpt" else "chat_openai",
        external_id=conversation_id,
        timestamp=started_at or 0,
        raw_content=event_payload,
        content_hash=compute_content_hash(event_payload),
    )
    if source == "claude":
        event.source = "chat_claude"
    return record, event


def _archive_path(processed_dir: Path, original: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return processed_dir / f"{original.stem}_{timestamp}{original.suffix}"


def _existing_conversation_row(conn, conversation_id: str):
    return conn.execute(
        """
        SELECT conversation_id, raw_content, message_count
        FROM conversations
        WHERE conversation_id = ?
        """,
        (conversation_id,),
    ).fetchone()


def _update_existing_conversation(conn, record: ConversationRecord, event: RawEvent) -> None:
    conn.execute(
        """
        UPDATE conversations
        SET title = ?, started_at = ?, message_count = ?, raw_content = ?
        WHERE conversation_id = ?
        """,
        (
            record.title,
            record.started_at,
            record.message_count,
            record.raw_content,
            record.conversation_id,
        ),
    )
    updated_rows = conn.execute(
        """
        UPDATE events
        SET timestamp = ?, collected_at = ?, raw_content = ?, content_hash = ?, processed = 0
        WHERE source = ? AND external_id = ?
        """,
        (
            event.timestamp,
            now_ts(),
            json.dumps(event.raw_content, ensure_ascii=False, sort_keys=True),
            event.content_hash,
            event.source,
            event.external_id,
        ),
    ).rowcount
    if updated_rows == 0:
        insert_events(conn, [event])


def collect(conn, inbox: Path, *, dry_run: bool = False) -> CollectionSummary:
    summary = CollectionSummary(source="chat")
    summary.metadata["updated"] = 0
    state = fetch_collector_state(conn, "chat")
    processed_dir = inbox / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)
    export_files = sorted(
        [
            path
            for path in inbox.iterdir()
            if path.is_file() and path.suffix.lower() in {".json", ".zip"}
        ]
    )
    seen_in_run: set[str] = set()
    for export_path in export_files:
        file_hash = file_sha256(export_path)
        if processed_export_exists(conn, file_hash):
            summary.skipped += 1
            continue
        summary.found += 1
        try:
            payload = _load_export_payload(export_path)
            fmt = detect_format(payload)
        except Exception as exc:
            summary.errors.append(str(exc))
            summary.skipped += 1
            continue

        file_conversations = 0
        new_conversations = 0
        new_records: list[ConversationRecord] = []
        new_events: list[RawEvent] = []

        for conversation in payload:
            file_conversations += 1
            record, event = _conversation_to_records(fmt, conversation)
            if record.message_count == 0 or not str(event.raw_content.get("text", "")).strip():
                summary.skipped += 1
                continue
            if record.conversation_id in seen_in_run:
                summary.skipped += 1
                continue
            existing = _existing_conversation_row(conn, record.conversation_id)
            if existing:
                if str(existing["raw_content"] or "") == record.raw_content:
                    summary.skipped += 1
                    continue
                if not dry_run:
                    _update_existing_conversation(conn, record, event)
                summary.metadata["updated"] += 1
                seen_in_run.add(record.conversation_id)
                continue
            if conversation_exists(conn, record.conversation_id):
                summary.skipped += 1
                continue
            seen_in_run.add(record.conversation_id)
            new_conversations += 1
            new_records.append(record)
            new_events.append(event)

        if not dry_run:
            insert_conversations(conn, new_records)
            inserted_events, skipped_events = insert_events(conn, new_events)
            new_conversations = min(new_conversations, inserted_events)
            record_processed_export(
                conn,
                filename=export_path.name,
                file_hash=file_hash,
                conversation_count=file_conversations,
                new_conversations=new_conversations,
            )
            archived = _archive_path(processed_dir, export_path)
            export_path.rename(archived)
            summary.archived_files.append(archived)
            summary.skipped += skipped_events
        summary.new += new_conversations
        summary.events.extend(new_events)
        summary.conversations.extend(new_records)

    if not dry_run:
        upsert_collector_state(
            conn,
            "chat",
            last_run_at=now_ts(),
            last_event_timestamp=state["last_event_timestamp"],
            metadata=state["metadata"],
        )
    return summary
