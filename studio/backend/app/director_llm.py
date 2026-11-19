"""The Responses API endpoint the Director's Codex talks to (provider `studio_llm`), for every model.

Codex keeps one provider per thread, so all Director models go through here and a run can change
model between turns (e.g. when one is rate limited). Per model the request is sent to its upstream:
  azure         GPT-6.1 Sol on Azure, as is
  azure_compat  Kimi / DeepSeek on Azure, without the fields they reject (`reasoning`, `text.verbosity`)
                and without image parts (they read text only; frames reach them as descriptions)
  local         the local Qwen on vLLM
Reasoning items another model wrote earlier in the thread are dropped from the history: a model can
only read back its own (encrypted) reasoning. Answers stream back unchanged.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import config, director_profile

log = logging.getLogger("studio.director_llm")

router = APIRouter(prefix="/api/director-llm/v1")


def _local(request: Request) -> None:
    if request.headers.get("x-forwarded-for") or (request.client and request.client.host not in ("127.0.0.1", "::1")):
        raise HTTPException(403, "local only")


def _strip_images(items: Any) -> Any:
    if isinstance(items, list):
        return [_strip_images(i) for i in items]
    if isinstance(items, dict):
        if items.get("type") in ("input_image", "image_url", "image"):
            return {"type": "input_text", "text": "[image omitted: this model reads text only]"}
        return {k: _strip_images(v) for k, v in items.items()}
    return items


def _own_reasoning(items: list[Any], upstream: str) -> list[Any]:
    """Keep reasoning items only where the current model can have written them: GPT's carry its
    encrypted content; the other models get none back (theirs are not resent either)."""
    out = []
    for it in items:
        if isinstance(it, dict) and it.get("type") == "reasoning":
            if upstream != "azure" or not it.get("encrypted_content"):
                continue
        out.append(it)
    return out


def prepare(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """(upstream, request body) for one Codex request."""
    try:
        spec = director_profile.model(body.get("model"))
    except ValueError:
        raise HTTPException(400, f"unknown Director model {body.get('model')!r}")
    upstream = spec["upstream"]
    out = dict(body)
    if isinstance(out.get("input"), list):
        out["input"] = _own_reasoning(out["input"], upstream)
    if upstream == "azure_compat":
        out.pop("reasoning", None)
        if isinstance(out.get("text"), dict):
            out["text"] = {k: v for k, v in out["text"].items() if k != "verbosity"}  # keep the output format
            if not out["text"]:
                out.pop("text")
        if "input" in out:
            out["input"] = _strip_images(out["input"])
    if upstream == "local":
        out["model"] = config.LLM_MODEL or out["model"]
    return upstream, out


def _target(upstream: str) -> tuple[str, dict[str, str]]:
    if upstream == "local":
        headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
        return f"{config.LLM_BASE_URL}/responses", headers
    return f"{config.AZURE_OPENAI_BASE_URL}/responses", {"Authorization": f"Bearer {config.AZURE_API_KEY}"}


@router.post("/responses")
async def responses(request: Request):
    _local(request)
    upstream, body = prepare(await request.json())
    url, headers = _target(upstream)
    headers = {**headers, "Content-Type": "application/json"}
    if not body.get("stream"):
        async with httpx.AsyncClient(timeout=900) as c:
            r = await c.post(url, json=body, headers=headers)
        return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    client = httpx.AsyncClient(timeout=httpx.Timeout(900, read=900))
    upstream_r = await client.send(client.build_request("POST", url, json=body, headers=headers), stream=True)
    if upstream_r.status_code >= 400:
        text = await upstream_r.aread()
        await upstream_r.aclose()
        await client.aclose()
        log.warning("director model %s: HTTP %s %s", body.get("model"), upstream_r.status_code, text[:300])
        try:
            return JSONResponse(json.loads(text), status_code=upstream_r.status_code)
        except ValueError:
            return JSONResponse({"error": {"message": text.decode(errors="replace")[:500]}},
                                status_code=upstream_r.status_code)

    async def relay():
        try:
            async for chunk in upstream_r.aiter_raw():
                yield chunk
        finally:
            await upstream_r.aclose()
            await client.aclose()

    return StreamingResponse(relay(), status_code=upstream_r.status_code,
                             media_type=upstream_r.headers.get("content-type", "text/event-stream"))
