"""The Responses API endpoint the Director's Codex talks to (provider `studio_llm`), for every model.

Codex keeps one provider per thread, so all Director models go through here and a run can change
model between turns (e.g. when one is rate limited). Per model the request is sent to its upstream:
  azure         GPT-6.1 Sol on Azure, as is
  azure_compat  Kimi / DeepSeek on Azure, without the fields they reject (`reasoning`, `text.verbosity`)
                and without image parts (they read text only; frames reach them as descriptions)
  local         the local Qwen on vLLM
  chatgpt       GPT on the signed-in ChatGPT plan (api.openai.com with the plan's OAuth token), within the
                plan's request rules, when the run's route (header x-director-route) is the ChatGPT plan.
                There is no fallback: when the plan is out of usage, refuses the account or fails, the turn
                fails and the run says why (agent_runner.plan_failed) until the user switches the route
Reasoning items another model wrote earlier in the thread are dropped from the history: a model can
only read back its own (encrypted) reasoning. Answers stream back unchanged. Images the hosted content
filter rejects are withheld for the rest of the run and replaced by a local description.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import agent_runner, chatgpt_auth, config, director_profile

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


# Azure takes at most 50 images per request and Codex resends every image of the thread, so long runs would
# fail every turn. Past MAX_IMAGES the oldest are replaced by a note, in steps of IMAGE_STEP so the request
# prefix (and the prompt cache) stays the same between steps.
MAX_IMAGES, KEEP_IMAGES, IMAGE_STEP = 45, 25, 20
OLD_IMAGE = ("[Earlier image omitted: the model accepts a limited number of images per request. Call the tool "
             "again if you need to see it.]")


def _cap_images(items: Any) -> Any:
    total = len(_image_urls(items))
    if total <= MAX_IMAGES:
        return items
    drop = ((total - KEEP_IMAGES) // IMAGE_STEP) * IMAGE_STEP
    seen = 0

    def walk(x: Any) -> Any:
        nonlocal seen
        if isinstance(x, list):
            return [walk(i) for i in x]
        if isinstance(x, dict):
            if x.get("type") in ("input_image", "image_url", "image") and _image_url(x):
                seen += 1
                return {"type": "input_text", "text": OLD_IMAGE} if seen <= drop else x
            return {k: walk(v) for k, v in x.items()}
        return x
    return walk(items)


# Rate limits (tokens per minute) are waited out here rather than failing the turn: Codex retries only briefly.
RATE_WAITS = 6
_RATE = re.compile(rb'rate limit|"code":\s*"(?:429|rate_limit_exceeded|too_many_requests)"', re.I)


def _retry_after(reason: bytes, header: str | None, waits: int) -> float:
    m = re.search(rb"retry after (\d+) second", reason, re.I)
    try:
        s = float(header) if header else float(m.group(1)) if m else 10.0 * 2 ** waits
    except ValueError:
        s = 10.0 * 2 ** waits
    return max(2.0, min(60.0, s))


_FILTER_REASON = re.compile(rb'content policy|ResponsibleAIPolicyViolation|"code":\s*"content_filter"')


def _filtered(head: bytes) -> bool:
    """A failed stream whose reason is the content filter (every response carries a `content_filters` field,
    and rate-limit or image-count failures must not count)."""
    return b"response.failed" in head and bool(_FILTER_REASON.search(head))


# Encrypted reasoning can only be read back by the deployment that wrote it: GPT on Azure cannot read what
# GPT on the ChatGPT plan wrote, nor the other way round. The relay remembers the reasoning the plan streams;
# every other encrypted reasoning item in a thread came from Azure.
_REASONING_FILE = config.DATA_DIR / "director_llm_reasoning.json"   # survives studio restarts
MAX_PLAN_REASONING = 20000


def _load_plan_reasoning() -> dict[str, float]:
    try:
        d = json.loads(_REASONING_FILE.read_text())
        return {str(k): float(v) for k, v in (d.get("chatgpt") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return {}


_PLAN_REASONING = _load_plan_reasoning()   # sha of encrypted reasoning the ChatGPT plan wrote -> when


def _save_plan_reasoning() -> None:
    keep = sorted(_PLAN_REASONING.items(), key=lambda kv: kv[1])[-MAX_PLAN_REASONING:]
    try:
        _REASONING_FILE.write_text(json.dumps({"chatgpt": dict(keep)}))
    except OSError as e:
        log.warning("could not save the reasoning ownership memory: %s", e)


def _reasoning_owner(encrypted: str) -> str:
    return "chatgpt" if _sha(encrypted) in _PLAN_REASONING else "azure"


def _own_reasoning(items: list[Any], upstream: str) -> list[Any]:
    """Keep reasoning items only where the current model can have written them: GPT's carry its
    encrypted content, tied to the upstream that wrote it; the other models get none back (theirs are
    not resent either)."""
    out = []
    for it in items:
        if isinstance(it, dict) and it.get("type") == "reasoning":
            enc = it.get("encrypted_content")
            if upstream not in ("azure", "chatgpt") or not enc or _reasoning_owner(enc) != upstream:
                continue
        out.append(it)
    return out


# ChatGPT plan usage takes the Responses API under the preview's rules
# (https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations).
PLAN_UNSUPPORTED = ("background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation",
                    "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier", "service_tier",
                    "temperature", "top_logprobs", "top_p", "truncation", "user", "previous_response_id")
PLAN_UNSUPPORTED_TOOLS = ("tool_search", "image_generation", "file_search", "code_interpreter", "computer_use",
                          "computer_use_preview", "mcp")


def _plan_body(body: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in body.items() if k not in PLAN_UNSUPPORTED}
    out.update(store=False, stream=True)
    items = out.get("input")
    if isinstance(items, str):
        items = [{"type": "message", "role": "user", "content": items}]
    if isinstance(items, list):
        out["input"] = _cap_images([{**i, "role": "developer"} if isinstance(i, dict) and i.get("role") == "system"
                                    else i for i in items])
    if isinstance(out.get("tools"), list):
        out["tools"] = [t for t in out["tools"] if not (isinstance(t, dict) and t.get("type") in PLAN_UNSUPPORTED_TOOLS)]
    return out


def prepare(body: dict[str, Any], route: str | None = None) -> tuple[str, dict[str, Any]]:
    """(upstream, request body) for one Codex request on the run's route."""
    try:
        spec = director_profile.model(body.get("model"))
    except ValueError:
        raise HTTPException(400, f"unknown Director model {body.get('model')!r}")
    try:
        upstream = director_profile.upstream(spec, route)
    except ValueError as e:
        raise HTTPException(400, str(e))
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
    if upstream == "chatgpt":
        out = _plan_body(out)
    return upstream, out


