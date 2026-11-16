"""Runtime settings changed from the UI (persisted in DATA_DIR/settings.json)."""
from __future__ import annotations

import copy
import json
import threading
from typing import Any

from . import config

# Which LLM calls run with Qwen's thinking on. The defaults are the behaviour before this setting:
# the Generate brief writer reasons (OpenH3-IR effort "max"); the studio planner and reference
# analysis answer directly.
DEFAULTS: dict[str, Any] = {"llm": {"thinking": {"generate": True, "planner": False, "analysis": False}}}

_lock = threading.Lock()


def _path():
    return config.DATA_DIR / "settings.json"


def get() -> dict[str, Any]:
    out = copy.deepcopy(DEFAULTS)
    try:
        saved = json.loads(_path().read_text())
    except (OSError, ValueError):
        return out
    for k, v in ((saved.get("llm") or {}).get("thinking") or {}).items():
        if k in out["llm"]["thinking"] and isinstance(v, bool):
            out["llm"]["thinking"][k] = v
    return out


def update(patch: dict[str, Any]) -> dict[str, Any]:
    thinking = (patch.get("llm") or {}).get("thinking") or {}
    unknown = [k for k in thinking if k not in DEFAULTS["llm"]["thinking"]]
    if unknown:
        raise ValueError(f"unknown thinking setting(s): {', '.join(unknown)}")
    if any(not isinstance(v, bool) for v in thinking.values()):
        raise ValueError("thinking settings are true or false")
    with _lock:
        cur = get()
        cur["llm"]["thinking"].update(thinking)
        tmp = _path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=1))
        tmp.replace(_path())
    return cur


def thinking(use: str) -> bool:
    return bool(get()["llm"]["thinking"].get(use))
