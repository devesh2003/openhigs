"""Runtime settings changed from the UI (persisted in DATA_DIR/settings.json)."""
from __future__ import annotations

import copy
import json
import threading
from typing import Any

from . import config

EFFORTS = ("low", "medium", "high")

# model: "qwen" (local vLLM) or a Gemini id from config.GEMINI_MODELS.
# effort: how hard Gemini reasons when a feature's thinking switch is on (Qwen has no levels).
# thinking: which LLM calls reason. The defaults are the behaviour before these settings: the
# Generate brief writer reasons (OpenH3-IR effort "max"); the planner and analysis answer directly.
DEFAULTS: dict[str, Any] = {"llm": {"model": "qwen", "effort": "medium",
                                    "thinking": {"generate": True, "planner": False, "analysis": False}}}

_lock = threading.Lock()


def models() -> list[dict[str, Any]]:
    out = [{"id": "qwen", "label": "Qwen 3.8 27B (local)", "provider": "qwen", "available": True}]
    out += [{"id": mid, "label": label, "provider": "gemini", "available": bool(config.GEMINI_API_KEY)}
            for mid, label in config.GEMINI_MODELS]
    return out


def _path():
    return config.DATA_DIR / "settings.json"


def _merge(out: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    llm = saved.get("llm") or {}
    if llm.get("model") in {m["id"] for m in models()}:
        out["llm"]["model"] = llm["model"]
    if llm.get("effort") in EFFORTS:
        out["llm"]["effort"] = llm["effort"]
    for k, v in (llm.get("thinking") or {}).items():
        if k in out["llm"]["thinking"] and isinstance(v, bool):
            out["llm"]["thinking"][k] = v
    return out


def get() -> dict[str, Any]:
    try:
        saved = json.loads(_path().read_text())
    except (OSError, ValueError):
        saved = {}
    return _merge(copy.deepcopy(DEFAULTS), saved)


def update(patch: dict[str, Any]) -> dict[str, Any]:
    llm = patch.get("llm") or {}
    thinking = llm.get("thinking") or {}
    unknown = [k for k in thinking if k not in DEFAULTS["llm"]["thinking"]]
    if unknown:
        raise ValueError(f"unknown thinking setting(s): {', '.join(unknown)}")
    if any(not isinstance(v, bool) for v in thinking.values()):
        raise ValueError("thinking settings are true or false")
    if "model" in llm:
        m = next((m for m in models() if m["id"] == llm["model"]), None)
        if m is None:
            raise ValueError(f"unknown model {llm['model']!r}")
        if not m["available"]:
            raise ValueError("GEMINI_API_KEY is not set in .env")
    if "effort" in llm and llm["effort"] not in EFFORTS:
        raise ValueError(f"effort must be one of {', '.join(EFFORTS)}")
    with _lock:
        cur = get()
        cur["llm"]["thinking"].update(thinking)
        for k in ("model", "effort"):
            if k in llm:
                cur["llm"][k] = llm[k]
        tmp = _path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=1))
        tmp.replace(_path())
    return cur


def public() -> dict[str, Any]:
    return {**get(), "options": {"models": models(), "efforts": list(EFFORTS)}}


def thinking(use: str) -> bool:
    return bool(get()["llm"]["thinking"].get(use))


def gemini_model() -> str | None:
    """The selected Gemini id, or None when the local model is selected or no key is set."""
    m = get()["llm"]["model"]
    return m if m != "qwen" and config.GEMINI_API_KEY else None


def gemini_effort(use: str) -> str:
    """reasoning_effort for a Gemini call: the chosen level when the feature thinks, else "low"
    (Gemini 3 Flash rejects "minimal" and has no fully-off level)."""
    s = get()["llm"]
    return s["effort"] if s["thinking"].get(use) else "low"
