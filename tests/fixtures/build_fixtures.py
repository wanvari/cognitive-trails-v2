from __future__ import annotations

import json
import sqlite3
import sys
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from utils import CHROME_EPOCH_OFFSET_SECONDS


ROOT = Path(__file__).resolve().parent


def unix_to_chrome(unix_ts: int) -> int:
    return int((unix_ts + CHROME_EPOCH_OFFSET_SECONDS) * 1_000_000)


def build_chrome_history() -> None:
    db_path = ROOT / "chrome_history.db"
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE urls (
            id INTEGER PRIMARY KEY,
            url LONGVARCHAR,
            title LONGVARCHAR,
            visit_count INTEGER,
            last_visit_time INTEGER
        );
        CREATE TABLE visits (
            id INTEGER PRIMARY KEY,
            url INTEGER,
            visit_time INTEGER,
            from_visit INTEGER DEFAULT 0,
            transition INTEGER DEFAULT 0,
            segment_id INTEGER,
            visit_duration INTEGER DEFAULT 6000000
        );
        """
    )
    base = datetime(2026, 4, 10, 12, 0, tzinfo=timezone.utc)
    topics = {
        "mechanism_design": "https://en.wikipedia.org/wiki/Mechanism_design",
        "ai_alignment": "https://www.alignmentforum.org/posts/1",
        "founder_control": "https://www.stratechery.com/founder-mode",
        "religion": "https://plato.stanford.edu/entries/religion-science/",
        "markets": "https://www.investopedia.com/terms/p/prediction-market.asp",
    }
    rows = []
    visit_id = 1
    url_id = 1
    for topic, url in topics.items():
        for offset in range(10):
            visit_ts = int((base + timedelta(hours=offset + url_id)).timestamp())
            rows.append(
                (
                    url_id,
                    url if offset == 0 else f"{url}?ref={offset}",
                    topic.replace("_", " ").title(),
                    offset + 1,
                    unix_to_chrome(visit_ts),
                    visit_id,
                    unix_to_chrome(visit_ts),
                    6_000_000,
                )
            )
            visit_id += 1
            url_id += 1

    noise = [
        ("chrome://settings", "Settings", 1, 0),
        ("http://localhost:3000", "Local App", 1, 6_000_000),
        ("https://google.com/search?q=mechanism+design", "Search", 1, 6_000_000),
        ("https://news.ycombinator.com", "HN", 1, 4_000_000),
        ("https://127.0.0.1:8000", "Loopback", 1, 6_000_000),
    ]
    for url, title, visits, duration in noise:
        visit_ts = int((base + timedelta(days=2, hours=url_id)).timestamp())
        rows.append((url_id, url, title, visits, unix_to_chrome(visit_ts), visit_id, unix_to_chrome(visit_ts), duration))
        visit_id += 1
        url_id += 1

    for row in rows:
        conn.execute(
            "INSERT INTO urls(id, url, title, visit_count, last_visit_time) VALUES (?, ?, ?, ?, ?)",
            row[:5],
        )
        conn.execute(
            "INSERT INTO visits(id, url, visit_time, visit_duration) VALUES (?, ?, ?, ?)",
            (row[5], row[0], row[6], row[7]),
        )
    conn.commit()
    conn.close()


def build_claude_exports() -> None:
    def convo(index: int, title: str, topic: str) -> dict:
        ts = datetime(2026, 4, 1 + index, 10, 0, tzinfo=timezone.utc).isoformat()
        return {
            "uuid": f"claude-{index}",
            "name": title,
            "chat_messages": [
                {"created_at": ts, "sender": "human", "text": f"Help me think about {topic}"},
                {"created_at": ts, "sender": "assistant", "text": f"Here is a frame for {topic}"},
            ],
        }

    topics = [
        "mechanism design",
        "AI alignment",
        "prediction markets",
        "religion and science",
        "founder control",
        "constitutional design",
        "organizational trust",
        "market microstructure",
        "cognition and obsession",
        "moral uncertainty",
    ]
    first = [convo(i + 1, f"Conversation {i + 1}", topic) for i, topic in enumerate(topics)]
    overlap = first[:3] + [
        convo(11, "Conversation 11", "talent density"),
        convo(12, "Conversation 12", "civilizational collapse"),
        convo(13, "Conversation 13", "ritual and identity"),
        convo(14, "Conversation 14", "mechanism design in DAOs"),
        convo(15, "Conversation 15", "alignment and governance"),
    ]
    (ROOT / "claude_export.json").write_text(json.dumps(first, indent=2), encoding="utf-8")
    (ROOT / "claude_export_overlap.json").write_text(json.dumps(overlap, indent=2), encoding="utf-8")


def build_chatgpt_export() -> None:
    conversations = []
    for index, topic in enumerate(
        [
            "Mechanism design",
            "AI alignment",
            "Theology",
            "Markets",
            "Startups",
            "Psychology",
            "Institutions",
            "History",
        ],
        start=1,
    ):
        created = int(datetime(2026, 4, index, 9, 0, tzinfo=timezone.utc).timestamp())
        conversations.append(
            {
                "id": f"chatgpt-{index}",
                "title": f"{topic} Thread",
                "mapping": {
                    "root": {"id": "root", "message": None, "children": [f"user-{index}"]},
                    f"user-{index}": {
                        "id": f"user-{index}",
                        "message": {
                            "author": {"role": "user"},
                            "content": {"parts": [f"Help me research {topic.lower()}"]},
                            "create_time": created,
                        },
                        "children": [f"assistant-{index}"],
                    },
                    f"assistant-{index}": {
                        "id": f"assistant-{index}",
                        "message": {
                            "author": {"role": "assistant"},
                            "content": {"parts": [f"Here are key ideas about {topic.lower()}"]},
                            "create_time": created + 60,
                        },
                        "children": [],
                    },
                },
            }
        )
    (ROOT / "chatgpt_export.json").write_text(json.dumps(conversations, indent=2), encoding="utf-8")


def build_obsidian_vault() -> None:
    vault = ROOT / "obsidian_vault"
    if vault.exists():
        shutil.rmtree(vault)
    vault.mkdir()
    (vault / "Templates").mkdir()
    (vault / "Attachments").mkdir()
    topics = [
        "Mechanism Design",
        "AI Alignment",
        "Prediction Markets",
        "Founder Control",
        "Religion and Science",
        "Institutional Trust",
        "Moral Uncertainty",
        "Cognitive Patterns",
        "Ritual",
        "Governance",
        "Talent Density",
        "Constitutional Design",
        "DAOs",
        "History",
        "Identity",
    ]
    for index, title in enumerate(topics, start=1):
        note = (
            f"# {title}\n\n"
            f"Research notes about {title.lower()}.\n"
            f"Links to [[Mechanism Design]] and [[AI Alignment]].\n"
            f"#tag{index} #research\n"
        )
        (vault / f"{title.replace(' ', '_')}.md").write_text(note, encoding="utf-8")
    (vault / "Templates" / "template.md").write_text("# Template\n", encoding="utf-8")
    (vault / "Attachments" / "ignored.md").write_text("# Attachment\n", encoding="utf-8")


if __name__ == "__main__":
    build_chrome_history()
    build_claude_exports()
    build_chatgpt_export()
    build_obsidian_vault()
