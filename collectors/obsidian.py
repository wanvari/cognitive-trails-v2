"""Obsidian vault collector."""

from __future__ import annotations

import re
from pathlib import Path

from db import fetch_collector_state, upsert_collector_state
from models import CollectionSummary, RawEvent
from pipeline.dedup import compute_content_hash
from pipeline.ingest import insert_events
from utils import now_ts


WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
TAG_RE = re.compile(r"(?<!\w)#([A-Za-z0-9_/-]+)")


def _extract_title(content: str, path: Path) -> str:
    for line in content.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.stem


def _is_excluded(path: Path, vault: Path, excluded_folders: list[str]) -> bool:
    parts = path.relative_to(vault).parts
    return any(part in excluded_folders for part in parts[:-1])


def collect(
    conn,
    vault: Path,
    *,
    excluded_folders: list[str],
    excluded_tags: list[str],
    dry_run: bool = False,
) -> CollectionSummary:
    summary = CollectionSummary(source="obsidian")
    state = fetch_collector_state(conn, "obsidian")
    metadata = state["metadata"] or {}
    mtimes: dict[str, float] = metadata.get("mtimes", {})
    new_mtimes = dict(mtimes)
    latest_timestamp = state["last_event_timestamp"] or 0

    if not vault.exists():
        raise FileNotFoundError(f"Obsidian vault not found: {vault}")

    for path in sorted(vault.rglob("*.md")):
        if _is_excluded(path, vault, excluded_folders):
            continue
        stat = path.stat()
        rel_path = str(path.relative_to(vault))
        current_mtime = stat.st_mtime
        previous_mtime = mtimes.get(rel_path)
        if previous_mtime is not None and current_mtime <= previous_mtime:
            summary.skipped += 1
            continue

        summary.found += 1
        content = path.read_text(encoding="utf-8")
        tags = TAG_RE.findall(content)
        if excluded_tags and any(tag in excluded_tags for tag in tags):
            summary.skipped += 1
            continue
        wikilinks = WIKILINK_RE.findall(content)
        payload = {
            "path": rel_path,
            "title": _extract_title(content, path),
            "content": content,
            "created_at": int(stat.st_ctime),
            "modified_at": int(stat.st_mtime),
            "tags": tags,
            "wikilinks": wikilinks,
        }
        timestamp = int(stat.st_mtime)
        latest_timestamp = max(latest_timestamp, timestamp)
        new_mtimes[rel_path] = current_mtime
        summary.events.append(
            RawEvent(
                source="obsidian",
                external_id=rel_path,
                timestamp=timestamp,
                raw_content=payload,
                content_hash=compute_content_hash(payload),
            )
        )

    if not dry_run:
        inserted, skipped = insert_events(conn, summary.events)
        summary.new += inserted
        summary.skipped += skipped
        upsert_collector_state(
            conn,
            "obsidian",
            last_run_at=now_ts(),
            last_event_timestamp=latest_timestamp,
            metadata={"mtimes": new_mtimes},
        )
    else:
        summary.new = len(summary.events)
    return summary
