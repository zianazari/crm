"""A minimal client for a self-hosted language model (Ollama's chat API).

Kept behind one function so the model or server can change without touching callers;
tests replace :func:`get_chat` with a fake.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import get_settings


class AiError(Exception):
    """The model was unreachable or returned something unusable."""


ChatFn = Callable[[str, str, dict[str, Any]], dict[str, Any]]


def ollama_chat(system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Sends one system + user turn; the reply is constrained to ``schema`` (JSON Schema)
    and returned parsed."""
    settings = get_settings()
    if not settings.ai_url:
        raise AiError("دستیار هوش مصنوعی پیکربندی نشده است.")
    try:
        response = httpx.post(
            f"{settings.ai_url.rstrip('/')}/api/chat",
            json={
                "model": settings.ai_model,
                "stream": False,
                "format": schema,
                "options": {"temperature": 0.2},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=settings.ai_timeout_seconds,
        )
        response.raise_for_status()
        content = response.json()["message"]["content"]
        parsed = json.loads(content)
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise AiError(f"پاسخ مدل قابل استفاده نبود ({type(exc).__name__}).") from exc
    if not isinstance(parsed, dict):
        raise AiError("پاسخ مدل قالب درستی نداشت.")
    return parsed


_chat: ChatFn = ollama_chat


def get_chat() -> ChatFn:
    return _chat


def set_chat(fn: ChatFn) -> None:
    """For tests."""
    global _chat
    _chat = fn


def enabled() -> bool:
    return bool(get_settings().ai_url)
