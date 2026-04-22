"""First-run project bootstrap."""

from __future__ import annotations

import os
from pathlib import Path

from db import init_db
from utils import write_text


ROOT = Path(__file__).resolve().parent


CONFIG_TEMPLATE = """# Cognitive Trails configuration
# Replace placeholder values before your first real run.

user:
  name: "Arnav"
  email: "user@example.com"

paths:
  obsidian_vault: "/path/to/obsidian/vault"
  chrome_profile: "~/Library/Application Support/Google/Chrome/Default"
  inbox: "./inbox"
  wiki: "./wiki"
  state_db: "./state/cognitive_trails.db"

obsidian:
  excluded_folders:
    - "Templates"
    - "Attachments"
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
  min_topic_recurrence: 1
  lookback_days_for_mirror: 7
"""


PROMPT_TEMPLATE = """<!--
Model tier: <fast|heavy>
Expected output: <describe output here>
Failure modes: <describe likely issues and required handling>
-->
"""


def main() -> None:
    for relative in [
        "inbox",
        "inbox/processed",
        "wiki/topics",
        "state",
        "logs",
        "prompts",
    ]:
        (ROOT / relative).mkdir(parents=True, exist_ok=True)

    init_db(ROOT / "state" / "cognitive_trails.db")

    config_path = ROOT / "config.yaml"
    if not config_path.exists():
        write_text(config_path, CONFIG_TEMPLATE)

    for prompt_name in [
        "conversation_summary.txt",
        "topic_extraction.txt",
        "wiki_synthesis.txt",
        "mirror_analysis.txt",
        "weekly_email.txt",
    ]:
        prompt_path = ROOT / "prompts" / prompt_name
        if not prompt_path.exists():
            write_text(prompt_path, PROMPT_TEMPLATE)

    print("Cognitive Trails setup complete.")
    print()
    print("Checklist before first run:")
    print("1. Edit config.yaml with your real Obsidian path, email, and preferences.")
    print("2. Make sure your local Gemma server is running at http://localhost:11434/v1.")
    print("3. Confirm OPENAI_API_KEY is set.")
    print("4. Confirm MIND_MIRROR_SMTP_PASSWORD is set.")
    print("5. Drop any chat exports into inbox/.")
    print("6. Run: python main.py --stage collect")
    print()
    print(
        "Environment check:",
        f"OPENAI_API_KEY={'set' if os.getenv('OPENAI_API_KEY') else 'missing'},",
        f"MIND_MIRROR_SMTP_PASSWORD={'set' if os.getenv('MIND_MIRROR_SMTP_PASSWORD') else 'missing'}",
    )


if __name__ == "__main__":
    main()
