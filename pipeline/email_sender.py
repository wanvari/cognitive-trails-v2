"""Weekly email composition and sending."""

from __future__ import annotations

import json
import smtplib
import sqlite3
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from llm import LLMClient, complete_with_retry
from pipeline.analyzer import should_run_mirror, week_start_ts
from utils import unix_to_datestr


def _load_prompt(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _research_this_week(conn: sqlite3.Connection, week_start: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT DISTINCT t.name, t.slug, t.last_seen
        FROM topics t
        JOIN event_topics et ON et.topic_id = t.id
        JOIN events e ON e.id = et.event_id
        WHERE e.timestamp >= ?
        ORDER BY t.last_seen DESC, t.name ASC
        """,
        (week_start,),
    ).fetchall()


def _recurring_threads(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT t.name, t.slug, COUNT(DISTINCT strftime('%Y-%W', e.timestamp, 'unixepoch')) AS active_weeks
        FROM topics t
        JOIN event_topics et ON et.topic_id = t.id
        JOIN events e ON e.id = et.event_id
        GROUP BY t.id
        HAVING active_weeks > 1
        ORDER BY active_weeks DESC, t.name ASC
        """
    ).fetchall()


def compose_weekly_email(
    conn: sqlite3.Connection,
    *,
    prompt_path: Path,
    wiki_dir: Path,
    client: LLMClient,
    model: str,
    week_start: int,
) -> str:
    snapshot = conn.execute(
        "SELECT id, content FROM mirror_snapshots WHERE week_start = ? ORDER BY id DESC LIMIT 1",
        (week_start,),
    ).fetchone()
    if not snapshot:
        raise ValueError("No mirror snapshot exists for the current week.")
    research = [
        {
            "topic": row["name"],
            "wiki_link": f"{wiki_dir / 'topics' / (row['slug'] + '.md')}",
            "last_seen": unix_to_datestr(row["last_seen"]),
        }
        for row in _research_this_week(conn, week_start)
    ]
    recurring = [
        {"topic": row["name"], "weeks": row["active_weeks"]} for row in _recurring_threads(conn)
    ]
    prompt = (
        f"{_load_prompt(prompt_path)}\n\n"
        f"Mirror analysis:\n{snapshot['content']}\n\n"
        f"Research this week:\n{json.dumps(research, ensure_ascii=False)}\n\n"
        f"Recurring threads:\n{json.dumps(recurring, ensure_ascii=False)}"
    )
    return complete_with_retry(client, model=model, prompt=prompt, max_tokens=1600)


def send_weekly_email(
    conn: sqlite3.Connection,
    *,
    prompt_path: Path,
    wiki_dir: Path,
    client: LLMClient,
    model: str,
    email_config,
    user_config,
    scheduled_day: str,
    smtp_password: str,
    force: bool = False,
    now: datetime | None = None,
    smtp_factory=smtplib.SMTP,
    dry_run: bool = False,
) -> bool:
    now = now or datetime.now().astimezone()
    if not should_run_mirror(
        now=now,
        scheduled_day=scheduled_day,
        force=force,
    ):
        return False

    week_start = week_start_ts(now)
    snapshot = conn.execute(
        "SELECT id, email_sent FROM mirror_snapshots WHERE week_start = ? ORDER BY id DESC LIMIT 1",
        (week_start,),
    ).fetchone()
    if not snapshot or snapshot["email_sent"]:
        return False

    body = compose_weekly_email(
        conn,
        prompt_path=prompt_path,
        wiki_dir=wiki_dir,
        client=client,
        model=model,
        week_start=week_start,
    )
    if dry_run:
        return True

    message = EmailMessage()
    message["Subject"] = f"Cognitive Trails Weekly Mirror - {unix_to_datestr(week_start)}"
    message["From"] = email_config.smtp_user
    message["To"] = user_config.email
    message.set_content(body)

    with smtp_factory(email_config.smtp_host, email_config.smtp_port) as smtp:
        smtp.starttls()
        smtp.login(email_config.smtp_user, smtp_password)
        smtp.send_message(message)

    conn.execute(
        "UPDATE mirror_snapshots SET email_sent = 1 WHERE id = ?",
        (snapshot["id"],),
    )
    return True
