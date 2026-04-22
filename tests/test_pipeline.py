from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

import main as app_main
from collectors import chat_history, chrome, obsidian
from pipeline import analyzer, email_sender, wiki_writer
from pipeline.ingest import insert_events
from conftest import FIXTURES
from utils import now_ts


class FakeLLM:
    def __init__(self, response_map: dict[str, str]) -> None:
        self.response_map = response_map
        self.summary_prompts = 0
        self.topic_prompts = 0

    def complete(self, *, model: str, prompt: str, max_tokens: int | None = None) -> str:
        if "summarizing passive research events" in prompt:
            self.summary_prompts += 1
            events_json = prompt.split("Events:\n", 1)[1]
            events = json.loads(events_json)
            return json.dumps(
                [
                    {"event_id": event["event_id"], "summary": self.response_map["summary"]}
                    for event in events
                ]
            )
        if "identify only genuine research topics" in prompt or "assign 1 to 4 durable research topics" in prompt:
            self.topic_prompts += 1
            events_json = prompt.split("Event summaries:\n", 1)[1]
            events = json.loads(events_json)
            return json.dumps(
                [
                    {
                        "event_id": event["event_id"],
                        "topics": [
                            {
                                "topic": self.response_map["topic_name"],
                                "slug": self.response_map["topic_slug"],
                                "evidence": self.response_map["topic_evidence"],
                            }
                        ],
                    }
                    for event in events
                ]
            )
        if "psychological mirror" in prompt:
            return self.response_map["mirror"]
        if "maintaining a personal research wiki" in prompt:
            existing = "Existing page:\n" in prompt and "(none)" not in prompt
            if existing:
                return self.response_map["wiki_update"]
            return self.response_map["wiki_create"]
        if "Compose a weekly email" in prompt:
            return self.response_map["email"]
        raise AssertionError("Unexpected prompt")


class FakeSMTP:
    sent_messages = []

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def starttls(self) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        self.user = user
        self.password = password

    def send_message(self, message) -> None:
        self.__class__.sent_messages.append(message)


def _fake_llm() -> FakeLLM:
    return FakeLLM(
        {
            "summary": "This event centers on mechanism design, incentive alignment, and adjacent alignment questions.",
            "topic_name": "mechanism design",
            "topic_slug": "mechanism-design",
            "topic_evidence": "Mechanism design",
            "mirror": "You kept circling mechanism design and coordination failures.",
            "wiki_create": "# Mechanism Design\n\n*Last updated: 2026-04-18 | Sources: 2 events*\n\n## What I Know\nMechanism design is recurring.\n\n## Open Questions\n- How does it connect to alignment?\n\n## Related Topics\n- [[ai-alignment]] - Coordination overlap\n\n## Source Trail\n- 2026-04-18: Research resumed.\n",
            "wiki_update": "# Mechanism Design\n\n*Last updated: 2026-04-18 | Sources: 3 events*\n\n## What I Know\nMechanism design is recurring.\nExisting insight preserved.\n\n## Open Questions\n- How does it connect to alignment?\n\n## Related Topics\n- [[ai-alignment]] - Coordination overlap\n\n## Source Trail\n- 2026-04-18: Research resumed.\n",
            "email": "Weekly Mirror\n\nResearch This Week\n- mechanism design\n\nQuestions for the Week\n- What are you avoiding?\n",
        }
    )


def _insert_sample_events(conn) -> None:
    from models import RawEvent
    from pipeline.dedup import compute_content_hash

    payloads = [
        {
            "url": "https://en.wikipedia.org/wiki/Mechanism_design",
            "title": "Mechanism design",
            "text": "Mechanism design research and incentive alignment",
        },
        {
            "url": "https://alignmentforum.org/posts/abc",
            "title": "AI alignment",
            "text": "Mechanism design appears in alignment thinking",
        },
    ]
    events = [
        RawEvent(
            source="chrome",
            external_id=str(index),
            timestamp=now_ts(),
            raw_content=payload,
            content_hash=compute_content_hash(payload),
        )
        for index, payload in enumerate(payloads, start=1)
    ]
    insert_events(conn, events)


