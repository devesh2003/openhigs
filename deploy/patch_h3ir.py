#!/usr/bin/env python3
"""Teach an installed open-h3-ir (0.4.x) backend to talk to hosted OpenAI-compatible models
(Gemini, Azure AI Foundry) chosen from the studio's LLM card.

    python deploy/patch_h3ir.py <site-packages>/h3ir/backend.py [...]

Idempotent; run by setup.sh and scripts/deploy-live.sh. Keeps the pristine file beside it
(backend.py.h3ir-orig) so a newer patch version re-applies from the original.

The studio hands the OpenH3-IR Setup node `<base url>#think=<effort>&nothink=<effort>[&mct=1]
[&notemp=1][&nostop=1]`. With such a fragment the patched backend:
  * strips the fragment from every request;
  * sends `reasoning_effort` (think/nothink) instead of vLLM's `chat_template_kwargs`, which hosted
    endpoints reject, and allows json_schema with reasoning on (hosted models apply both);
  * renames max_tokens to max_completion_tokens (mct) and drops temperature (notemp) / stop (nostop)
    for models that refuse them;
  * retries 429/5xx answers, then falls back to the local model in H3IR_LLM_URL / _MODEL / _KEY
    (set by deploy/comfyui-start.sh from .env) so a busy endpoint never fails a render.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

MARK = "# openhigs: hosted-model patch v2"
OLD_MARKS = ("# openhigs: gemini patch v1",)

EDITS = [
    (
        '        return self.cfg.base_url.rstrip("/")\n',
        '        return self.cfg.base_url.split("#", 1)[0].rstrip("/")\n\n'
        f'    {MARK}\n'
        '    def _hosted(self) -> dict:\n'
        '        frag = self.cfg.base_url.partition("#")[2]\n'
        '        opts = dict(p.split("=", 1) for p in frag.split("&") if "=" in p)\n'
        '        return opts if "think" in opts else {}\n\n'
        '    def _wire(self, body):\n'
        '        opts = self._hosted()\n'
        '        if not opts:\n'
        '            return body\n'
        '        out = dict(body)\n'
        '        thinking = "chat_template_kwargs" not in out\n'
        '        out.pop("chat_template_kwargs", None)\n'
        '        effort = opts.get("think") if thinking else opts.get("nothink")\n'
        '        if effort:\n'
        '            out["reasoning_effort"] = effort\n'
        '        if opts.get("mct") and "max_tokens" in out:\n'
        '            out["max_completion_tokens"] = out.pop("max_tokens")\n'
        '        if opts.get("notemp"):\n'
        '            out.pop("temperature", None)\n'
        '        if opts.get("nostop"):\n'
        '            out.pop("stop", None)\n'
        '        return out\n\n'
        '    def _local_fallback(self, messages, kw):\n'
        '        from .config import LLMConfig\n'
        '        url = os.environ.get("H3IR_LLM_URL", "").strip()\n'
        '        if not url or "#" in url:\n'
        '            return None\n'
        '        cfg = LLMConfig(base_url=url, model=os.environ.get("H3IR_LLM_MODEL", "").strip(),\n'
        '                        api_key=os.environ.get("H3IR_LLM_KEY", "not-needed"), timeout_s=self.cfg.timeout_s)\n'
        '        if kw.get("response_format") is not None:\n'
        '            kw["thinking"] = False\n'
        '        local = Backend(_FallbackConfig(cfg))\n'
        '        try:\n'
        '            return local.chat(messages, **kw)\n'
        '        finally:\n'
        '            local.close()\n',
    ),
    (
        '        if response_format is not None and thinking:\n'
        '            raise BackendError(',
        '        if response_format is not None and thinking and not self._hosted():\n'
        '            raise BackendError(',
    ),
    (
        '            body["chat_template_kwargs"] = {"enable_thinking": False}\n\n'
        '        last: Exception | None = None\n',
        '            body["chat_template_kwargs"] = {"enable_thinking": False}\n'
        '        if self._hosted():\n'
        '            retries = max(retries, 3)\n\n'
        '        last: Exception | None = None\n',
    ),
    (
        '            except (TruncatedResponse, httpx.HTTPError) as e:\n'
        '                last = e\n',
        '            except EndpointRefused as e:\n'
        '                last = e\n'
        '                if self._hosted() and e.status in (429, 500, 502, 503, 504) and attempt < retries:\n'
        '                    time.sleep(3.0 * (attempt + 1))\n'
        '                    continue\n'
        '                break\n'
        '            except (TruncatedResponse, httpx.HTTPError) as e:\n'
        '                last = e\n',
    ),
    (
        '        # Re-raise the original so callers can still see WHY it failed.',
        '        if self._hosted():\n'
        '            log.warning("hosted model failed (%s); falling back to the local model", last)\n'
        '            reply = self._local_fallback(messages, dict(thinking=thinking, max_tokens=max_tokens,\n'
        '                                                        temperature=temperature, seed=seed,\n'
        '                                                        response_format=response_format, stop=stop))\n'
        '            if reply is not None:\n'
        '                return reply\n'
        '        # Re-raise the original so callers can still see WHY it failed.',
    ),
    (
        '        r = self._http().post(f"{self.base_url()}/chat/completions", json=body,\n',
        '        r = self._http().post(f"{self.base_url()}/chat/completions", json=self._wire(body),\n',
    ),
]

TAIL = f'''

{MARK}
class _FallbackConfig:
    """Just enough of a Config for Backend(cfg) to read `.llm`."""

    def __init__(self, llm):
        self.llm = llm
'''


def patch(path: Path) -> str:
    orig = path.with_name(path.name + ".h3ir-orig")
    src = path.read_text()
    if MARK in src:
        return "already patched"
    if any(m in src for m in OLD_MARKS):
        if not orig.exists():
            raise SystemExit(f"{path}: an older patch is applied and there is no pristine copy; reinstall "
                             "open-h3-ir (uv pip install --reinstall --no-deps open-h3-ir==0.4.1) and rerun")
        src = orig.read_text()
    elif not orig.exists():
        orig.write_text(src)  # a new file, not a link into the cache
    for old, new in EDITS:
        if src.count(old) != 1:
            raise SystemExit(f"{path}: expected exactly one match for {old[:60]!r}; open-h3-ir changed, update this patch")
        src = src.replace(old, new)
    # uv installs packages as hard links into its cache, so writing in place would patch the cache and
    # every other venv too. A new file swapped in patches only this one.
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(src + TAIL)
    os.replace(tmp, path)
    return "patched"


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        print(f"{arg}: {patch(Path(arg))}")
