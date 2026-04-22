"""Thin LLM client wrapper with retry support."""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Protocol


logger = logging.getLogger("cognitive_trails")


class LLMClient(Protocol):
    def complete(self, *, model: str, prompt: str, max_tokens: int | None = None) -> str:
        """Return raw text for a prompt."""


@dataclass
class OpenAIResponsesClient:
    api_key: str
    base_url: str | None = None

    def complete(self, *, model: str, prompt: str, max_tokens: int | None = None) -> str:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "openai package is required for live LLM calls. Install dependencies first."
            ) from exc
        client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=180.0)
        response = client.responses.create(
            model=model,
            input=prompt,
            max_output_tokens=max_tokens,
        )
        output_text = getattr(response, "output_text", None)
        if output_text:
            return output_text.strip()
        chunks: list[str] = []
        for item in getattr(response, "output", []) or []:
            for content in getattr(item, "content", []) or []:
                text = getattr(content, "text", None)
                if text:
                    chunks.append(text)
        return "\n".join(chunks).strip()


@dataclass
class OpenAICompatibleChatClient:
    api_key: str
    base_url: str

    def complete(self, *, model: str, prompt: str, max_tokens: int | None = None) -> str:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "openai package is required for live LLM calls. Install dependencies first."
            ) from exc
        client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=180.0)
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=max_tokens,
        )
        content = response.choices[0].message.content
        if isinstance(content, str):
            return content.strip()
        parts: list[str] = []
        for item in content or []:
            text = getattr(item, "text", None)
            if text:
                parts.append(text)
        return "\n".join(parts).strip()


def load_llm_client(
    *,
    provider: str,
    api_key_env: str | None = None,
    base_url: str | None = None,
) -> LLMClient:
    provider_name = provider.lower()
    if provider_name == "openai":
        if not api_key_env:
            raise RuntimeError("OpenAI provider requires an api_key_env setting.")
        api_key = os.getenv(api_key_env)
        if not api_key:
            raise RuntimeError(f"Missing LLM API key environment variable: {api_key_env}")
        return OpenAIResponsesClient(api_key=api_key, base_url=base_url)
    if provider_name == "openai_compatible":
        if not base_url:
            raise RuntimeError("openai_compatible provider requires a base_url setting.")
        api_key = os.getenv(api_key_env) if api_key_env else None
        return OpenAICompatibleChatClient(api_key=api_key or "ollama", base_url=base_url)
    raise RuntimeError(f"Unsupported LLM provider: {provider}")


def complete_with_retry(
    client: LLMClient,
    *,
    model: str,
    prompt: str,
    max_tokens: int | None = None,
    retries: int = 3,
    backoff_seconds: float = 1.0,
) -> str:
    last_error: Exception | None = None
    for attempt in range(retries):
        started = time.monotonic()
        logger.info(
            "LLM request start: model=%s attempt=%s/%s prompt_chars=%s max_tokens=%s",
            model,
            attempt + 1,
            retries,
            len(prompt),
            max_tokens if max_tokens is not None else "default",
        )
        try:
            response = client.complete(model=model, prompt=prompt, max_tokens=max_tokens)
            elapsed = time.monotonic() - started
            logger.info(
                "LLM request complete: model=%s elapsed=%.2fs response_chars=%s",
                model,
                elapsed,
                len(response),
            )
            return response
        except Exception as exc:  # pragma: no cover - exercised via tests using fake clients
            last_error = exc
            elapsed = time.monotonic() - started
            logger.warning(
                "LLM request failed: model=%s attempt=%s/%s elapsed=%.2fs error=%s",
                model,
                attempt + 1,
                retries,
                elapsed,
                exc,
            )
            if attempt == retries - 1:
                break
            time.sleep(backoff_seconds * (2**attempt))
    assert last_error is not None
    raise last_error


def parse_json_response(text: str) -> list[dict]:
    payload = text.strip()
    if payload.startswith("```"):
        payload = payload.strip("`")
        if "\n" in payload:
            payload = payload.split("\n", 1)[1]
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        stripped = payload.strip()
        if not stripped.startswith("["):
            raise
        decoder = json.JSONDecoder()
        items: list[dict] = []
        index = 1
        while index < len(stripped):
            while index < len(stripped) and stripped[index] in " \t\r\n,":
                index += 1
            if index >= len(stripped) or stripped[index] == "]":
                return items
            item, next_index = decoder.raw_decode(stripped, index)
            if isinstance(item, dict):
                items.append(item)
            index = next_index
        if items:
            return items
        raise