def test_dry_run_produces_no_db_or_file_mutations(
    monkeypatch, temp_workspace: Path, copied_chrome_profile: Path, copied_obsidian_vault: Path
) -> None:
    inbox = temp_workspace / "inbox"
    inbox.mkdir()
    (inbox / "processed").mkdir()
    shutil.copy2(FIXTURES / "claude_export.json", inbox / "claude_export.json")
    wiki = temp_workspace / "wiki"
    wiki.mkdir()
    (wiki / "topics").mkdir()
    prompts = temp_workspace / "prompts"
    prompts.mkdir()
    (prompts / "conversation_summary.txt").write_text(
        "summarizing passive research events",
        encoding="utf-8",
    )
    (prompts / "topic_extraction.txt").write_text(
        "identify only genuine research topics",
        encoding="utf-8",
    )
    (prompts / "mirror_analysis.txt").write_text("psychological mirror", encoding="utf-8")
    (prompts / "wiki_synthesis.txt").write_text(
        "maintaining a personal research wiki",
        encoding="utf-8",
    )
    (prompts / "weekly_email.txt").write_text("Compose a weekly email", encoding="utf-8")
    db_path = temp_workspace / "state" / "cognitive_trails.db"

    config_path = temp_workspace / "config.yaml"
    config_path.write_text(
        f"""
user:
  name: "Arnav"
  email: "user@example.com"
paths:
  obsidian_vault: "{copied_obsidian_vault}"
  chrome_profile: "{copied_chrome_profile}"
  inbox: "{inbox}"
  wiki: "{wiki}"
  state_db: "{db_path}"
obsidian:
  excluded_folders: ["Templates", "Attachments"]
  excluded_tags: []
email:
  smtp_host: "smtp.gmail.com"
  smtp_port: 587
  smtp_user: "user@example.com"
  smtp_password_env: "MIND_MIRROR_SMTP_PASSWORD"
llm:
  local:
    provider: "openai_compatible"
    model: "gemma3:12b"
    base_url: "http://localhost:11434/v1"
    api_key_env: ""
  mirror:
    provider: "openai"
    model: "gpt-5.4"
    api_key_env: "OPENAI_API_KEY"
    base_url: ""
schedule:
  mirror_email_day: "sunday"
  mirror_email_hour: 9
analysis:
  min_topic_recurrence: 2
  lookback_days_for_mirror: 7
""".strip(),
        encoding="utf-8",
    )
    before_files = sorted(str(path.relative_to(temp_workspace)) for path in temp_workspace.rglob("*") if path.is_file())
    monkeypatch.setattr(app_main, "load_llm_client", lambda **kwargs: _fake_llm())
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("MIND_MIRROR_SMTP_PASSWORD", "smtp-pass")
    monkeypatch.setattr(sys, "argv", ["main.py", "--config", str(config_path), "--dry-run"])

    assert app_main.main() == 0

    after_files = sorted(str(path.relative_to(temp_workspace)) for path in temp_workspace.rglob("*") if path.is_file())
    assert before_files == after_files
    assert not db_path.exists()


def test_stage_collect_leaves_processed_flags_zero(
    db_conn, copied_chrome_profile: Path, copied_inbox: Path, copied_obsidian_vault: Path
) -> None:
    shutil.copy2(FIXTURES / "claude_export.json", copied_inbox / "claude_export.json")
    chrome.collect(db_conn, copied_chrome_profile)
    chat_history.collect(db_conn, copied_inbox)
    obsidian.collect(
        db_conn,
        copied_obsidian_vault,
        excluded_folders=["Templates", "Attachments"],
        excluded_tags=[],
    )
    processed_flags = db_conn.execute(
        "SELECT COUNT(*) AS count FROM events WHERE processed != 0"
    ).fetchone()["count"]
    assert processed_flags == 0


def test_analyze_stage_with_no_unprocessed_events_is_safe(db_conn: object, temp_workspace: Path) -> None:
    analyzed = analyzer.analyze_topics(
        db_conn,
        prompt_path=temp_workspace / "prompt.txt",
        client=_fake_llm(),
        model="fast",
    )
    assert analyzed == 0


def test_topic_extraction_handles_empty_batch(db_conn: object, temp_workspace: Path) -> None:
    prompt = temp_workspace / "topic_prompt.txt"
    prompt.write_text("identify only genuine research topics", encoding="utf-8")
    analyzed = analyzer.analyze_topics(
        db_conn,
        prompt_path=prompt,
        client=_fake_llm(),
        model="fast",
    )
    assert analyzed == 0


