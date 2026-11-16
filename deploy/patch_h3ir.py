#!/usr/bin/env python3
"""Teach an installed open-h3-ir (0.4.x) backend to talk to Google Gemini's OpenAI-compatible API.

    python deploy/patch_h3ir.py <site-packages>/h3ir/backend.py [...]

Idempotent; run by setup.sh after every install. The studio selects Gemini by handing the
OpenH3-IR Setup node `https://generativelanguage.googleapis.com/v1beta/openai#effort=<level>`.
The patched backend then:
  * drops the URL fragment from every request and reads the reasoning level from it;
  * sends `reasoning_effort` instead of vLLM's `chat_template_kwargs` (Gemini rejects unknown
    fields), and allows json_schema with reasoning on (Gemini applies both);
  * retries 429/5xx answers, then falls back to the local model in H3IR_LLM_URL / _MODEL / _KEY
    (set by deploy/comfyui-start.sh from .env) so a busy free tier never fails a render.
"""
from __future__ import annotations

import sys
from pathlib import Path

MARK = "# openhigs: gemini patch v1"

EDITS = [
    (
        '        return self.cfg.base_url.rstrip("/")\n',
        '        return self.cfg.base_url.split("#", 1)[0].rstrip("/")\n\n'
        f'    {MARK}\n'
        '    def _gemini(self) -> bool:\n'
        '        return "generativelanguage.googleapis.com" in self.cfg.base_url\n\n'
        '    def _effort(self) -> str:\n'
        '        frag = self.cfg.base_url.partition("#")[2]\n'
        '        opts = dict(p.split("=", 1) for p in frag.split("&") if "=" in p)\n'
        '        return opts.get("effort") if opts.get("effort") in ("low", "medium", "high") else "medium"\n\n'
        '    def _local_fallback(self, messages, kw):\n'
        '        from .config import LLMConfig\n'
        '        url = os.environ.get("H3IR_LLM_URL", "").strip()\n'
        '        if not url or "generativelanguage.googleapis.com" in url:\n'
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
        '        if response_format is not None and thinking and not self._gemini():\n'
        '            raise BackendError(',
    ),
    (
        '        if not thinking:\n'
        '            # The ONLY spelling that works. {"thinking": False} is silently ignored.\n'
        '            body["chat_template_kwargs"] = {"enable_thinking": False}\n',
        '        if self._gemini():\n'
        '            body["reasoning_effort"] = self._effort() if thinking else "low"\n'
        '            retries = max(retries, 3)\n'
        '        elif not thinking:\n'
        '            # The ONLY spelling that works. {"thinking": False} is silently ignored.\n'
        '            body["chat_template_kwargs"] = {"enable_thinking": False}\n',
    ),
    (
        '            except (TruncatedResponse, httpx.HTTPError) as e:\n'
        '                last = e\n',
        '            except EndpointRefused as e:\n'
        '                last = e\n'
        '                if self._gemini() and e.status in (429, 500, 502, 503, 504) and attempt < retries:\n'
        '                    time.sleep(3.0 * (attempt + 1))\n'
        '                    continue\n'
        '                break\n'
        '            except (TruncatedResponse, httpx.HTTPError) as e:\n'
        '                last = e\n',
    ),
    (
        '        # Re-raise the original so callers can still see WHY it failed.',
        '        if self._gemini():\n'
        '            log.warning("gemini failed (%s); falling back to the local model", last)\n'
        '            reply = self._local_fallback(messages, dict(thinking=thinking, max_tokens=max_tokens,\n'
        '                                                        temperature=temperature, seed=seed,\n'
        '                                                        response_format=response_format, stop=stop))\n'
        '            if reply is not None:\n'
        '                return reply\n'
        '        # Re-raise the original so callers can still see WHY it failed.',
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
    src = path.read_text()
    if MARK in src:
        return "already patched"
    for old, new in EDITS:
        if src.count(old) != 1:
            raise SystemExit(f"{path}: expected exactly one match for {old[:60]!r}; open-h3-ir changed, update this patch")
        src = src.replace(old, new)
    path.write_text(src + TAIL)
    return "patched"


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        print(f"{arg}: {patch(Path(arg))}")
