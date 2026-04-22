"""Cognitive Trails pipeline entry point."""

from __future__ import annotations

import argparse
import os
import sqlite3
from datetime import datetime

from collectors import chat_history, chrome, obsidian
from config import AppConfig, load_config
from db import DatabaseError, connect, init_db, session
from llm import load_llm_client
from logging_utils import setup_logging
from pipeline import analyzer, email_sender, wiki_writer
from schema import SCHEMA_SQL


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the Cognitive Trails pipeline.")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--stage", choices=["collect", "analyze", "wiki", "email"])
    parser.add_argument("--source", choices=["chrome", "chat", "obsidian"])
    parser.add_argument("--force-mirror", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reprocess-from")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


def _parse_date(value: str | None) -> int | None:
    if not value:
        return None
    return int(datetime.fromisoformat(value).timestamp())


def _require_email_password(config: AppConfig) -> str:
    password = os.getenv(config.email.smtp_password_env)
    if not password:
        raise RuntimeError(
            f"Missing SMTP password environment variable: {config.email.smtp_password_env}"
        )
    return password


def _run_collect(
    conn, config: AppConfig, logger, *, source: str | None, dry_run: bool
) -> tuple[int, bool]:
    total_new = 0
    had_failure = False
    collectors = []
    if source in (None, "chrome"):
        collectors.append(
            ("chrome", lambda: chrome.collect(conn, config.paths.chrome_profile, dry_run=dry_run))
        )
    if source in (None, "chat"):
        collectors.append(("chat", lambda: chat_history.collect(conn, config.paths.inbox, dry_run=dry_run)))
    if source in (None, "obsidian"):
        collectors.append(
            (
                "obsidian",
                lambda: obsidian.collect(
                    conn,
                    config.paths.obsidian_vault,
                    excluded_folders=config.obsidian.excluded_folders,
                    excluded_tags=config.obsidian.excluded_tags,
                    dry_run=dry_run,
                ),
            )
        )

    for name, runner in collectors:
        try:
            summary = runner()
            total_new += summary.new
            logger.info(
                "Collector %s complete: found=%s new=%s skipped=%s",
                name,
                summary.found,
                summary.new,
                summary.skipped,
            )
            for error in summary.errors:
                logger.warning("Collector %s warning: %s", name, error)
        except Exception as exc:
            had_failure = True
            logger.error("Collector %s failed: %s", name, exc)
    return total_new, had_failure


def _run_analyze(
    conn,
    config: AppConfig,
    logger,
    *,
    force_mirror: bool,
    reprocess_from: int | None,
    dry_run: bool,
) -> int:
    local_client = load_llm_client(
        provider=config.llm.local.provider,
        api_key_env=config.llm.local.api_key_env,
        base_url=config.llm.local.base_url,
    )
    analyzed = analyzer.analyze_topics(
        conn,
        prompt_path=config.root / "prompts" / "topic_extraction.txt",
        summary_prompt_path=config.root / "prompts" / "conversation_summary.txt",
        client=local_client,
        model=config.llm.local.model,
        reprocess_from=reprocess_from,
        dry_run=dry_run,
    )
    logger.info("Topic analysis complete: events_analyzed=%s", analyzed)
    if force_mirror or analyzer.should_run_mirror(
        now=datetime.now().astimezone(),
        scheduled_day=config.schedule.mirror_email_day,
        force=False,
    ):
        mirror_client = load_llm_client(
            provider=config.llm.mirror.provider,
            api_key_env=config.llm.mirror.api_key_env,
            base_url=config.llm.mirror.base_url,
        )
        snapshot_id = analyzer.analyze_mirror(
            conn,
            prompt_path=config.root / "prompts" / "mirror_analysis.txt",
            client=mirror_client,
            model=config.llm.mirror.model,
            lookback_days=config.analysis.lookback_days_for_mirror,
            scheduled_day=config.schedule.mirror_email_day,
            force=force_mirror,
            dry_run=dry_run,
        )
        if snapshot_id:
            logger.info("Mirror analysis complete: snapshot_id=%s", snapshot_id)
    else:
        logger.info("Mirror analysis skipped: today does not match scheduled mirror day.")
    return analyzed


def _run_wiki(conn, config: AppConfig, logger, *, dry_run: bool) -> int:
    client = load_llm_client(
        provider=config.llm.local.provider,
        api_key_env=config.llm.local.api_key_env,
        base_url=config.llm.local.base_url,
    )
    result = wiki_writer.write_wiki(
        conn,
        prompt_path=config.root / "prompts" / "wiki_synthesis.txt",
        wiki_dir=config.paths.wiki,
        min_topic_recurrence=config.analysis.min_topic_recurrence,
        client=client,
        model=config.llm.local.model,
        dry_run=dry_run,
    )
    logger.info(
        "Wiki stage complete: pages_created=%s pages_updated=%s pages_removed=%s",
        result["created"],
        result["updated"],
        result["removed"],
    )
    return result["created"] + result["updated"]


def _run_email(conn, config: AppConfig, logger, *, force_mirror: bool, dry_run: bool) -> int:
    now = datetime.now().astimezone()
    if not analyzer.should_run_mirror(
        now=now,
        scheduled_day=config.schedule.mirror_email_day,
        force=force_mirror,
    ):
        logger.info("Weekly email stage skipped: today does not match scheduled mirror day.")
        return 0
    week_start = analyzer.week_start_ts(now)
    snapshot = conn.execute(
        "SELECT id, email_sent FROM mirror_snapshots WHERE week_start = ? ORDER BY id DESC LIMIT 1",
        (week_start,),
    ).fetchone()
    if not snapshot or snapshot["email_sent"]:
        logger.info("Weekly email stage skipped: no unsent snapshot for the current week.")
        return 0
    client = load_llm_client(
        provider=config.llm.mirror.provider,
        api_key_env=config.llm.mirror.api_key_env,
        base_url=config.llm.mirror.base_url,
    )
    smtp_password = _require_email_password(config)
    sent = email_sender.send_weekly_email(
        conn,
        prompt_path=config.root / "prompts" / "weekly_email.txt",
        wiki_dir=config.paths.wiki,
        client=client,
        model=config.llm.mirror.model,
        email_config=config.email,
        user_config=config.user,
        scheduled_day=config.schedule.mirror_email_day,
        smtp_password=smtp_password,
        force=force_mirror,
        now=now,
        dry_run=dry_run,
    )
    if sent:
        logger.info("Weekly email stage complete: sent=1")
        return 1
    logger.info("Weekly email stage complete: sent=0")
    return 0


def main() -> int:
    args = _parse_args()
    config = load_config(args.config)
    if not args.dry_run:
        init_db(config.paths.state_db)
    logger, _ = setup_logging(config.root / "logs", verbose=args.verbose, dry_run=args.dry_run)
    if args.dry_run:
        logger.info("Dry run enabled. No files or database state will be modified.")

    started_at = int(datetime.now().timestamp())
    reprocess_from = _parse_date(args.reprocess_from)
    partial_failure = False

    try:
        if args.dry_run:
            if config.paths.state_db.exists():
                source_conn = connect(config.paths.state_db)
                conn = sqlite3.connect(":memory:")
                conn.row_factory = sqlite3.Row
                source_conn.backup(conn)
                source_conn.close()
            else:
                conn = sqlite3.connect(":memory:")
                conn.row_factory = sqlite3.Row
                conn.executescript(SCHEMA_SQL)
            run_id = None
        else:
            conn_ctx = session(config.paths.state_db)
            conn = conn_ctx.__enter__()
            run_id = conn.execute(
                "INSERT INTO runs(started_at, status) VALUES (?, 'running')",
                (started_at,),
            ).lastrowid
        try:
            events_collected = 0
            events_analyzed = 0
            wiki_pages_updated = 0
            stage_errors: list[str] = []
            if args.stage in (None, "collect"):
                try:
                    events_collected, collect_failed = _run_collect(
                        conn,
                        config,
                        logger,
                        source=args.source,
                        dry_run=args.dry_run,
                    )
                    partial_failure = partial_failure or collect_failed
                except Exception as exc:
                    partial_failure = True
                    stage_errors.append(f"collect: {exc}")
                    logger.error("Collect stage failed: %s", exc)
            if args.stage in (None, "analyze"):
                try:
                    events_analyzed = _run_analyze(
                        conn,
                        config,
                        logger,
                        force_mirror=args.force_mirror,
                        reprocess_from=reprocess_from,
                        dry_run=args.dry_run,
                    )
                except Exception as exc:
                    partial_failure = True
                    stage_errors.append(f"analyze: {exc}")
                    logger.error("Analyze stage failed: %s", exc)
            if args.stage in (None, "wiki"):
                try:
                    wiki_pages_updated = _run_wiki(conn, config, logger, dry_run=args.dry_run)
                except Exception as exc:
                    partial_failure = True
                    stage_errors.append(f"wiki: {exc}")
                    logger.error("Wiki stage failed: %s", exc)
            if args.stage in (None, "email"):
                try:
                    _run_email(
                        conn,
                        config,
                        logger,
                        force_mirror=args.force_mirror,
                        dry_run=args.dry_run,
                    )
                except Exception as exc:
                    partial_failure = True
                    stage_errors.append(f"email: {exc}")
                    logger.error("Email stage failed: %s", exc)
            if run_id is not None:
                conn.execute(
                    """
                    UPDATE runs
                    SET finished_at = ?, status = ?, events_collected = ?, events_analyzed = ?,
                        wiki_pages_updated = ?, error_message = ?
                    WHERE id = ?
                    """,
                    (
                        int(datetime.now().timestamp()),
                        "partial" if partial_failure else "success",
                        events_collected,
                        events_analyzed,
                        wiki_pages_updated,
                        "; ".join(stage_errors) or None,
                        run_id,
                    ),
                )
        finally:
            if args.dry_run:
                conn.rollback()
                conn.close()
            else:
                conn_ctx.__exit__(None, None, None)
    except DatabaseError as exc:
        logger.critical(str(exc))
        return 1
    except Exception as exc:
        logger.error("Pipeline failed: %s", exc)
        return 1
    return 1 if partial_failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