def test_analyze_stage_summarizes_each_event_then_runs_one_topic_pass(
    db_conn, temp_workspace: Path
) -> None:
    _insert_sample_events(db_conn)
    prompt = temp_workspace / "topic_prompt.txt"
    prompt.write_text("identify only genuine research topics", encoding="utf-8")
    llm = _fake_llm()
    analyzed = analyzer.analyze_topics(
        db_conn,
        prompt_path=prompt,
        client=llm,
        model="fast",
    )
    assert analyzed == 2
    assert llm.summary_prompts == 1
    assert llm.topic_prompts == 1


def test_analyze_stage_recovers_from_malformed_batch_summary_json(
    db_conn, temp_workspace: Path
) -> None:
    _insert_sample_events(db_conn)
    prompt = temp_workspace / "topic_prompt.txt"
    prompt.write_text("identify only genuine research topics", encoding="utf-8")

    class MalformedBatchLLM(FakeLLM):
        def complete(self, *, model: str, prompt: str, max_tokens: int | None = None) -> str:
            if "summarizing passive research events" in prompt:
                self.summary_prompts += 1
                events_json = prompt.split("Events:\n", 1)[1]
                events = json.loads(events_json)
                if len(events) > 1:
                    return "not valid json"
                return json.dumps(
                    [
                        {"event_id": event["event_id"], "summary": self.response_map["summary"]}
                        for event in events
                    ]
                )
            return super().complete(model=model, prompt=prompt, max_tokens=max_tokens)

    llm = MalformedBatchLLM(_fake_llm().response_map)
    analyzed = analyzer.analyze_topics(
        db_conn,
        prompt_path=prompt,
        client=llm,
        model="fast",
        summary_batch_size=2,
    )
    assert analyzed == 2
    assert llm.summary_prompts == 3
    assert llm.topic_prompts == 1


def test_analyze_stage_skips_low_signal_chat_scaffolds(
    db_conn, temp_workspace: Path
) -> None:
    from models import RawEvent
    from pipeline.dedup import compute_content_hash

    low_signal_payload = {
        "conversation_id": "empty-chat",
        "source": "claude",
        "title": "[{'start_timestamp': '2025-08-24T03:12:23Z'}]",
        "started_at": 0,
        "message_count": 2,
        "text": (
            "human: [{'start_timestamp': '2025-08-24T03:12:23Z', 'stop_timestamp': "
            "'2025-08-24T03:12:23Z', 'flags': None, 'type': 'text', 'text': '', "
            "'citations': []}]\nassistant: [{'start_timestamp': '2025-08-24T03:12:24Z', "
            "'stop_timestamp': '2025-08-24T03:12:24Z', 'flags': None, 'type': 'text', "
            "'text': '', 'citations': []}]"
        ),
    }
    valid_payload = {
        "url": "https://en.wikipedia.org/wiki/Mechanism_design",
        "title": "Mechanism design",
        "text": "Mechanism design research and incentive alignment",
    }
    for index, payload in enumerate((low_signal_payload, valid_payload), start=1):
        insert_events(
            db_conn,
            [
                RawEvent(
                    source="chat_claude" if index == 1 else "chrome",
                    external_id=str(index),
                    timestamp=now_ts(),
                    raw_content=payload,
                    content_hash=compute_content_hash(payload),
                )
            ],
        )

    prompt = temp_workspace / "topic_prompt.txt"
    prompt.write_text("identify only genuine research topics", encoding="utf-8")
    llm = _fake_llm()
    analyzed = analyzer.analyze_topics(
        db_conn,
        prompt_path=prompt,
        client=llm,
        model="fast",
        summary_batch_size=12,
    )

    processed = db_conn.execute(
        "SELECT COUNT(*) AS count FROM events WHERE processed = 1"
    ).fetchone()["count"]
    assert analyzed == 2
    assert processed == 2
    assert llm.summary_prompts == 1
    assert llm.topic_prompts == 1


