"""Chrome history collector."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from db import fetch_collector_state, upsert_collector_state
from models import CollectionSummary, RawEvent
from pipeline.dedup import compute_content_hash
from pipeline.ingest import insert_events
from utils import chrome_time_to_unix, now_ts, unix_to_chrome_time


TMP_HISTORY_COPY = Path("/tmp/chrome_history_copy.db")
EXCLUDED_PREFIXES = ("chrome://", "chrome-extension://")
EXCLUDED_HOST_SNIPPETS = ("localhost", "127.0.0.1", "google.com/search")
MIN_VISIT_DURATION_MICROS = 5_000_000


def should_exclude_url(url: str) -> bool:
    lowered = url.lower()
    if lowered.startswith(EXCLUDED_PREFIXES):
        return True
    return any(snippet in lowered for snippet in EXCLUDED_HOST_SNIPPETS)


def collect(
    conn,
    chrome_profile: Path,
    *,
    dry_run: bool = False,
) -> CollectionSummary:
    summary = CollectionSummary(source="chrome")
    state = fetch_collector_state(conn, "chrome")
    history_path = chrome_profile / "History"
    if not history_path.exists():
        raise FileNotFoundError(f"Chrome history file not found: {history_path}")

    shutil.copy2(history_path, TMP_HISTORY_COPY)
    try:
        marker = unix_to_chrome_time(state["last_event_timestamp"])
        query = """
            SELECT urls.url, urls.title, visits.visit_time, urls.visit_count, visits.visit_duration
            FROM visits
            JOIN urls ON visits.url = urls.id
            WHERE visits.visit_time > ?
            ORDER BY visits.visit_time ASC
        """
        with sqlite3.connect(TMP_HISTORY_COPY) as chrome_conn:
            chrome_conn.row_factory = sqlite3.Row
            rows = chrome_conn.execute(query, (marker,)).fetchall()

        latest_timestamp = state["last_event_timestamp"] or 0
        for row in rows:
            summary.found += 1
            url = row["url"] or ""
            duration = row["visit_duration"] or 0
            if should_exclude_url(url) or (duration and duration < MIN_VISIT_DURATION_MICROS):
                summary.skipped += 1
                continue
            timestamp = chrome_time_to_unix(row["visit_time"])
            latest_timestamp = max(latest_timestamp, timestamp)
            payload = {
                "url": url,
                "title": row["title"] or "",
                "timestamp": timestamp,
                "visit_count": row["visit_count"] or 0,
                "visit_duration": duration,
            }
            summary.events.append(
                RawEvent(
                    source="chrome",
                    external_id=f"{url}:{timestamp}",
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
                "chrome",
                last_run_at=now_ts(),
                last_event_timestamp=latest_timestamp,
                metadata=state["metadata"],
            )
        else:
            summary.new = len(summary.events)
    finally:
        if TMP_HISTORY_COPY.exists():
            TMP_HISTORY_COPY.unlink()

    return summary
