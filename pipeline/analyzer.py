"""Topic extraction and weekly mirror analysis."""

from __future__ import annotations

from collections import Counter, defaultdict
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path

from llm import LLMClient, complete_with_retry, parse_json_response
from utils import now_ts, slugify


logger = logging.getLogger("cognitive_trails")


_CANONICAL_TOPIC_ALIASES: dict[str, tuple[str, str]] = {
    "activity-tracking": ("Personal Knowledge Management", "personal-knowledge-management"),
    "agent-based-systems": ("Agent Systems", "agent-systems"),
    "agent-design": ("Agent Systems", "agent-systems"),
    "ai-capabilities": ("Large Language Models", "large-language-models"),
    "ai-evaluation": ("Large Language Models", "large-language-models"),
    "ai-history": ("Artificial Intelligence", "artificial-intelligence"),
    "ai-in-finance": ("Artificial Intelligence", "artificial-intelligence"),
    "ai-infrastructure": ("Artificial Intelligence", "artificial-intelligence"),
    "ai-ownership-investment": ("Artificial Intelligence", "artificial-intelligence"),
    "ai-research": ("Artificial Intelligence", "artificial-intelligence"),
    "ai-safety": ("AI Safety and Alignment", "ai-safety-and-alignment"),
    "career-research": ("Career Development", "career-development"),
    "communication-strategies": ("Professional Communication", "professional-communication"),
    "compound-interest": ("Finance", "finance"),
    "email-communication": ("Professional Communication", "professional-communication"),
    "emotional-regulation": ("Personal Development", "personal-development"),
    "financial-analysis": ("Finance", "finance"),
    "financial-industry": ("Finance", "finance"),
    "financial-markets": ("Finance", "finance"),
    "financial-services": ("Finance", "finance"),
    "financial-technology": ("Finance", "finance"),
    "fundamental-physics": ("Physics", "physics"),
    "generative-ai": ("Large Language Models", "large-language-models"),
    "goal-setting": ("Personal Development", "personal-development"),
    "high-yield-savings-accounts": ("Finance", "finance"),
    "information-consumption": (
        "Personal Knowledge Management",
        "personal-knowledge-management",
    ),
    "interview-preparation": ("Career Development", "career-development"),
    "investment-management": ("Finance", "finance"),
    "job-application-strategies": ("Career Development", "career-development"),
    "job-search": ("Career Development", "career-development"),
    "job-search-strategies": ("Career Development", "career-development"),
    "journaling-self-reflection": (
        "Personal Knowledge Management",
        "personal-knowledge-management",
    ),
    "large-language-model-usage": ("Large Language Models", "large-language-models"),
    "linkedin-networking": ("Career Development", "career-development"),
    "memory-and-recall": ("Personal Knowledge Management", "personal-knowledge-management"),
    "memory-techniques": ("Personal Knowledge Management", "personal-knowledge-management"),
    "motivation": ("Personal Development", "personal-development"),
    "networking": ("Career Development", "career-development"),
    "personal-branding": ("Career Development", "career-development"),
    "personal-finance": ("Finance", "finance"),
    "private-equity": ("Finance", "finance"),
    "prompt-engineering": ("Large Language Models", "large-language-models"),
    "quantum-mechanics": ("Physics", "physics"),
    "recruiting": ("Career Development", "career-development"),
    "reinforcement-learning": ("Artificial Intelligence", "artificial-intelligence"),
    "research-amplification": (
        "Personal Knowledge Management",
        "personal-knowledge-management",
    ),
    "research-and-writing": (
        "Personal Knowledge Management",
        "personal-knowledge-management",
    ),
    "research-methods": ("Personal Knowledge Management", "personal-knowledge-management"),
    "resume-writing": ("Career Development", "career-development"),
    "self-improvement": ("Personal Development", "personal-development"),
    "tax-law": ("Finance", "finance"),
    "tax-residency": ("Finance", "finance"),
    "venture-capital": ("Finance", "finance"),
    "writing-communication": ("Professional Communication", "professional-communication"),
}