def test_wiki_page_is_created_with_required_structure(db_conn, temp_workspace: Path) -> None:
    _insert_sample_events(db_conn)
    topic_prompt = temp_workspace / "topic_prompt.txt"
    prompt = temp_workspace / "wiki_prompt.txt"
    topic_prompt.write_text("identify only genuine research topics", encoding="utf-8")
    prompt.write_text("maintaining a personal research wiki", encoding="utf-8")
    analyzer.analyze_topics(
        db_conn,
        prompt_path=topic_prompt,
        client=_fake_llm(),
        model="fast",
        dry_run=False,
    )
    wiki_dir = temp_workspace / "wiki"
    result = wiki_writer.write_wiki(
        db_conn,
        prompt_path=prompt,
        wiki_dir=wiki_dir,
        min_topic_recurrence=1,
        client=_fake_llm(),
        model="heavy",
    )
    page = wiki_dir / "topics" / "mechanism-design.md"
    assert result["created"] == 1
    content = page.read_text(encoding="utf-8")
    assert "## What I Know" in content
    assert "## Open Questions" in content
    assert "## Related Topics" in content
    assert "## Source Trail" in content


def test_existing_wiki_page_is_updated_not_replaced(db_conn, temp_workspace: Path) -> None:
    _insert_sample_events(db_conn)
    topic_prompt = temp_workspace / "topic_prompt.txt"
    wiki_prompt = temp_workspace / "wiki_prompt.txt"
    topic_prompt.write_text("identify only genuine research topics", encoding="utf-8")
    wiki_prompt.write_text("maintaining a personal research wiki", encoding="utf-8")
    analyzer.analyze_topics(db_conn, prompt_path=topic_prompt, client=_fake_llm(), model="fast")
    wiki_dir = temp_workspace / "wiki"
    first = wiki_writer.write_wiki(
        db_conn,
        prompt_path=wiki_prompt,
        wiki_dir=wiki_dir,
        min_topic_recurrence=1,
        client=_fake_llm(),
        model="heavy",
    )
    assert first["created"] == 1
    page = wiki_dir / "topics" / "mechanism-design.md"
    page.write_text(page.read_text(encoding="utf-8") + "\nExisting insight preserved.\n", encoding="utf-8")
    second = wiki_writer.write_wiki(
        db_conn,
        prompt_path=wiki_prompt,
        wiki_dir=wiki_dir,
        min_topic_recurrence=1,
        client=_fake_llm(),
        model="heavy",
    )
    assert second["updated"] == 1
    assert "Existing insight preserved." in page.read_text(encoding="utf-8")


def test_index_and_log_are_updated(db_conn, temp_workspace: Path) -> None:
    _insert_sample_events(db_conn)
    topic_prompt = temp_workspace / "topic_prompt.txt"
    wiki_prompt = temp_workspace / "wiki_prompt.txt"
    topic_prompt.write_text("identify only genuine research topics", encoding="utf-8")
    wiki_prompt.write_text("maintaining a personal research wiki", encoding="utf-8")
    analyzer.analyze_topics(db_conn, prompt_path=topic_prompt, client=_fake_llm(), model="fast")
    wiki_dir = temp_workspace / "wiki"
    wiki_writer.write_wiki(
        db_conn,
        prompt_path=wiki_prompt,
        wiki_dir=wiki_dir,
        min_topic_recurrence=1,
        client=_fake_llm(),
        model="heavy",
    )
    assert "mechanism-design" in (wiki_dir / "index.md").read_text(encoding="utf-8")
    assert "pages created" in (wiki_dir / "log.md").read_text(encoding="utf-8")