async def _target(upstream: str, force_refresh: bool = False) -> tuple[str, dict[str, str]]:
    """URL and auth for an upstream. The ChatGPT plan's token comes fresh from chatgpt_auth (raises
    chatgpt_auth.AuthError when there is none)."""
    if upstream == "local":
        headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
        return f"{config.LLM_BASE_URL}/responses", headers
    if upstream == "chatgpt":
        token = await chatgpt_auth.access_token(force_refresh=force_refresh)
        return f"{chatgpt_auth.API}/responses", {"Authorization": f"Bearer {token}"}
    return f"{config.AZURE_OPENAI_BASE_URL}/responses", {"Authorization": f"Bearer {config.AZURE_API_KEY}"}


@router.post("/responses")
async def responses(request: Request):
    _local(request)
    raw = await request.json()
    upstream, body = prepare(raw, request.headers.get(agent_runner.ROUTE_HEADER))
    if upstream != "chatgpt":
        return await _forward(upstream, body)
    run_id = request.headers.get(agent_runner.RUN_HEADER)
    if not raw.get("stream"):
        failure = PlanFailure("the ChatGPT plan takes streaming requests only", "not_streaming", 400)
    elif chatgpt_auth.plan_ready():
        got = await _plan(body, lambda f: _plan_failed(run_id, f, midstream=True))
        if not isinstance(got, PlanFailure):
            return got
        failure = got
    else:
        s = chatgpt_auth.status()
        failure = PlanFailure((s["paused"] or {}).get("reason") or s["needsSignIn"] or "not signed in with ChatGPT",
                              (s["paused"] or {}).get("code") or "unavailable", 403)
    _plan_failed(run_id, failure)
    return JSONResponse({"error": {"message": plan_message(failure.reason), "type": "chatgpt_plan",
                                   "code": failure.code}}, status_code=failure.status)


def plan_message(reason: str) -> str:
    return (f"The ChatGPT plan stopped this turn: {reason}. Switch the run's route to Azure, or resume the plan in "
            "LLM settings once its limit resets, then send a message to continue.")


# ---------------------------------------------------------------- ChatGPT plan

_PLAN_CODE = re.compile(rb"\b(subscription_sharing_[a-z_]+|chatpass_v2_[a-z_]+)")
_PARAM = re.compile(rb'"param"\s*:\s*"([^"]*)"')
# Failures after which the plan is not tried again until the user resumes it (or signs in again).
PLAN_PAUSE = {
    "subscription_sharing_usage_limit_exceeded": "ChatGPT plan usage limit reached",
    "subscription_sharing_user_not_eligible": "ChatGPT plan usage is not available for this account",
    "subscription_sharing_invalid_user": "ChatGPT did not accept the sign-in; sign in again",
    "subscription_sharing_route_not_supported": "ChatGPT plan usage does not take this request route",
    "chatpass_v2_scope_not_authorized": "the ChatGPT sign-in does not authorize Director requests",
    "chatpass_v2_invalid_authorization_context": "the ChatGPT sign-in does not authorize Director requests",
}
PLAN_TRANSIENT = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"}
PLAN_BACKOFF_S = (2.0, 6.0)