DEFAULT_EVENT_SUMMARY_PROMPT = """
You are summarizing passive research events so they can be used later for topic synthesis.

For each supplied event, write exactly one short dense paragraph of 2-4 sentences.
Each summary must stay under 80 words.
Do not use bullets or headings inside a summary.

Focus on:
- the concrete subject matter
- the main question or task
- signals about why the user was engaging with it
- notable adjacent topics if they are explicit in the event

Stay grounded in each supplied event only. Do not generalize beyond the evidence.

Return JSON only in this format:
[
  {
    "event_id": 123,
    "summary": "Short dense paragraph."
  }
]
""".strip()


DEFAULT_EVENT_TAGGING_PROMPT = """
You are assigning durable research topics to summarized passive research events.

For each event summary, assign 1 to 4 topic labels that could become useful wiki pages.
Prefer broad, reusable, canonical topic labels over one-off phrasing.
If several labels could apply, include the most meaningful ones rather than every possible angle.
Use the same label for similar work whenever possible, so recurrence is visible across events.
Ignore obvious logistics or empty conversational filler.
Prefer stable canonical families over narrow variants such as:
- `Large Language Models` instead of `LLM usage`
- `Agent Systems` instead of `agent design`
- `Career Development` instead of splitting `resume writing` and `job search`

Return JSON only in this format:
[
  {
    "event_id": 123,
    "topics": [
      {
        "topic": "LLM architecture",
        "slug": "llm-architecture",
        "evidence": "Short phrase grounded in the summary."
      }
    ]
  }
]
""".strip()


