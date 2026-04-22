"""Configuration loading and validation."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from utils import expand_path

try:  # pragma: no cover - optional dependency
    import yaml
except ImportError:  # pragma: no cover - exercised in environments without PyYAML
    yaml = None


class ConfigError(ValueError):
    """Raised when the config is missing required fields."""


def _parse_scalar(value: str) -> Any:
    text = value.strip()
    if text in {"[]", "{}"}:
        return ast.literal_eval(text)
    if text.startswith(('"', "'", "[", "{")):
        return ast.literal_eval(text)
    if text.isdigit():
        return int(text)
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered == "null":
        return None
    return text


def _simple_yaml_load(text: str) -> dict[str, Any]:
    cleaned_lines = [
        line.rstrip("\n")
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    def parse_block(index: int, indent: int) -> tuple[Any, int]:
        if index >= len(cleaned_lines):
            return {}, index
        line = cleaned_lines[index]
        current_indent = len(line) - len(line.lstrip(" "))
        if line.strip().startswith("- "):
            items: list[Any] = []
            while index < len(cleaned_lines):
                line = cleaned_lines[index]
                current_indent = len(line) - len(line.lstrip(" "))
                stripped = line.strip()
                if current_indent != indent or not stripped.startswith("- "):
                    break
                value = stripped[2:].strip()
                if not value:
                    nested, index = parse_block(index + 1, indent + 2)
                    items.append(nested)
                else:
                    items.append(_parse_scalar(value))
                    index += 1
            return items, index

        mapping: dict[str, Any] = {}
        while index < len(cleaned_lines):
            line = cleaned_lines[index]
            current_indent = len(line) - len(line.lstrip(" "))
            stripped = line.strip()
            if current_indent < indent or stripped.startswith("- "):
                break
            if current_indent > indent:
                raise ConfigError(f"Invalid indentation near: {stripped}")
            key, _, rest = stripped.partition(":")
            if not _:
                raise ConfigError(f"Invalid config line: {stripped}")
            value = rest.strip()
            if value == "":
                nested, index = parse_block(index + 1, indent + 2)
                mapping[key] = nested
            else:
                mapping[key] = _parse_scalar(value)
                index += 1
        return mapping, index

    parsed, _ = parse_block(0, 0)
    if not isinstance(parsed, dict):
        raise ConfigError("Config root must be a mapping.")
    return parsed


def _require(mapping: dict[str, Any], key: str, prefix: str) -> Any:
    if key not in mapping or mapping[key] in (None, ""):
        raise ConfigError(f"Missing required config field: {prefix}{key}")
    return mapping[key]


@dataclass(frozen=True)
class UserConfig:
    name: str
    email: str


@dataclass(frozen=True)
class PathsConfig:
    obsidian_vault: Path
    chrome_profile: Path
    inbox: Path
    wiki: Path
    state_db: Path


@dataclass(frozen=True)
class ObsidianConfig:
    excluded_folders: list[str]
    excluded_tags: list[str]


@dataclass(frozen=True)
class EmailConfig:
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password_env: str


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    api_key_env: str | None
    base_url: str | None


@dataclass(frozen=True)
class LLMConfig:
    local: ModelConfig
    mirror: ModelConfig


@dataclass(frozen=True)
class ScheduleConfig:
    mirror_email_day: str
    mirror_email_hour: int


@dataclass(frozen=True)
class AnalysisConfig:
    min_topic_recurrence: int
    lookback_days_for_mirror: int


@dataclass(frozen=True)
class AppConfig:
    user: UserConfig
    paths: PathsConfig
    obsidian: ObsidianConfig
    email: EmailConfig
    llm: LLMConfig
    schedule: ScheduleConfig
    analysis: AnalysisConfig
    root: Path


def load_config(config_path: str | Path) -> AppConfig:
    path = Path(config_path).resolve()
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")

    text = path.read_text(encoding="utf-8")
    if yaml is not None:
        raw = yaml.safe_load(text) or {}
    else:
        raw = _simple_yaml_load(text)

    root = path.parent
    user = raw.get("user") or {}
    paths = raw.get("paths") or {}
    obsidian = raw.get("obsidian") or {}
    email = raw.get("email") or {}
    llm = raw.get("llm") or {}
    llm_local = llm.get("local") or {}
    llm_mirror = llm.get("mirror") or {}
    schedule = raw.get("schedule") or {}
    analysis = raw.get("analysis") or {}

    def project_path(value: str) -> Path:
        if value.startswith("./"):
            return (root / value[2:]).resolve()
        expanded = Path(value).expanduser()
        if expanded.is_absolute():
            return expanded.resolve()
        return (root / value).resolve()

    return AppConfig(
        user=UserConfig(
            name=_require(user, "name", "user."),
            email=_require(user, "email", "user."),
        ),
        paths=PathsConfig(
            obsidian_vault=project_path(_require(paths, "obsidian_vault", "paths.")),
            chrome_profile=project_path(_require(paths, "chrome_profile", "paths.")),
            inbox=project_path(_require(paths, "inbox", "paths.")),
            wiki=project_path(_require(paths, "wiki", "paths.")),
            state_db=project_path(_require(paths, "state_db", "paths.")),
        ),
        obsidian=ObsidianConfig(
            excluded_folders=list(obsidian.get("excluded_folders", [])),
            excluded_tags=list(obsidian.get("excluded_tags", [])),
        ),
        email=EmailConfig(
            smtp_host=_require(email, "smtp_host", "email."),
            smtp_port=int(_require(email, "smtp_port", "email.")),
            smtp_user=_require(email, "smtp_user", "email."),
            smtp_password_env=_require(email, "smtp_password_env", "email."),
        ),
        llm=LLMConfig(
            local=ModelConfig(
                provider=str(_require(llm_local, "provider", "llm.local.")).lower(),
                model=_require(llm_local, "model", "llm.local."),
                api_key_env=llm_local.get("api_key_env") or None,
                base_url=llm_local.get("base_url") or None,
            ),
            mirror=ModelConfig(
                provider=str(_require(llm_mirror, "provider", "llm.mirror.")).lower(),
                model=_require(llm_mirror, "model", "llm.mirror."),
                api_key_env=_require(llm_mirror, "api_key_env", "llm.mirror."),
                base_url=llm_mirror.get("base_url") or None,
            ),
        ),
        schedule=ScheduleConfig(
            mirror_email_day=str(_require(schedule, "mirror_email_day", "schedule.")).lower(),
            mirror_email_hour=int(_require(schedule, "mirror_email_hour", "schedule.")),
        ),
        analysis=AnalysisConfig(
            min_topic_recurrence=int(
                _require(analysis, "min_topic_recurrence", "analysis.")
            ),
            lookback_days_for_mirror=int(
                _require(analysis, "lookback_days_for_mirror", "analysis.")
            ),
        ),
        root=root,
    )