@dataclass
class PlanFailure:
    """Why a request on the ChatGPT plan route failed; `status` is what Codex is answered with."""
    reason: str
    code: str = ""
    status: int = 502
    pause: bool = False


def _plan_failure(status: int, head: bytes) -> PlanFailure:
    m = _PLAN_CODE.search(head)
    code = m.group(1).decode() if m else ""
    detail = head.decode(errors="replace").strip()[:300]
    # A failure inside a 200 stream is answered as an error status, so Codex fails the turn.
    status = status if status >= 400 else 429 if code == "subscription_sharing_usage_limit_exceeded" else 502
    if code in PLAN_PAUSE:
        return PlanFailure(PLAN_PAUSE[code], code, status, pause=True)
    if not code and status in (401, 403):
        return PlanFailure(f"the ChatGPT plan refused the request (HTTP {status})", f"http_{status}", status, pause=True)
    if code == "subscription_sharing_unsupported_capability":
        p = _PARAM.search(head)
        param = p.group(1).decode() if p else ""
        log.error("ChatGPT plan rejected part of a Director request (%s); director_llm._plan_body must drop it: %s",
                  param or "no param", detail)
        return PlanFailure(f"the ChatGPT plan does not support {param or 'part of this request'}", code, 400)
    log.warning("ChatGPT plan request failed: HTTP %s %s", status, detail)
    return PlanFailure(f"the ChatGPT plan request failed (HTTP {status}{', ' + code if code else ''})",
                       code or f"http_{status}", status)


class _PlanTap:
    """Watches a relayed plan stream: remembers the encrypted reasoning it carries (so it goes back to
    the plan only) and a usage failure that arrives after output has started."""

    def __init__(self, on_fail) -> None:
        self.buf, self.new, self.failed, self.on_fail = b"", [], None, on_fail

    def feed(self, chunk: bytes) -> None:
        *events, self.buf = (self.buf + chunk.replace(b"\r\n", b"\n")).split(b"\n\n")
        for ev in events:
            if b"response.failed" in ev or b"event: error" in ev:
                self.failed = (self.failed or b"") + ev
            if b"encrypted_content" not in ev:
                continue
            for line in ev.split(b"\n"):
                if not line.startswith(b"data:"):
                    continue
                try:
                    item = (json.loads(line[5:]) or {}).get("item")
                except (ValueError, AttributeError):
                    continue
                if isinstance(item, dict) and item.get("type") == "reasoning" and item.get("encrypted_content"):
                    self.new.append(_sha(item["encrypted_content"]))

    def close(self) -> None:
        if self.new:
            now = time.time()
            _PLAN_REASONING.update({s: now for s in self.new})
            _save_plan_reasoning()
        if self.failed is not None:
            failure = _plan_failure(200, self.failed)
            failure.reason += " during a reply"
            self.on_fail(failure)


async def _plan(body: dict[str, Any], on_fail) -> StreamingResponse | PlanFailure:
    """Send a request on the ChatGPT plan: the stream when it starts well, else why it failed.
    A 401 gets one token refresh; temporary unavailability a short backoff."""
    client = httpx.AsyncClient(timeout=httpx.Timeout(900, read=900))
    force = False
    busy = 0
    while True:
        try:
            url, headers = await _target("chatgpt", force_refresh=force)
        except chatgpt_auth.AuthError as e:
            await client.aclose()
            return PlanFailure(str(e), "sign_in", 401 if e.signin else 503)
        try:
            r = await client.send(client.build_request("POST", url, json=body,
                                                       headers={**headers, "Content-Type": "application/json"}),
                                  stream=True)
        except httpx.HTTPError as e:
            await client.aclose()
            return PlanFailure(f"the ChatGPT plan is unreachable ({e.__class__.__name__})", "unreachable", 503)
        chunks = r.aiter_raw()
        try:
            if r.status_code < 400:
                head = await _read_head(chunks)
                if not _failed(head):
                    return _relay(r, client, head, chunks, _PlanTap(on_fail))
            else:
                head = await r.aread()
        except httpx.HTTPError as e:
            await r.aclose()
            await client.aclose()
            return PlanFailure(f"the ChatGPT plan dropped the connection ({e.__class__.__name__})", "unreachable", 503)
        await r.aclose()
        code = m.group(1).decode() if (m := _PLAN_CODE.search(head)) else ""
        if r.status_code == 401 and not force and code in ("", "subscription_sharing_invalid_user"):
            force = True
            continue
        if (code in PLAN_TRANSIENT or (r.status_code == 503 and not code)) and busy < len(PLAN_BACKOFF_S):
            log.info("ChatGPT plan busy (%s); retrying in %.0f s", code or "HTTP 503", PLAN_BACKOFF_S[busy])
            await asyncio.sleep(PLAN_BACKOFF_S[busy])
            busy += 1
            continue
        await client.aclose()
        return _plan_failure(r.status_code, head)


