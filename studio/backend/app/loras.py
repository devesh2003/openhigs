"""Style LoRAs a render can apply: whatever ComfyUI lists under models/loras, minus the studio's own
(minimax_h3_*: the turbo, hyperflow and upscaler LoRAs the workflows already use)."""
from __future__ import annotations

import re
import time
from typing import Any

import httpx

from . import config

SYSTEM_PREFIX = "minimax_h3_"
STRENGTH_RANGE = (0.0, 2.0)
DEFAULT_STRENGTH = 1.0
_cache: tuple[float, list[dict[str, Any]]] | None = None
# What the author published for LoRAs installed here (shown under the picker).
NOTES = {
    "HMNSFW-Extreme-Realism.safetensors": (
        "Motion LoRA trained on H3's frames model (renders without references): strength 0.6-1.0, euler/beta, "
        "about 18-20 steps, long flowing prose. It changes explicit motion and realism; a plain scene changes "
        "little. Clips with references use the other model, where it applies weakly."),
}


def label(name: str) -> str:
    stem = re.sub(r"\.(safetensors|pt|ckpt|bin)$", "", name, flags=re.I)
    return re.sub(r"[_-]+", " ", stem).strip()


async def available() -> list[dict[str, Any]]:
    """[{id, label}] for every user LoRA ComfyUI can load (cached for 30 s)."""
    global _cache
    if config.MOCK:
        return [{"id": "Demo-Style.safetensors", "label": "Demo Style"}]
    if _cache and time.monotonic() - _cache[0] < 30:
        return _cache[1]
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"{config.COMFY_URL}/models/loras")
        names = r.json() if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError):
        names = _cache[1] if _cache else []
        return names
    out = [{"id": n, "label": label(n), **({"note": NOTES[n]} if n in NOTES else {})}
           for n in names if isinstance(n, str) and not n.startswith(SYSTEM_PREFIX)]
    _cache = (time.monotonic(), out)
    return out


async def check(name: str | None, strength: float | None) -> str | None:
    """An error message, or None when the LoRA can be used."""
    if not name:
        return None
    if name not in {lo["id"] for lo in await available()}:
        return f"LoRA '{name}' is not installed in ComfyUI's models/loras."
    lo, hi = STRENGTH_RANGE
    if strength is None or not lo <= float(strength) <= hi:
        return f"LoRA strength must be between {lo:g} and {hi:g}."
    return None