def test_rebuild_from_stored_tags_merges_canonical_topic_families(
    db_conn, temp_workspace: Path
) -> None:
    from models import RawEvent
    from pipeline.dedup import compute_content_hash

    payloads = [
        {"title": "LLM usage", "text": "Comparing prompt structures for local models."},
        {"title": "Generative AI", "text": "Using generative AI for research support."},
        {"title": "Agent design", "text": "Designing an agentic workflow."},
        {"title": "Resume", "text": "Improving a resume for AI roles."},
    ]
    for index, payload in enumerate(payloads, start=1):
        insert_events(
            db_conn,
            [
                RawEvent(
                    source="chat_claude",
                    external_id=str(index),
                    timestamp=now_ts() + index,
                    raw_content=payload,
                    content_hash=compute_content_hash(payload),
                )
            ],
        )

    db_conn.executemany(
        """
        INSERT INTO event_topic_tags(event_id, topic_name, topic_slug, evidence, rank)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (1, "Large Language Model Usage", "large-language-model-usage", "LLM usage", 1),
            (2, "Generative AI", "generative-ai", "Generative AI", 1),
            (3, "Agent Design", "agent-design", "Agent design", 1),
            (4, "Resume Writing", "resume-writing", "Resume revision", 1),
        ],
    )

    result = analyzer.rebuild_topics_from_existing_tags(db_conn)

    counts = {
        row["slug"]: row["event_count"]
        for row in db_conn.execute("SELECT slug, event_count FROM topics").fetchall()
    }
    assert result["events"] == 4
    assert result["topics"] == 3
    assert counts["large-language-models"] == 2
    assert counts["agent-systems"] == 1
    assert counts["career-development"] == 1


def test_wiki_writer_removes_stale_topic_pages(db_conn, temp_workspace: Path) -> None:
    _insert_sample_events(db_conn)
    topic_prompt = temp_workspace / "topic_prompt.txt"
    wiki_prompt = temp_workspace / "wiki_prompt.txt"
    topic_prompt.write_text("identify only genuine research topics", encoding="utf-8")
    wiki_prompt.write_text("maintaining a personal research wiki", encoding="utf-8")
    analyzer.analyze_topics(db_conn, prompt_path=topic_prompt, client=_fake_llm(), model="fast")
    wiki_dir = temp_workspace / "wiki"
    stale_path = wiki_dir / "topics" / "stale-topic.md"
    stale_path.parent.mkdir(parents=True, exist_ok=True)
    stale_path.write_text("# stale\n", encoding="utf-8")

    result = wiki_writer.write_wiki(
        db_conn,
        prompt_path=wiki_prompt,
        wiki_dir=wiki_dir,
        min_topic_recurrence=1,
        client=_fake_llm(),
        model="heavy",
    )

    assert result["removed"] == 1
    assert not stale_path.exists()


def test_email_not_sent_when_day_does_not_match(db_conn, temp_workspace: Path) -> None:
    db_conn.execute(
        "INSERT INTO mirror_snapshots(week_start, generated_at, email_sent, content) VALUES (?, ?, 0, ?)",
        (analyzer.week_start_ts(datetime(2026, 4, 13, 9, 0).astimezone()), now_ts(), "mirror"),
    )
    sent = email_sender.send_weekly_email(
        db_conn,
        prompt_path=temp_workspace / "weekly_email.txt",
        wiki_dir=temp_workspace / "wiki",
        client=_fake_llm(),
        model="heavy",
        email_config=type("EmailConfig", (), {"smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_user": "user@example.com"})(),
        user_config=type("UserConfig", (), {"email": "user@example.com"})(),
        scheduled_day="sunday",
        smtp_password="pw",
        force=False,
        now=datetime(2026, 4, 14, 9, 0).astimezone(),
        smtp_factory=FakeSMTP,
    )
    assert sent is False


def test_force_mirror_sends_email_and_sets_flag(db_conn, temp_workspace: Path) -> None:
    week_start = analyzer.week_start_ts(datetime(2026, 4, 14, 9, 0).astimezone())
    db_conn.execute(
        "INSERT INTO mirror_snapshots(week_start, generated_at, email_sent, content) VALUES (?, ?, 0, ?)",
        (week_start, now_ts(), "mirror"),
    )
    email_prompt = temp_workspace / "weekly_email.txt"
    email_prompt.write_text("Compose a weekly email", encoding="utf-8")
    FakeSMTP.sent_messages.clear()
    sent = email_sender.send_weekly_email(
        db_conn,
        prompt_path=email_prompt,
        wiki_dir=temp_workspace / "wiki",
        client=_fake_llm(),
        model="heavy",
        email_config=type("EmailConfig", (), {"smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_user": "user@example.com"})(),
        user_config=type("UserConfig", (), {"email": "user@example.com"})(),
        scheduled_day="sunday",
        smtp_password="pw",
        force=True,
        now=datetime(2026, 4, 14, 9, 0).astimezone(),
        smtp_factory=FakeSMTP,
    )
    flag = db_conn.execute("SELECT email_sent FROM mirror_snapshots").fetchone()["email_sent"]
    assert sent is True
    assert flag == 1
    assert len(FakeSMTP.sent_messages) == 1


def test_email_is_not_sent_twice_for_same_week(db_conn, temp_workspace: Path) -> None:
    week_start = analyzer.week_start_ts(datetime(2026, 4, 14, 9, 0).astimezone())
    db_conn.execute(
        "INSERT INTO mirror_snapshots(week_start, generated_at, email_sent, content) VALUES (?, ?, 1, ?)",
        (week_start, now_ts(), "mirror"),
    )
    email_prompt = temp_workspace / "weekly_email.txt"
    email_prompt.write_text("Compose a weekly email", encoding="utf-8")
    sent = email_sender.send_weekly_email(
        db_conn,
        prompt_path=email_prompt,
        wiki_dir=temp_workspace / "wiki",
        client=_fake_llm(),
        model="heavy",
        email_config=type("EmailConfig", (), {"smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_user": "user@example.com"})(),
        user_config=type("UserConfig", (), {"email": "user@example.com"})(),
        scheduled_day="sunday",
        smtp_password="pw",
        force=True,
        now=datetime(2026, 4, 14, 9, 0).astimezone(),
        smtp_factory=FakeSMTP,
    )
    assert sent is False


def test_full_pipeline_integration(db_conn, temp_workspace: Path) -> None:
    chrome_profile = temp_workspace / "chrome"
    inbox = temp_workspace / "inbox"
    wiki_dir = temp_workspace / "wiki"
    obsidian_vault = temp_workspace / "obsidian_vault"
    chrome_profile.mkdir()
    inbox.mkdir()
    (inbox / "processed").mkdir()
    wiki_dir.mkdir()
    (wiki_dir / "topics").mkdir()
    shutil.copy2(FIXTURES / "chrome_history.db", chrome_profile / "History")
    shutil.copy2(FIXTURES / "claude_export.json", inbox / "claude_export.json")
    shutil.copytree(FIXTURES / "obsidian_vault", obsidian_vault)

    chrome.collect(db_conn, chrome_profile)
    chat_history.collect(db_conn, inbox)
    obsidian.collect(db_conn, obsidian_vault, excluded_folders=["Templates", "Attachments"], excluded_tags=[])

    topic_prompt = temp_workspace / "topic_prompt.txt"
    mirror_prompt = temp_workspace / "mirror_prompt.txt"
    wiki_prompt = temp_workspace / "wiki_prompt.txt"
    email_prompt = temp_workspace / "weekly_email.txt"
    topic_prompt.write_text("identify only genuine research topics", encoding="utf-8")
    mirror_prompt.write_text("psychological mirror", encoding="utf-8")
    wiki_prompt.write_text("maintaining a personal research wiki", encoding="utf-8")
    email_prompt.write_text("Compose a weekly email", encoding="utf-8")

    llm = _fake_llm()
    analyzer.analyze_topics(db_conn, prompt_path=topic_prompt, client=llm, model="fast")
    analyzer.analyze_mirror(
        db_conn,
        prompt_path=mirror_prompt,
        client=llm,
        model="heavy",
        lookback_days=7,
        scheduled_day=datetime.now().strftime("%A").lower(),
        force=True,
    )
    wiki_writer.write_wiki(
        db_conn,
        prompt_path=wiki_prompt,
        wiki_dir=wiki_dir,
        min_topic_recurrence=1,
        client=llm,
        model="heavy",
    )
    sent = email_sender.send_weekly_email(
        db_conn,
        prompt_path=email_prompt,
        wiki_dir=wiki_dir,
        client=llm,
        model="heavy",
        email_config=type("EmailConfig", (), {"smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_user": "user@example.com"})(),
        user_config=type("UserConfig", (), {"email": "user@example.com"})(),
        scheduled_day="sunday",
        smtp_password="pw",
        force=True,
        smtp_factory=FakeSMTP,
    )

    assert sent is True
    assert list((wiki_dir / "topics").glob("*.md"))
    assert db_conn.execute("SELECT COUNT(*) AS count FROM topics").fetchone()["count"] >= 1
