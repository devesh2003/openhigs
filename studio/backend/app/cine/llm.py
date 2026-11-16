"""JSON-schema chat calls to the local vLLM endpoint (structured outputs, thinking off)."""
from __future__ import annotations

import json
from typing import Any

import httpx

from .. import config


class LLMError(RuntimeError):
    pass


async def chat_json(system: str, user: str, schema: dict[str, Any], *, name: str,
                    max_tokens: int = 4000, temperature: float = 0.5, timeout: float = 240.0) -> dict[str, Any]:
    body = {
        "model": config.LLM_MODEL,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": True}},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers)
    except httpx.HTTPError as e:
        raise LLMError(f"The planner LLM is unreachable ({e.__class__.__name__}).") from e
    if r.status_code != 200:
        raise LLMError(f"The planner LLM returned HTTP {r.status_code}: {r.text[:300]}")
    text = (r.json()["choices"][0]["message"].get("content") or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError("The planner LLM returned malformed JSON.") from e
    if not isinstance(data, dict):
        raise LLMError("The planner LLM returned an unexpected shape.")
    return data
