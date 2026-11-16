"""Google Gemini calls: the OpenAI-compatible chat endpoint for text and JSON, and the native
generateContent endpoint for video (the compatible endpoint takes no video parts).

The free tier answers 429/503 under load, so every call retries with backoff; callers fall back to
the local Qwen model when it still fails.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from . import config

log = logging.getLogger("studio.gemini")

RETRY_STATUSES = {429, 500, 502, 503, 504}
BACKOFF_S = (2.0, 6.0)


class GeminiError(RuntimeError):
    pass


async def _post(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    last = ""
    for attempt in range(len(BACKOFF_S) + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(url, json=body, headers=headers)
        except httpx.HTTPError as e:
            last = f"{e.__class__.__name__}"
        else:
            if r.status_code == 200:
                return r.json()
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else None
            err = (data[0] if isinstance(data, list) and data else data or {}).get("error") or {}
            last = f"HTTP {r.status_code}: {err.get('message') or r.text[:200]}"
            if r.status_code not in RETRY_STATUSES:
                raise GeminiError(last)
        if attempt < len(BACKOFF_S):
            log.info("gemini busy (%s); retrying in %.0fs", last, BACKOFF_S[attempt])
            await asyncio.sleep(BACKOFF_S[attempt])
    raise GeminiError(last)


async def chat(body: dict[str, Any], timeout: float = 300.0) -> str:
    """OpenAI-style chat/completions; returns the message content."""
    data = await _post(f"{config.GEMINI_BASE_URL}/openai/chat/completions", body,
                       {"Authorization": f"Bearer {config.GEMINI_API_KEY}"}, timeout)
    choice = (data.get("choices") or [{}])[0]
    text = ((choice.get("message") or {}).get("content") or "").strip()
    if not text:
        raise GeminiError(f"empty answer (finish_reason={choice.get('finish_reason')})")
    return text


async def generate(model: str, system: str, parts: list[dict[str, Any]], *, effort: str, max_tokens: int,
                   temperature: float, timeout: float = 300.0) -> str:
    """Native generateContent (supports inline video); returns the text parts joined."""
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens,
                             "thinkingConfig": {"thinkingLevel": effort}},
    }
    data = await _post(f"{config.GEMINI_BASE_URL}/models/{model}:generateContent", body,
                       {"x-goog-api-key": config.GEMINI_API_KEY}, timeout)
    cand = (data.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []
                   if not p.get("thought")).strip()
    if not text:
        raise GeminiError(f"empty answer (finishReason={cand.get('finishReason')})")
    return text


_ping: tuple[float, bool] | None = None


async def reachable() -> bool:
    """Whether the key can list models (cached for a minute; listing does not spend generate quota)."""
    global _ping
    if _ping and time.monotonic() - _ping[0] < 60:
        return _ping[1]
    ok = False
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"{config.GEMINI_BASE_URL}/models", params={"pageSize": 1},
                                 headers={"x-goog-api-key": config.GEMINI_API_KEY})
        ok = r.status_code == 200
    except httpx.HTTPError:
        ok = False
    _ping = (time.monotonic(), ok)
    return ok
