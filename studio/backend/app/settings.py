"""Runtime settings changed from the UI (persisted in DATA_DIR/settings.json)."""
from __future__ import annotations

import copy
import json
import threading
from typing import Any

from . import config

EFFORTS = ("low", "medium", "high")
PROVIDER_LABEL = {"qwen": "This GPU", "gemini": "Google", "azure": "Azure"}

# model: "qwen" (local vLLM) or an id from config.REMOTE_MODELS.
# effort: how hard a hosted model reasons when a feature's thinking switch is on (Qwen has no levels).
# thinking: which LLM calls reason. The defaults are the behaviour before these settings: the
# Generate brief writer reasons (OpenH3-IR effort "max"); the planner and analysis answer directly.
# confidential: explicit content and reference media stay on this server. Studio planning splits
# into local redaction, a cloud plan of the sanitized scene, and local re-injection
# (cine/confidential.py). Generate briefs are written by the hosted model from a redacted compose
# ask (confidential_brief.py); reference analysis and roles run on the local model.
DEFAULTS: dict[str, Any] = {"llm": {"model": "qwen", "effort": "medium", "confidential": False,
                                    "thinking": {"generate": True, "planner": False, "analysis": False}}}
LOCAL_WHEN_CONFIDENTIAL = ("generate", "analysis")

_lock = threading.Lock()


def models() -> list[dict[str, Any]]:
    out = [{"id": "qwen", "label": "Qwen 3.8 27B (local)", "provider": "qwen", "group": PROVIDER_LABEL["qwen"],
            "available": True, "video": True, "efforts": None}]
    for m in config.REMOTE_MODELS:
        base, key = config.PROVIDERS[m["provider"]]
        out.append({"id": m["id"], "label": m["label"], "provider": m["provider"],
                    "group": PROVIDER_LABEL[m["provider"]], "available": bool(base and key),
                    "video": bool(m.get("video")), "efforts": m["efforts"]})
    return out


def _path():
    return config.DATA_DIR / "settings.json"


def _merge(out: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    llm = saved.get("llm") or {}
    if llm.get("model") in {m["id"] for m in models() if m["available"]}:
        out["llm"]["model"] = llm["model"]
    if llm.get("effort") in EFFORTS:
        out["llm"]["effort"] = llm["effort"]
    if isinstance(llm.get("confidential"), bool):
        out["llm"]["confidential"] = llm["confidential"]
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
            raise ValueError(f"no API key for {m['group']} in .env")
    if "effort" in llm and llm["effort"] not in EFFORTS:
        raise ValueError(f"effort must be one of {', '.join(EFFORTS)}")
    if "confidential" in llm and not isinstance(llm["confidential"], bool):
        raise ValueError("confidential is true or false")
    with _lock:
        cur = get()
        cur["llm"]["thinking"].update(thinking)
        for k in ("model", "effort", "confidential"):
            if k in llm:
                cur["llm"][k] = llm[k]
        tmp = _path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=1))
        tmp.replace(_path())
    return cur


def public() -> dict[str, Any]:
    return {**get(), "options": {"models": models(), "efforts": list(EFFORTS)}}


def confidential() -> bool:
    return bool(get()["llm"]["confidential"])


def thinking(use: str) -> bool:
    return bool(get()["llm"]["thinking"].get(use))


def remote(use: str) -> dict[str, Any] | None:
    """The selected hosted model as a call target for one feature, or None for the local model:
    {id, label, provider, base_url, key, effort (what this call sends), think, nothink, quirks...}."""
    s = get()["llm"]
    if s["confidential"] and use in LOCAL_WHEN_CONFIDENTIAL:
        return None
    return target(s["model"], use, s)


def target(model_id: str, use: str, s: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """A hosted model as a call target (see remote), or None when it is unknown or has no key."""
    s = s or get()["llm"]
    spec = next((m for m in config.REMOTE_MODELS if m["id"] == model_id), None)
    if spec is None:
        return None
    base, key = config.PROVIDERS[spec["provider"]]
    if not (base and key):
        return None
    think, nothink = spec["efforts"][s["effort"]], spec["efforts"]["off"]
    return {**spec, "base_url": base, "key": key, "think": think, "nothink": nothink,
            "effort": think if s["thinking"].get(use) else nothink}
