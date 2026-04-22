"""Wiki page generation and maintenance."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path

from llm import LLMClient, complete_with_retry
from utils import unix_to_datestr, write_text


logger = logging.getLogger("cognitive_trails")


def _load_prompt(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _event_prompt_payload(event: sqlite3.Row, *, max_text_chars: int = 4000) -> dict:
    raw = json.loads(event["raw_content"])
    text = str(raw.get("text", "") or "")[:max_text_chars]
    return {
        "date": unix_to_datestr(event["timestamp"]),
        "title": raw.get("title") or "(untitled)",
        "source": raw.get("source") or "unknown",
        "message_count": raw.get("message_count"),
        "summary": event["summary"],
        "text_excerpt": text,
    }


def _topic_events(conn: sqlite3.Connection, topic_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT events.timestamp, events.raw_content, event_summaries.summary
        FROM events
        JOIN event_topics ON event_topics.event_id = events.id
        LEFT JOIN event_summaries ON event_summaries.event_id = events.id
        WHERE event_topics.topic_id = ?
        ORDER BY events.timestamp ASC
        """,
        (topic_id,),
    ).fetchall()


def _related_topics(conn: sqlite3.Connection, topic_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT t.name, t.slug, r.relationship_note, r.strength
        FROM topic_relationships r
        JOIN topics t
            ON t.id = CASE
                WHEN r.topic_a = ? THEN r.topic_b
                ELSE r.topic_a
            END
        WHERE r.topic_a = ? OR r.topic_b = ?
        ORDER BY r.strength DESC, t.name ASC
        """,
        (topic_id, topic_id, topic_id),
    ).fetchall()


def _fallback_page(topic_name: str, events: list[sqlite3.Row], related: list[sqlite3.Row]) -> str:
    last_updated = unix_to_datestr(events[-1]["timestamp"]) if events else "unknown"
    related_lines = "\n".join(
        f"- [[{row['slug']}]] - {row['relationship_note']}" for row in related[:10]
    ) or "- None yet"
    source_lines = "\n".join(
        f"- {unix_to_datestr(event['timestamp'])}: {event['raw_content'][:180]}"
        for event in events[-10:]
    ) or "- No source events"
    return (
        f"# {topic_name}\n\n"
        f"*Last updated: {last_updated} | Sources: {len(events)} events*\n\n"
        "## What I Know\n"
        "Evidence has been collected for this topic, but synthesis is not yet available.\n\n"
        "## Open Questions\n"
        "- What has meaningfully changed in the latest events?\n\n"
        "## Related Topics\n"
        f"{related_lines}\n\n"
        "## Source Trail\n"
        f"{source_lines}\n"
    )


def _related_topics_markdown(related: list[sqlite3.Row]) -> str:
    return (
        "\n".join(f"- [[{row['slug']}]] - {row['relationship_note']}" for row in related[:10])
        or "- None yet"
    )


def _enforce_related_topics(content: str, related: list[sqlite3.Row]) -> str:
    replacement = _related_topics_markdown(related)
    pattern = re.compile(r"(## Related Topics\n)(.*?)(\n## Source Trail)", re.DOTALL)
    match = pattern.search(content)
    if not match:
        return content
    return content[: match.start(2)] + replacement + content[match.end(2) :]


def _remove_stale_topic_pages(
    topics_dir: Path, *, expected_files: set[str], dry_run: bool
) -> int:
    removed = 0
    for page_path in sorted(topics_dir.glob("*.md")):
        if page_path.name in expected_files:
            continue
        if not dry_run:
            page_path.unlink(missing_ok=True)
        removed += 1
        logger.info("Removed stale wiki page: %s", page_path.name)
    return removed


def write_wiki(
    conn: sqlite3.Connection,
    *,
    prompt_path: Path,
    wiki_dir: Path,
    min_topic_recurrence: int,
    client: LLMClient | None,
    model: str | None,
    dry_run: bool = False,
) -> dict[str, int]:
    topics = conn.execute(
        """
        SELECT id, name, slug, event_count, wiki_path
        FROM topics
        WHERE event_count >= ?
        ORDER BY name ASC
        """,
        (min_topic_recurrence,),
    ).fetchall()
    topics_dir = wiki_dir / "topics"
    topics_dir.mkdir(parents=True, exist_ok=True)
    created = 0
    updated = 0
    expected_files = {f"{topic['slug']}.md" for topic in topics}
    prompt_template = _load_prompt(prompt_path)

    for topic in topics:
        events = _topic_events(conn, topic["id"])
        related = _related_topics(conn, topic["id"])
        page_path = topics_dir / f"{topic['slug']}.md"
        existing = page_path.read_text(encoding="utf-8") if page_path.exists() else None
        if client and model:
            event_payload = [_event_prompt_payload(event) for event in events]
            related_payload = [
                {
                    "name": row["name"],
                    "slug": row["slug"],
                    "note": row["relationship_note"],
                    "strength": row["strength"],
                }
                for row in related
            ]
            prompt = (
                f"{prompt_template}\n\n"
                f"Topic: {topic['name']}\n"
                f"Existing page:\n{existing or '(none)'}\n\n"
                f"Events:\n{json.dumps(event_payload, ensure_ascii=False)}\n\n"
                f"Related topics:\n{json.dumps(related_payload, ensure_ascii=False)}"
            )
            content = complete_with_retry(client, model=model, prompt=prompt, max_tokens=2200)
            content = _enforce_related_topics(content, related)
        else:
            content = _fallback_page(topic["name"], events, related)

        if not dry_run:
            write_text(page_path, content.rstrip() + "\n")
            conn.execute(
                "UPDATE topics SET wiki_path = ? WHERE id = ?",
                (str(page_path.relative_to(wiki_dir)), topic["id"]),
            )
        if existing is None:
            created += 1
        else:
            updated += 1

    removed = _remove_stale_topic_pages(
        topics_dir,
        expected_files=expected_files,
        dry_run=dry_run,
    )
    _write_index(conn, wiki_dir, dry_run=dry_run)
    _append_log(wiki_dir, created=created, updated=updated, removed=removed, dry_run=dry_run)
    return {"created": created, "updated": updated, "removed": removed}


def _write_index(conn: sqlite3.Connection, wiki_dir: Path, *, dry_run: bool) -> None:
    rows = conn.execute(
        """
        SELECT name, slug, last_seen, event_count
        FROM topics
        WHERE wiki_path IS NOT NULL
        ORDER BY name ASC
        """
    ).fetchall()
    lines = ["# Cognitive Trails Wiki", ""]
    for row in rows:
        summary = f"{row['event_count']} events"
        lines.append(
            f"- [[topics/{row['slug']}]] - {summary} | Last updated {unix_to_datestr(row['last_seen'])}"
        )
    content = "\n".join(lines).rstrip() + "\n"
    if not dry_run:
        write_text(wiki_dir / "index.md", content)


def _append_log(
    wiki_dir: Path, *, created: int, updated: int, removed: int, dry_run: bool
) -> None:
    from datetime import datetime

    entry = (
        f"- {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}: "
        f"pages created={created}, pages updated={updated}, pages removed={removed}\n"
    )
    log_path = wiki_dir / "log.md"
    if dry_run:
        return
    existing = log_path.read_text(encoding="utf-8") if log_path.exists() else "# Wiki Run Log\n\n"
    write_text(log_path, existing + entry)
