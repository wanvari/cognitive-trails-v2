from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import (
    AppConfig,
    AnalysisConfig,
    EmailConfig,
    LLMConfig,
    ModelConfig,
    ObsidianConfig,
    PathsConfig,
    ScheduleConfig,
    UserConfig,
)
from db import init_db, session

FIXTURES = PROJECT_ROOT / "tests" / "fixtures"


@pytest.fixture
def temp_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return workspace


@pytest.fixture
def temp_db(temp_workspace: Path) -> Path:
    db_path = temp_workspace / "state" / "cognitive_trails.db"
    init_db(db_path)
    return db_path


@pytest.fixture
def db_conn(temp_db: Path):
    with session(temp_db) as conn:
        yield conn


@pytest.fixture
def copied_chrome_profile(temp_workspace: Path) -> Path:
    profile = temp_workspace / "chrome"
    profile.mkdir(parents=True)
    shutil.copy2(FIXTURES / "chrome_history.db", profile / "History")
    return profile


@pytest.fixture
def copied_inbox(temp_workspace: Path) -> Path:
    inbox = temp_workspace / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "processed").mkdir(parents=True)
    return inbox


@pytest.fixture
def copied_obsidian_vault(temp_workspace: Path) -> Path:
    vault = temp_workspace / "obsidian_vault"
    shutil.copytree(FIXTURES / "obsidian_vault", vault)
    return vault


def build_config(
    root: Path,
    *,
    chrome_profile: Path,
    inbox: Path,
    wiki: Path,
    db_path: Path,
    obsidian_vault: Path,
) -> AppConfig:
    return AppConfig(
        user=UserConfig(name="Arnav", email="user@example.com"),
        paths=PathsConfig(
            obsidian_vault=obsidian_vault,
            chrome_profile=chrome_profile,
            inbox=inbox,
            wiki=wiki,
            state_db=db_path,
        ),
        obsidian=ObsidianConfig(excluded_folders=["Templates", "Attachments"], excluded_tags=[]),
        email=EmailConfig(
            smtp_host="smtp.gmail.com",
            smtp_port=587,
            smtp_user="user@example.com",
            smtp_password_env="MIND_MIRROR_SMTP_PASSWORD",
        ),
        llm=LLMConfig(
            local=ModelConfig(
                provider="openai_compatible",
                model="gemma3:12b",
                api_key_env=None,
                base_url="http://localhost:11434/v1",
            ),
            mirror=ModelConfig(
                provider="openai",
                model="gpt-5.4",
                api_key_env="OPENAI_API_KEY",
                base_url=None,
            ),
        ),
        schedule=ScheduleConfig(mirror_email_day="sunday", mirror_email_hour=9),
        analysis=AnalysisConfig(min_topic_recurrence=2, lookback_days_for_mirror=7),
        root=root,
    )
