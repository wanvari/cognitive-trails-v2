"""Shared dataclasses for pipeline records."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class RawEvent:
    source: str
    external_id: str | None
    timestamp: int
    raw_content: dict[str, Any] | str
    content_hash: str


@dataclass
class ConversationRecord:
    conversation_id: str
    source: str
    title: str | None
    started_at: int | None
    message_count: int
    raw_content: str


@dataclass
class CollectionSummary:
    source: str
    found: int = 0
    new: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    events: list[RawEvent] = field(default_factory=list)
    conversations: list[ConversationRecord] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    archived_files: list[Path] = field(default_factory=list)
