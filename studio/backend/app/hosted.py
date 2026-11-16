"""Hosted LLM calls (Gemini, Azure AI Foundry) through their OpenAI-compatible chat endpoints, plus
Gemini's native generateContent for video (the compatible endpoints take no video parts).

Hosted endpoints answer 429/5xx under load, so every call retries with backoff; callers fall back to
the local Qwen model when it still fails. Per-model request quirks come from config.REMOTE_MODELS.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any

import httpx

from . import config, sensitive, settings

log = logging.getLogger("studio.hosted")

RETRY_STATUSES = {429, 500, 502, 503, 504}
BACKOFF_S = (2.0, 6.0)


class HostedError(RuntimeError):
    pass


class HostedRefusal(HostedError):
    """The model or its provider declined the content (a safety filter, not a fault)."""


class HostedBlocked(HostedError):
    """Confidential mode stopped a request that had not passed the local audit."""


# Provider wording for a declined prompt or answer.
FILTER_RE = re.compile(r"content[_ ]filter|content management policy|responsibleaipolicyviolation|safety|"
                       r"prohibited content|blocked", re.I)
# A short answer that declines instead of doing the task.
REFUSAL_RE = re.compile(r"^\W*(?:i'?m sorry|sorry|i (?:can(?:no|')t|cannot|am unable|won'?t|will not)|"
                        r"i'?m (?:not able|unable)|unfortunately,? i)", re.I)


def is_refusal_text(text: str) -> bool:
    t = (text or "").strip()
    return len(t) < 600 and "{" not in t and bool(REFUSAL_RE.search(t))


_approved: set[str] = set()


def _digest(messages: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(messages, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def approve(messages: list[dict[str, Any]]) -> None:
    """Confidential mode: these exact messages passed the local audit and may be sent."""
    if len(_approved) > 256:
        _approved.clear()
    _approved.add(_digest(messages))


def _guard(messages: list[dict[str, Any]]) -> None:
    if not settings.confidential():
        return
    text = json.dumps(messages, ensure_ascii=False)
    found = sensitive.hits(text)
    if _digest(messages) not in _approved or found:
        raise HostedBlocked("confidential mode: this request was not cleared by the local audit"
                            + (f" (listed terms: {', '.join(found[:5])})" if found else ""))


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
            try:
                data = r.json()
            except ValueError:
                data = None
            err = (data[0] if isinstance(data, list) and data else data or {}).get("error") or {}
            last = f"HTTP {r.status_code}: {(err.get('message') if isinstance(err, dict) else err) or r.text[:200]}"
            code = str(err.get("code") or "") if isinstance(err, dict) else ""
            if r.status_code == 400 and (FILTER_RE.search(code) or FILTER_RE.search(last)):
                raise HostedRefusal(last)
            if r.status_code not in RETRY_STATUSES:
                raise HostedError(last)
        if attempt < len(BACKOFF_S):
            log.info("hosted model busy (%s); retrying in %.0fs", last, BACKOFF_S[attempt])
            await asyncio.sleep(BACKOFF_S[attempt])
    raise HostedError(last)


def wire(target: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """The request as this model accepts it."""
    out = {**body, "model": target["id"], "reasoning_effort": target["effort"]}
    out.pop("chat_template_kwargs", None)
    if target.get("mct") and "max_tokens" in out:
        out["max_completion_tokens"] = out.pop("max_tokens")
    if target.get("notemp"):
        out.pop("temperature", None)
    if target.get("nostop"):
        out.pop("stop", None)
    return out


async def chat(target: dict[str, Any], body: dict[str, Any], timeout: float = 300.0) -> str:
    """OpenAI-style chat/completions on the target's endpoint; returns the message content.
    Raises HostedRefusal when the provider filters the request or the model declines it."""
    _guard(body["messages"])
    data = await _post(f"{target['base_url']}/chat/completions", wire(target, body),
                       {"Authorization": f"Bearer {target['key']}"}, timeout)
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    text = (msg.get("content") or "").strip()
    finish = str(choice.get("finish_reason") or "")
    if FILTER_RE.search(finish) or msg.get("refusal"):
        raise HostedRefusal(f"declined (finish_reason={finish}{', ' + str(msg['refusal'])[:200] if msg.get('refusal') else ''})")
    if not text:
        raise HostedError(f"empty answer (finish_reason={finish})")
    if is_refusal_text(text):
        raise HostedRefusal(f"declined: {text[:200]}")
    return text


async def gemini_video(target: dict[str, Any], system: str, parts: list[dict[str, Any]], *, max_tokens: int,
                       temperature: float, timeout: float = 300.0) -> str:
    """Gemini's native generateContent (takes inline video); returns the text parts joined."""
    if settings.confidential():
        raise HostedBlocked("confidential mode: reference media stays on this server")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens,
                             "thinkingConfig": {"thinkingLevel": target["effort"]}},
    }
    data = await _post(f"{config.GEMINI_BASE_URL}/models/{target['id']}:generateContent", body,
                       {"x-goog-api-key": target["key"]}, timeout)
    cand = (data.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []
                   if not p.get("thought")).strip()
    if not text:
        raise HostedError(f"empty answer (finishReason={cand.get('finishReason')})")
    return text


_ping: dict[str, tuple[float, bool]] = {}


async def reachable(target: dict[str, Any]) -> bool:
    """Whether the key can list models (cached for a minute; listing spends no generation quota)."""
    hit = _ping.get(target["provider"])
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"{target['base_url']}/models", headers={"Authorization": f"Bearer {target['key']}"})
        ok = r.status_code == 200
    except httpx.HTTPError:
        ok = False
    _ping[target["provider"]] = (time.monotonic(), ok)
    return ok
