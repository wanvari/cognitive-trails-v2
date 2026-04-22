"""Shared helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


CHROME_EPOCH_OFFSET_SECONDS = 11644473600


def now_ts() -> int:
    return int(datetime.now(tz=timezone.utc).timestamp())


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def normalize_content(value: Any) -> str:
    if isinstance(value, str):
        return " ".join(value.split())
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "topic"


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def expand_path(path_str: str) -> Path:
    return Path(os.path.expanduser(path_str)).resolve()


def chrome_time_to_unix(microseconds_since_1601: int | None) -> int:
    if not microseconds_since_1601:
        return 0
    return int((microseconds_since_1601 / 1_000_000) - CHROME_EPOCH_OFFSET_SECONDS)


def unix_to_chrome_time(unix_timestamp: int | None) -> int:
    if not unix_timestamp:
        return 0
    return int((unix_timestamp + CHROME_EPOCH_OFFSET_SECONDS) * 1_000_000)


def unix_to_datestr(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d")


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    ensure_parent(path)
    path.write_text(content, encoding="utf-8")