def _load_prompt(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _chunked(items: list[sqlite3.Row], size: int) -> list[list[sqlite3.Row]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _truncate_text_for_summary(text: str, *, max_text_chars: int) -> str:
    if len(text) <= max_text_chars:
        return text
    head_chars = int(max_text_chars * 0.7)
    tail_chars = max_text_chars - head_chars
    return (
        text[:head_chars].rstrip()
        + "\n\n[... truncated for summary ...]\n\n"
        + text[-tail_chars:].lstrip()
    )


def _event_payload(raw_content: str) -> dict:
    try:
        payload = json.loads(raw_content)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _event_summary_payload(
    source: str,
    raw_content: str,
    *,
    max_text_chars: int = 1000,
) -> dict:
    payload = _event_payload(raw_content)
    if not payload:
        return {
            "source": source,
            "text": _truncate_text_for_summary(raw_content, max_text_chars=max_text_chars),
        }

    full_text = str(payload.get("text") or payload.get("content") or "")
    text = _truncate_text_for_summary(full_text, max_text_chars=max_text_chars)
    summary_input = {
        "source": source,
        "title": payload.get("title"),
        "url": payload.get("url"),
        "path": payload.get("path"),
        "message_count": payload.get("message_count"),
        "started_at": payload.get("started_at"),
        "created_at": payload.get("created_at"),
        "modified_at": payload.get("modified_at"),
        "visit_count": payload.get("visit_count"),
        "visit_duration": payload.get("visit_duration"),
        "tags": payload.get("tags"),
        "wikilinks": payload.get("wikilinks"),
        "text": text,
    }
    return {key: value for key, value in summary_input.items() if value not in (None, "", [], 0)}


def _preferred_event_title(event: sqlite3.Row) -> str:
    payload = _event_payload(event["raw_content"])
    for key in ("title", "path", "url"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return f"Event {event['id']}"


def _normalized_topic_text(*values: str) -> str:
    combined = " ".join(value for value in values if value)
    normalized = re.sub(r"[^a-z0-9]+", " ", combined.lower())
    return " ".join(normalized.split())


def _contains_any_phrase(text: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase in text for phrase in phrases)


def _canonicalize_topic(name: str, slug: str) -> tuple[str, str]:
    cleaned_name = " ".join(str(name or "").split()).strip()
    cleaned_slug = str(slug or slugify(cleaned_name)).strip()
    if not cleaned_name:
        return "", cleaned_slug
    if not cleaned_slug:
        cleaned_slug = slugify(cleaned_name)

    alias = _CANONICAL_TOPIC_ALIASES.get(cleaned_slug)
    if alias:
        return alias

    normalized = _normalized_topic_text(cleaned_name, cleaned_slug.replace("-", " "))
    tokens = set(normalized.split())

    if (
        "alignment" in tokens
        or _contains_any_phrase(normalized, ("ai safety", "ai alignment", "model safety"))
    ):
        return ("AI Safety and Alignment", "ai-safety-and-alignment")
    if "agent" in tokens or "agents" in tokens or "agent based" in normalized:
        return ("Agent Systems", "agent-systems")
    if _contains_any_phrase(
        normalized,
        (
            "large language model",
            "llm",
            "generative ai",
            "prompt engineering",
            "model usage",
        ),
    ):
        return ("Large Language Models", "large-language-models")
    if (
        _contains_any_phrase(
            normalized,
            (
                "artificial intelligence",
                "artificial general intelligence",
                "ai research",
                "ai strategy",
                "ai history",
                "ai infrastructure",
                "ai in finance",
                "ai ownership",
                "reinforcement learning",
            ),
        )
        or cleaned_slug.startswith("ai-")
        or cleaned_slug.startswith("artificial-intelligence")
    ):
        return ("Artificial Intelligence", "artificial-intelligence")
    if _contains_any_phrase(
        normalized,
        (
            "career",
            "job search",
            "job application",
            "resume",
            "recruit",
            "interview",
            "linkedin",
            "networking",
            "personal branding",
        ),
    ):
        return ("Career Development", "career-development")
    if _contains_any_phrase(
        normalized,
        (
            "communication",
            "email",
            "writing and communication",
            "thought leadership",
        ),
    ):
        return ("Professional Communication", "professional-communication")
    if _contains_any_phrase(
        normalized,
        (
            "personal knowledge management",
            "activity tracking",
            "journaling",
            "self reflection",
            "memory",
            "research methods",
            "research amplification",
            "research and writing",
            "information consumption",
        ),
    ):
        return ("Personal Knowledge Management", "personal-knowledge-management")
    if _contains_any_phrase(
        normalized,
        (
            "personal development",
            "self improvement",
            "goal setting",
            "motivation",
            "emotional regulation",
            "cognitive patterns",
            "cognitive skills",
        ),
    ):
        return ("Personal Development", "personal-development")
    if _contains_any_phrase(
        normalized,
        (
            "finance",
            "financial",
            "investment",
            "private equity",
            "venture capital",
            "budgeting",
            "compound interest",
            "high yield savings",
            "tax law",
            "tax residency",
        ),
    ):
        return ("Finance", "finance")
    if _contains_any_phrase(
        normalized,
        (
            "physics",
            "quantum mechanics",
            "fundamental physics",
            "nuclear physics",
            "electromagnetism",
        ),
    ):
        return ("Physics", "physics")
    return cleaned_name, cleaned_slug


def _summary_fallback(event: sqlite3.Row) -> str:
    payload = _event_summary_payload(event["source"], event["raw_content"], max_text_chars=400)
    title = str(payload.get("title") or payload.get("path") or payload.get("url") or "Untitled event")
    text = str(payload.get("text") or "").replace("\n", " ").strip()
    text = " ".join(text.split())
    if text:
        return f"{title}: {text[:220]}".strip()
    return title


def _low_signal_reason(event: sqlite3.Row) -> str | None:
    source = str(event["source"] or "")
    if not source.startswith("chat_"):
        return None
    payload = _event_payload(event["raw_content"])
    if not payload:
        return None

    title = str(payload.get("title") or "").strip()
    text = str(payload.get("text") or "").strip()
    message_count = int(payload.get("message_count") or 0)
    normalized_text = " ".join(text.split())
    lowered_text = normalized_text.lower()

    label_only = lowered_text.replace("human:", " ").replace("assistant:", " ").strip()
    if not label_only:
        return "empty_chat_scaffold"

    serialized_empty_markers = ("start_timestamp", "stop_timestamp", "citations", "flags")
    empty_text_markers = ("'text': ''", '"text": ""')
    if message_count <= 4 and (title.startswith("[{") or not title):
        if all(marker in lowered_text for marker in serialized_empty_markers) and any(
            marker in lowered_text for marker in empty_text_markers
        ):
            return "serialized_empty_chat_payload"
    return None


def _upsert_event_summary(
    conn: sqlite3.Connection,
    *,
    event_id: int,
    summary: str,
    model: str,
    skipped_reason: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO event_summaries(event_id, summary, generated_at, model, skipped_reason)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(event_id) DO UPDATE SET
            summary = excluded.summary,
            generated_at = excluded.generated_at,
            model = excluded.model,
            skipped_reason = excluded.skipped_reason
        """,
        (event_id, summary, now_ts(), model, skipped_reason),
    )


def _replace_event_tags(conn: sqlite3.Connection, *, event_id: int, topics: list[dict]) -> None:
    conn.execute("DELETE FROM event_topic_tags WHERE event_id = ?", (event_id,))
    for topic in _dedupe_topics(topics):
        conn.execute(
            """
            INSERT INTO event_topic_tags(event_id, topic_name, topic_slug, evidence, rank)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                event_id,
                topic["topic"],
                topic["slug"],
                topic.get("evidence"),
                int(topic.get("rank") or 0),
            ),
        )


def _dedupe_topics(topics: list[dict]) -> list[dict]:
    deduped: list[dict] = []
    seen: set[str] = set()
    for topic in topics:
        name = str(topic.get("topic") or "").strip()
        slug = str(topic.get("slug") or slugify(name)).strip()
        evidence = str(topic.get("evidence") or "").strip()
        name, slug = _canonicalize_topic(name, slug)
        if not name or not slug or slug in seen:
            continue
        deduped.append({"topic": name, "slug": slug, "evidence": evidence})
        seen.add(slug)
    for rank, topic in enumerate(deduped, start=1):
        topic["rank"] = rank
    return deduped


def _fallback_topics_for_event(event: sqlite3.Row, summary: str) -> list[dict]:
    title = _preferred_event_title(event).strip()
    if not title or title.startswith("[{") or len(title) > 140:
        return []
    return [
        {
            "topic": title,
            "slug": slugify(title),
            "evidence": (summary or title)[:180],
            "rank": 1,
        }
    ]


def _summarize_event_batch(
    events: list[sqlite3.Row],
    *,
    prompt_template: str,
    client: LLMClient,
    model: str,
    split_depth: int = 0,
) -> dict[int, str]:
    payload = [
        {
            "event_id": event["id"],
            "source": event["source"],
            "timestamp": event["timestamp"],
            "content": _event_summary_payload(event["source"], event["raw_content"]),
        }
        for event in events
    ]
    prompt = f"{prompt_template}\n\nEvents:\n{json.dumps(payload, ensure_ascii=False)}"
    response = complete_with_retry(client, model=model, prompt=prompt, max_tokens=1200).strip()
    try:
        parsed = parse_json_response(response) if response else []
    except json.JSONDecodeError as exc:
        logger.warning(
            "Batch summary JSON parse failed: events=%s split_depth=%s error=%s response_preview=%r",
            len(events),
            split_depth,
            exc,
            response[:500],
        )
        if len(events) == 1:
            event_id = int(events[0]["id"])
            logger.warning(
                "Single-event batch still produced invalid JSON; using fallback summary for event id=%s",
                event_id,
            )
            return {event_id: _summary_fallback(events[0])}
        midpoint = max(1, len(events) // 2)
        left = _summarize_event_batch(
            events[:midpoint],
            prompt_template=prompt_template,
            client=client,
            model=model,
            split_depth=split_depth + 1,
        )
        right = _summarize_event_batch(
            events[midpoint:],
            prompt_template=prompt_template,
            client=client,
            model=model,
            split_depth=split_depth + 1,
        )
        return left | right

    summaries_by_id: dict[int, str] = {}
    for item in parsed:
        event_id = item.get("event_id")
        summary = str(item.get("summary", "")).strip()
        if (isinstance(event_id, int) or str(event_id).isdigit()) and summary:
            summaries_by_id[int(event_id)] = summary
    for event in events:
        event_id = int(event["id"])
        if event_id not in summaries_by_id:
            summaries_by_id[event_id] = _summary_fallback(event)
            logger.warning("Batch summary missing event id=%s; used fallback summary", event_id)
    return summaries_by_id


def _tag_event_batch(
    events: list[sqlite3.Row],
    *,
    summaries_by_event_id: dict[int, str],
    prompt_template: str,
    client: LLMClient,
    model: str,
    split_depth: int = 0,
) -> dict[int, list[dict]]:
    payload = [
        {
            "event_id": event["id"],
            "source": event["source"],
            "timestamp": event["timestamp"],
            "summary": summaries_by_event_id[int(event["id"])],
        }
        for event in events
    ]
    prompt = f"{prompt_template}\n\nEvent summaries:\n{json.dumps(payload, ensure_ascii=False)}"
    response = complete_with_retry(client, model=model, prompt=prompt, max_tokens=1600).strip()
    try:
        parsed = parse_json_response(response) if response else []
    except json.JSONDecodeError as exc:
        logger.warning(
            "Batch tag JSON parse failed: events=%s split_depth=%s error=%s response_preview=%r",
            len(events),
            split_depth,
            exc,
            response[:500],
        )
        if len(events) == 1:
            event = events[0]
            event_id = int(event["id"])
            fallback_topics = _fallback_topics_for_event(event, summaries_by_event_id[event_id])
            if fallback_topics:
                logger.warning(
                    "Single-event tag batch still produced invalid JSON; using fallback topic for event id=%s",
                    event_id,
                )
            else:
                logger.warning(
                    "Single-event tag batch produced invalid JSON and no fallback topic for event id=%s",
                    event_id,
                )
            return {event_id: fallback_topics}
        midpoint = max(1, len(events) // 2)
        left = _tag_event_batch(
            events[:midpoint],
            summaries_by_event_id=summaries_by_event_id,
            prompt_template=prompt_template,
            client=client,
            model=model,
            split_depth=split_depth + 1,
        )
        right = _tag_event_batch(
            events[midpoint:],
            summaries_by_event_id=summaries_by_event_id,
            prompt_template=prompt_template,
            client=client,
            model=model,
            split_depth=split_depth + 1,
        )
        return left | right

    topics_by_event: dict[int, list[dict]] = {}
    for item in parsed:
        event_id = item.get("event_id")
        if not (isinstance(event_id, int) or str(event_id).isdigit()):
            continue
        topics_by_event[int(event_id)] = _dedupe_topics(list(item.get("topics") or []))

    for event in events:
        event_id = int(event["id"])
        if event_id in topics_by_event and topics_by_event[event_id]:
            continue
        fallback_topics = _fallback_topics_for_event(event, summaries_by_event_id[event_id])
        topics_by_event[event_id] = fallback_topics
        if fallback_topics:
            logger.warning("Batch tags missing event id=%s; used fallback topic", event_id)
        else:
            logger.warning("Batch tags missing event id=%s; no topics assigned", event_id)
    return topics_by_event


def _refresh_topic_event_counts(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE topics
        SET event_count = (
            SELECT COUNT(*) FROM event_topics WHERE event_topics.topic_id = topics.id
        )
        """
    )


def _canonical_topic_name(names: list[str]) -> str:
    counts = Counter(name for name in names if name)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], -len(item[0]), item[0].lower()))
    return ranked[0][0] if ranked else "Untitled Topic"


def _rebuild_topic_graph(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM topic_relationships")
    conn.execute("DELETE FROM event_topics")
    conn.execute("DELETE FROM topics")

    tag_rows = conn.execute(
        """
        SELECT ett.event_id, ett.topic_name, ett.topic_slug, e.timestamp
        FROM event_topic_tags ett
        JOIN events e ON e.id = ett.event_id
        ORDER BY e.timestamp ASC, ett.rank ASC
        """
    ).fetchall()
    if not tag_rows:
        return

    names_by_slug: dict[str, list[str]] = defaultdict(list)
    event_ids_by_slug: dict[str, set[int]] = defaultdict(set)
    timestamps_by_slug: dict[str, list[int]] = defaultdict(list)
    for row in tag_rows:
        slug = str(row["topic_slug"])
        names_by_slug[slug].append(str(row["topic_name"]))
        event_ids_by_slug[slug].add(int(row["event_id"]))
        timestamps_by_slug[slug].append(int(row["timestamp"]))

    topic_id_by_slug: dict[str, int] = {}
    for slug in sorted(names_by_slug):
        name = _canonical_topic_name(names_by_slug[slug])
        timestamps = timestamps_by_slug[slug]
        conn.execute(
            """
            INSERT INTO topics(name, slug, first_seen, last_seen, event_count)
            VALUES (?, ?, ?, ?, 0)
            """,
            (name, slug, min(timestamps), max(timestamps)),
        )
        topic_id_by_slug[slug] = int(
            conn.execute("SELECT id FROM topics WHERE slug = ?", (slug,)).fetchone()["id"]
        )
        for event_id in sorted(event_ids_by_slug[slug]):
            conn.execute(
                "INSERT OR IGNORE INTO event_topics(event_id, topic_id) VALUES (?, ?)",
                (event_id, topic_id_by_slug[slug]),
            )

    pair_counts: Counter = Counter()
    rows_by_event = conn.execute(
        "SELECT event_id, topic_slug FROM event_topic_tags ORDER BY event_id ASC, rank ASC"
    ).fetchall()
    grouped: dict[int, list[str]] = defaultdict(list)
    for row in rows_by_event:
        grouped[int(row["event_id"])].append(str(row["topic_slug"]))
    for slugs in grouped.values():
        unique_slugs = sorted(set(slugs))
        for pair in combinations(unique_slugs, 2):
            pair_counts[pair] += 1

    for (slug_a, slug_b), strength in pair_counts.items():
        topic_a = topic_id_by_slug.get(slug_a)
        topic_b = topic_id_by_slug.get(slug_b)
        if not topic_a or not topic_b:
            continue
        conn.execute(
            """
            INSERT INTO topic_relationships(topic_a, topic_b, relationship_note, strength)
            VALUES (?, ?, ?, ?)
            """,
            (
                topic_a,
                topic_b,
                "Co-occurs across tagged research events.",
                strength,
            ),
        )

    _refresh_topic_event_counts(conn)


def rebuild_topics_from_existing_tags(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        """
        SELECT event_id, topic_name, topic_slug, evidence, rank
        FROM event_topic_tags
        ORDER BY event_id ASC, rank ASC
        """
    ).fetchall()
    if not rows:
        conn.execute("DELETE FROM topic_relationships")
        conn.execute("DELETE FROM event_topics")
        conn.execute("DELETE FROM topics")
        return {"events": 0, "topics": 0}

    grouped: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[int(row["event_id"])].append(
            {
                "topic": row["topic_name"],
                "slug": row["topic_slug"],
                "evidence": row["evidence"],
                "rank": row["rank"],
            }
        )

    for event_id, topics in grouped.items():
        _replace_event_tags(conn, event_id=event_id, topics=topics)

    _rebuild_topic_graph(conn)
    topic_count = int(conn.execute("SELECT COUNT(*) AS count FROM topics").fetchone()["count"])
    return {"events": len(grouped), "topics": topic_count}


def _reset_analysis_artifacts(conn: sqlite3.Connection, *, event_ids: list[int]) -> None:
    if not event_ids:
        return
    placeholders = ",".join("?" for _ in event_ids)
    conn.execute(f"DELETE FROM event_summaries WHERE event_id IN ({placeholders})", event_ids)
    conn.execute(f"DELETE FROM event_topic_tags WHERE event_id IN ({placeholders})", event_ids)


def analyze_topics(
    conn: sqlite3.Connection,
    *,
    prompt_path: Path,
    summary_prompt_path: Path | None = None,
    client: LLMClient,
    model: str,
    reprocess_from: int | None = None,
    summary_batch_size: int = 12,
    tagging_batch_size: int = 18,
    dry_run: bool = False,
) -> int:
    del dry_run

    if reprocess_from is not None:
        conn.execute(
            "UPDATE events SET processed = 0 WHERE timestamp >= ?",
            (reprocess_from,),
        )

    all_rows = conn.execute(
        "SELECT id, source, timestamp, raw_content FROM events WHERE processed = 0 ORDER BY timestamp ASC"
    ).fetchall()
    if not all_rows:
        return 0

    _reset_analysis_artifacts(conn, event_ids=[int(row["id"]) for row in all_rows])
    logger.info("Analyze stage: found %s unprocessed events", len(all_rows))

    skipped_rows: list[sqlite3.Row] = []
    rows: list[sqlite3.Row] = []
    for row in all_rows:
        reason = _low_signal_reason(row)
        if reason is None:
            rows.append(row)
            continue
        skipped_rows.append(row)
        logger.info(
            "Skipping low-signal event before summary generation: id=%s source=%s reason=%s",
            row["id"],
            row["source"],
            reason,
        )
        _upsert_event_summary(
            conn,
            event_id=int(row["id"]),
            summary="",
            model=model,
            skipped_reason=reason,
        )
        _replace_event_tags(conn, event_id=int(row["id"]), topics=[])

    if skipped_rows:
        conn.executemany(
            "UPDATE events SET processed = 1 WHERE id = ?",
            [(row["id"],) for row in skipped_rows],
        )
        logger.info(
            "Skipped %s low-signal events; %s events remain for summary generation",
            len(skipped_rows),
            len(rows),
        )
    if not rows:
        _rebuild_topic_graph(conn)
        return len(all_rows)

    tagging_prompt = _load_prompt(prompt_path) if prompt_path.exists() else DEFAULT_EVENT_TAGGING_PROMPT
    summary_prompt = (
        _load_prompt(summary_prompt_path)
        if summary_prompt_path is not None and summary_prompt_path.exists()
        else DEFAULT_EVENT_SUMMARY_PROMPT
    )

    summary_by_event_id: dict[int, str] = {}
    batches = _chunked(rows, summary_batch_size)
    for batch_index, batch in enumerate(batches, start=1):
        batch_start = (batch_index - 1) * summary_batch_size + 1
        batch_end = batch_start + len(batch) - 1
        batch_chars = sum(
            len(json.dumps(_event_summary_payload(row["source"], row["raw_content"]), ensure_ascii=False))
            for row in batch
        )
        logger.info(
            "Summarizing batch %s/%s covering events %s-%s/%s batch_input_chars=%s",
            batch_index,
            len(batches),
            batch_start,
            batch_end,
            len(rows),
            batch_chars,
        )
        started = time.monotonic()
        batch_summaries = _summarize_event_batch(
            batch,
            prompt_template=summary_prompt,
            client=client,
            model=model,
        )
        logger.info(
            "Batch summary complete for events %s-%s in %.2fs",
            batch_start,
            batch_end,
            time.monotonic() - started,
        )
        for row in batch:
            event_id = int(row["id"])
            summary = batch_summaries[event_id]
            summary_by_event_id[event_id] = summary
            logger.info(
                "Summary recorded for event id=%s summary_chars=%s",
                event_id,
                len(summary),
            )
            _upsert_event_summary(
                conn,
                event_id=event_id,
                summary=summary,
                model=model,
            )

    tag_batches = _chunked(rows, tagging_batch_size)
    for batch_index, batch in enumerate(tag_batches, start=1):
        batch_start = (batch_index - 1) * tagging_batch_size + 1
        batch_end = batch_start + len(batch) - 1
        batch_chars = sum(len(summary_by_event_id[int(row["id"])]) for row in batch)
        logger.info(
            "Tagging batch %s/%s covering events %s-%s/%s summary_chars=%s",
            batch_index,
            len(tag_batches),
            batch_start,
            batch_end,
            len(rows),
            batch_chars,
        )
        started = time.monotonic()
        batch_topics = _tag_event_batch(
            batch,
            summaries_by_event_id=summary_by_event_id,
            prompt_template=tagging_prompt,
            client=client,
            model=model,
        )
        logger.info(
            "Batch tagging complete for events %s-%s in %.2fs",
            batch_start,
            batch_end,
            time.monotonic() - started,
        )
        for row in batch:
            event_id = int(row["id"])
            topics = batch_topics[event_id]
            _replace_event_tags(conn, event_id=event_id, topics=topics)
            logger.info("Tagged event id=%s with %s topics", event_id, len(topics))

    conn.executemany(
        "UPDATE events SET processed = 1 WHERE id = ?",
        [(row["id"],) for row in rows],
    )
    _rebuild_topic_graph(conn)
    return len(all_rows)


def should_run_mirror(*, now: datetime, scheduled_day: str, force: bool) -> bool:
    return force or now.strftime("%A").lower() == scheduled_day.lower()


def week_start_ts(now: datetime) -> int:
    local = now.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = local - timedelta(days=local.weekday())
    return int(monday.timestamp())


def analyze_mirror(
    conn: sqlite3.Connection,
    *,
    prompt_path: Path,
    client: LLMClient,
    model: str,
    lookback_days: int,
    scheduled_day: str,
    force: bool = False,
    now: datetime | None = None,
    dry_run: bool = False,
) -> int | None:
    now = now or datetime.now().astimezone()
    if not should_run_mirror(now=now, scheduled_day=scheduled_day, force=force):
        return None

    cutoff = int((now - timedelta(days=lookback_days)).timestamp())
    events = conn.execute(
        "SELECT source, timestamp, raw_content FROM events WHERE timestamp >= ? ORDER BY timestamp ASC",
        (cutoff,),
    ).fetchall()
    prompt = (
        f"{_load_prompt(prompt_path)}\n\n"
        f"Events from the last {lookback_days} days:\n"
        f"{json.dumps([dict(event) for event in events], ensure_ascii=False)}"
    )
    content = complete_with_retry(client, model=model, prompt=prompt, max_tokens=1600)
    week_start = week_start_ts(now)
    if dry_run:
        return -1
    existing = conn.execute(
        "SELECT id FROM mirror_snapshots WHERE week_start = ? ORDER BY id DESC LIMIT 1",
        (week_start,),
    ).fetchone()
    if existing:
        return int(existing["id"])
    conn.execute(
        "INSERT INTO mirror_snapshots(week_start, generated_at, email_sent, content) VALUES (?, ?, 0, ?)",
        (week_start, now_ts(), content),
    )
    row = conn.execute(
        "SELECT id FROM mirror_snapshots WHERE week_start = ? ORDER BY id DESC LIMIT 1",
        (week_start,),
    ).fetchone()
    return int(row["id"]) if row else None
