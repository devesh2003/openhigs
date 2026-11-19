"""The Responses API endpoint the Director's Codex talks to (provider `studio_llm`), for every model.

Codex keeps one provider per thread, so all Director models go through here and a run can change
model between turns (e.g. when one is rate limited). Per model the request is sent to its upstream:
  azure         GPT-6.1 Sol on Azure, as is
  azure_compat  Kimi / DeepSeek on Azure, without the fields they reject (`reasoning`, `text.verbosity`)
                and without image parts (they read text only; frames reach them as descriptions)
  local         the local Qwen on vLLM
Reasoning items another model wrote earlier in the thread are dropped from the history: a model can
only read back its own (encrypted) reasoning. Answers stream back unchanged. Images the hosted content
filter rejects are withheld for the rest of the run and replaced by a local description.
"""
from __future__ import annotations

import hashlib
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


def _image_url(item: dict[str, Any]) -> str | None:
    url = item.get("image_url")
    url = url.get("url") if isinstance(url, dict) else url
    return url if isinstance(url, str) else None


def _image_urls(items: Any) -> list[str]:
    if isinstance(items, list):
        return [u for i in items for u in _image_urls(i)]
    if isinstance(items, dict):
        if items.get("type") in ("input_image", "image_url", "image"):
            return [u] if (u := _image_url(items)) else []
        return [u for v in items.values() for u in _image_urls(v)]
    return []


def _sha(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()


# Azure's image filter rejects harmless frames now and then, and not deterministically (the same contact sheet
# passes two times in three). Codex resends every image of the thread with every request, so long runs hit it
# often, and a rejection fails the turn. A rejected request is first resent as is; if it keeps failing, the
# newest unproven images, then all of them, are withheld for the rest of the run and replaced by the local
# vision model's description. Images that went through are remembered.
RESENDS = 2
_FILTER_FILE = config.DATA_DIR / "director_llm_filter.json"   # survives studio restarts


def _load_filter() -> tuple[set[str], dict[str, str]]:
    try:
        d = json.loads(_FILTER_FILE.read_text())
        return set(d.get("passed") or []), dict(d.get("withheld") or {})
    except (OSError, ValueError):
        return set(), {}


_PASSED, _WITHHELD = _load_filter()   # image shas that went through; image sha -> replacement text


def _save_filter() -> None:
    try:
        _FILTER_FILE.write_text(json.dumps({"passed": sorted(_PASSED)[-5000:], "withheld": _WITHHELD}))
    except OSError as e:
        log.warning("could not save the content-filter memory: %s", e)


def _suspects(items: list[Any], wide: bool) -> list[str]:
    """Images to withhold after a rejection: first those of the newest input item that has images not known
    to pass (the tool result just added), then every image not known to pass, then all of them."""
    def fresh(its: Any) -> list[str]:
        return [u for u in _image_urls(its) if _sha(u) not in _PASSED and _sha(u) not in _WITHHELD]

    if not wide:
        for it in reversed(items):
            if fresh(it):
                return fresh(it)
    return fresh(items) or [u for u in _image_urls(items) if _sha(u) not in _WITHHELD]


async def _describe(url: str) -> str:
    from .cine.frame_routes import local_chat
    try:
        text = await local_chat([{"type": "image_url", "image_url": {"url": url}},
                                 {"type": "text", "text": "Describe this image for a film director: layout, people, "
                                  "action, setting, light, any text or labels, exactly as seen."}],
                                "You describe images precisely and briefly.", 700, 120)
    except Exception as e:  # the placeholder still says why the image is missing
        text = f"(no description: {e})"
    return ("[Image withheld: the hosted model's content filter rejected it (usually a false positive). "
            f"Local vision model's description: {text.strip()}]")


def _withhold(items: Any) -> Any:
    if isinstance(items, list):
        return [_withhold(i) for i in items]
    if isinstance(items, dict):
        if items.get("type") in ("input_image", "image_url", "image"):
            u = _image_url(items)
            if u and _sha(u) in _WITHHELD:
                return {"type": "input_text", "text": _WITHHELD[_sha(u)]}
            return items
        return {k: _withhold(v) for k, v in items.items()}
    return items


def _filtered(head: bytes) -> bool:
    return b"response.failed" in head and any(k in head for k in (b"content policy", b"content_filter",
                                                                    b"ResponsibleAIPolicyViolation"))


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
    if _WITHHELD and "input" in body:
        body["input"] = _withhold(body["input"])
    if not body.get("stream"):
        async with httpx.AsyncClient(timeout=900) as c:
            r = await c.post(url, json=body, headers=headers)
        return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    client = httpx.AsyncClient(timeout=httpx.Timeout(900, read=900))
    for attempt in range(RESENDS + 3):
        upstream_r = await client.send(client.build_request("POST", url, json=body, headers=headers), stream=True)
        head, chunks = b"", upstream_r.aiter_raw()
        if upstream_r.status_code < 400 and upstream == "azure":
            # A rejection arrives as response.failed before any output; look at the head of the stream first.
            async for chunk in chunks:
                head += chunk
                if b"response.output_item.added" in head:
                    break
                if b"response.failed" in head or b"event: error" in head:
                    async for rest in chunks:  # the reason comes in a later event; a failed stream is short
                        head += rest
                    break
        images = {_sha(u) for u in _image_urls(body.get("input"))}
        if not _filtered(head) or attempt == RESENDS + 2:
            if head and not _filtered(head) and not images <= _PASSED:
                _PASSED.update(images)
                _save_filter()
            break
        await upstream_r.aclose()
        if attempt < RESENDS:
            log.info("director model %s: content filter rejected the request; resending it", body.get("model"))
            continue
        new = _suspects(body["input"], wide=attempt > RESENDS)
        log.warning("director model %s: content filter rejected the request; withholding %d image(s) and retrying",
                    body.get("model"), len(new))
        for u in new:
            _WITHHELD[_sha(u)] = await _describe(u)
        _save_filter()
        body["input"] = _withhold(body["input"])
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
            if head:
                yield head
            async for chunk in chunks:
                yield chunk
        finally:
            await upstream_r.aclose()
            await client.aclose()

    return StreamingResponse(relay(), status_code=upstream_r.status_code,
                             media_type=upstream_r.headers.get("content-type", "text/event-stream"))
