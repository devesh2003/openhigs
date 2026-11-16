"""JSON chat calls to the local vLLM endpoint.

Structured outputs (json_schema) are only applied with thinking off on this endpoint, so a thinking
call asks for the JSON in the prompt, checks the answer, and falls back to the structured call.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from .. import config, gemini

log = logging.getLogger("studio.cine.llm")


class LLMError(RuntimeError):
    pass


async def _post(body: dict[str, Any], timeout: float) -> str:
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers)
    except httpx.HTTPError as e:
        raise LLMError(f"The planner LLM is unreachable ({e.__class__.__name__}).") from e
    if r.status_code != 200:
        raise LLMError(f"The planner LLM returned HTTP {r.status_code}: {r.text[:300]}")
    return (r.json()["choices"][0]["message"].get("content") or "").strip()


def _parse(text: str) -> dict[str, Any]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fenced:
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise LLMError("The planner LLM returned no JSON object.")
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise LLMError("The planner LLM returned malformed JSON.") from e
    if not isinstance(data, dict):
        raise LLMError("The planner LLM returned an unexpected shape.")
    return data


async def chat_json(system: str, user: str, schema: dict[str, Any], *, name: str, thinking: bool = False,
                    gemini_model: str | None = None, gemini_effort: str = "low",
                    max_tokens: int = 4000, temperature: float = 0.5, timeout: float = 240.0) -> dict[str, Any]:
    """`gemini_model` sends the call to Gemini first (schema and reasoning together are fine there);
    when Gemini stays busy or fails, the local model answers instead."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if gemini_model:
        # Gemini refuses schemas this size for constrained decoding ("too many states"), so it gets
        # JSON mode with the schema in the prompt, and the answer is checked here.
        body = {"model": gemini_model, "temperature": temperature, "max_tokens": max_tokens + 28000,
                "reasoning_effort": gemini_effort, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": f"{system}\n\nReply with one JSON object matching "
                                                           f"this JSON schema:\n{json.dumps(schema)}"},
                             messages[1]]}
        try:
            data = _parse(await gemini.chat(body, timeout * 2))
            missing = [k for k in schema.get("required", []) if k not in data]
            if not missing:
                return data
            log.warning("%s: Gemini answer lacks %s; using the local model", name, missing)
        except (gemini.GeminiError, LLMError) as e:
            log.warning("%s: Gemini %s failed (%s); using the local model", name, gemini_model, e)
    if thinking:
        body = {
            "model": config.LLM_MODEL, "temperature": temperature,
            "max_tokens": max_tokens + 12000,  # the reasoning shares this budget
            "chat_template_kwargs": {"enable_thinking": True},
            "messages": [{"role": "system", "content": f"{system}\n\nReply with one JSON object and nothing else. "
                                                       f"It must match this JSON schema:\n{json.dumps(schema)}"},
                         messages[1]],
        }
        try:
            data = _parse(await _post(body, timeout * 4))
            missing = [k for k in schema.get("required", []) if k not in data]
            if not missing:
                return data
            log.warning("%s: thinking answer lacks %s; retrying with structured output", name, missing)
        except LLMError as e:
            log.warning("%s: thinking answer unusable (%s); retrying with structured output", name, e)
    body = {
        "model": config.LLM_MODEL,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": True}},
        "messages": messages,
    }
    return _parse(await _post(body, timeout))