def _plan_failed(run_id: str | None, failure: PlanFailure, midstream: bool = False) -> None:
    """The plan route has no fallback: the turn fails, and its run says why and what to do."""
    if failure.pause:
        chatgpt_auth.pause(failure.reason, failure.code)
    log.warning("director on the ChatGPT plan: %s%s; the turn fails%s", failure.reason,
                f" ({failure.code})" if failure.code and failure.code not in failure.reason else "",
                " mid-reply" if midstream else "")
    runner = agent_runner._runner
    if run_id and runner is not None:
        runner.plan_failed(run_id, plan_message(failure.reason))


# ---------------------------------------------------------------- Azure, Azure compat, local

def _failed(head: bytes) -> bool:
    return b"response.failed" in head or b"event: error" in head


async def _read_head(chunks) -> bytes:
    """The stream up to its first output item. A rejection arrives as response.failed before any output,
    and its reason in a later event, so a failed (short) stream is read to its end."""
    head = b""
    async for chunk in chunks:
        head += chunk
        if b"response.output_item.added" in head:
            break
        if _failed(head):
            async for rest in chunks:
                head += rest
            break
    return head


def _relay(upstream_r: httpx.Response, client: httpx.AsyncClient, head: bytes, chunks, tap: _PlanTap | None = None):
    async def relay():
        try:
            if head:
                if tap:
                    tap.feed(head)
                yield head
            async for chunk in chunks:
                if tap:
                    tap.feed(chunk)
                yield chunk
        except httpx.HTTPError as e:  # the client sees a truncated stream and retries the turn
            log.warning("director model stream dropped mid-reply: %s %s", e.__class__.__name__, e)
        finally:
            await upstream_r.aclose()
            await client.aclose()
            if tap:
                tap.close()

    return StreamingResponse(relay(), status_code=upstream_r.status_code,
                             media_type=upstream_r.headers.get("content-type", "text/event-stream"))


async def _forward(upstream: str, body: dict[str, Any]):
    """`_send`, with a dropped or refused upstream connection answered as a 502 Codex retries
    rather than an unhandled 500."""
    try:
        return await _send(upstream, body)
    except httpx.HTTPError as e:
        log.warning("director model %s: upstream %s failed: %s %s", body.get("model"), upstream,
                    e.__class__.__name__, e)
        return JSONResponse({"error": {"message": f"The {upstream} model endpoint dropped the connection "
                                                  f"({e.__class__.__name__}); retry.", "type": "upstream_error"}},
                            status_code=502)


async def _send(upstream: str, body: dict[str, Any]):
    url, headers = await _target(upstream)
    headers = {**headers, "Content-Type": "application/json"}
    if upstream == "azure" and "input" in body:
        body["input"] = _cap_images(_withhold(body["input"]) if _WITHHELD else body["input"])
    if not body.get("stream"):
        async with httpx.AsyncClient(timeout=900) as c:
            r = await c.post(url, json=body, headers=headers)
        return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    client = httpx.AsyncClient(timeout=httpx.Timeout(900, read=900))
    tries = waits = 0
    while True:
        try:
            upstream_r = await client.send(client.build_request("POST", url, json=body, headers=headers), stream=True)
            head, chunks = b"", upstream_r.aiter_raw()
            if upstream_r.status_code < 400 and upstream == "azure":
                head = await _read_head(chunks)
        except httpx.HTTPError:
            await client.aclose()
            raise
        if upstream == "azure" and waits < RATE_WAITS and (
                upstream_r.status_code == 429 or (b"response.failed" in head and _RATE.search(head))):
            reason = head or await upstream_r.aread()
            await upstream_r.aclose()
            delay = _retry_after(reason, upstream_r.headers.get("retry-after"), waits)
            waits += 1
            log.info("director model %s: rate limited; waiting %.0f s (%d/%d)", body.get("model"), delay, waits, RATE_WAITS)
            await asyncio.sleep(delay)
            continue
        images = {_sha(u) for u in _image_urls(body.get("input"))}
        if not _filtered(head) or tries == RESENDS + 2:
            if head and not _filtered(head) and not images <= _PASSED:
                _PASSED.update(images)
                _save_filter()
            break
        await upstream_r.aclose()
        tries += 1
        if tries <= RESENDS:
            log.info("director model %s: content filter rejected the request; resending it", body.get("model"))
            continue
        new = _suspects(body["input"], wide=tries > RESENDS + 1)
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
    return _relay(upstream_r, client, head, chunks)
