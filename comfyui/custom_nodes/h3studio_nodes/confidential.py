"""Confidential Generate briefs: OpenH3-IR's compose call goes to the studio, everything else stays here.

The studio marks a confidential compile by handing the Setup node the local model's URL with a
`#confidential=<studio endpoint>` fragment. For such a compile, compose_brief's single chat call
(the compose system prompt plus a text ask) is posted to that endpoint, which redacts it, has the
hosted model write the brief and writes the private details back (studio/backend/app/
confidential_brief.py). Pictures attached to the ask are never forwarded. Analysis, mode inference
and correction rounds keep using the local model, and so does compose when the studio returns no
brief.
"""
from __future__ import annotations

import logging
import os
import time

log = logging.getLogger("h3studio.confidential")


def _endpoint(backend) -> str:
    base = str(getattr(getattr(backend, "cfg", None), "base_url", "") or "")
    frag = base.partition("#")[2]
    opts = dict(p.split("=", 1) for p in frag.split("&") if "=" in p)
    return opts.get("confidential", "")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")


class _StudioCompose:
    """The caller's Backend, except that chat() asks the studio first."""

    def __init__(self, backend, endpoint: str):
        self._backend = backend
        self._endpoint = endpoint

    def __getattr__(self, name):
        return getattr(self._backend, name)

    def chat(self, messages, **kw):
        import httpx
        from h3ir.backend import Reply

        system = next((_text(m["content"]) for m in messages if m.get("role") == "system"), "")
        ask = next((_text(m["content"]) for m in messages if m.get("role") == "user"), "")
        key = getattr(self._backend.cfg, "api_key", "") or os.environ.get("H3IR_LLM_KEY", "")
        t0 = time.time()
        try:
            r = httpx.post(self._endpoint, json={"system": system, "ask": ask,
                                                 "max_tokens": int(kw.get("max_tokens") or 20000)},
                           headers={"Authorization": f"Bearer {key}"}, timeout=1800.0)
            r.raise_for_status()
            data = r.json()
        except Exception as e:  # any failure leaves the local compose, as before confidential briefs
            print(f"[H3 Studio] confidential brief: the studio did not answer ({e}); composing locally")
            return self._backend.chat(messages, **kw)
        text = data.get("text")
        record = data.get("record") or {}
        if not text:
            print("[H3 Studio] confidential brief: no hosted brief; composing locally")
            return self._backend.chat(messages, **kw)
        print(f"[H3 Studio] confidential brief: written by {record.get('model')} at level {record.get('level')} "
              f"with {record.get('tokens')} withheld detail(s)")
        return Reply(content=text, reasoning="", prompt_tokens=0, completion_tokens=0, finish_reason="stop",
                     wall_s=round(time.time() - t0, 2), model=str(record.get("model") or ""))


def install() -> None:
    try:
        import h3ir.compile as compile_mod
    except Exception as e:
        log.info("open-h3-ir is not importable (%s); confidential briefs are off", e)
        return
    original = compile_mod.compose_brief
    if getattr(original, "_h3studio_confidential", False):
        return

    def compose_brief(backend, *args, **kwargs):
        endpoint = _endpoint(backend)
        return original(_StudioCompose(backend, endpoint) if endpoint else backend, *args, **kwargs)

    compose_brief._h3studio_confidential = True
    compile_mod.compose_brief = compose_brief
