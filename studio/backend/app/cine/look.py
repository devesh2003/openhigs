"""Look library (workflows/look.json + the director profiles in styles.json) and its phrase templates."""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from .. import config

LOOK_FILE = config.BACKEND_DIR / "workflows" / "look.json"
STYLES_FILE = config.STYLES_FILE

# Nearest-name table for custom hex swatches (positive colour words H3 understands).
NAMED_COLORS = {
    "black": (17, 17, 17), "charcoal": (54, 57, 60), "grey": (128, 128, 128), "silver": (192, 192, 192),
    "white": (245, 245, 245), "ivory": (255, 248, 230), "cream": (240, 228, 196), "beige": (214, 196, 160),
    "tan": (196, 160, 112), "brown": (110, 70, 40), "chocolate": (70, 40, 25), "rust": (170, 70, 30),
    "orange": (240, 130, 40), "amber": (230, 160, 30), "gold": (212, 165, 55), "yellow": (240, 220, 60),
    "olive": (110, 110, 46), "lime green": (150, 210, 60), "green": (40, 140, 60), "emerald": (15, 110, 75),
    "forest green": (30, 80, 40), "mint": (170, 230, 200), "teal": (30, 115, 120), "turquoise": (60, 200, 200),
    "cyan": (40, 220, 255), "sky blue": (130, 190, 235), "blue": (40, 90, 200), "navy": (20, 35, 80),
    "cobalt": (0, 70, 170), "indigo": (75, 40, 130), "violet": (130, 70, 180), "purple": (110, 40, 130),
    "lavender": (190, 170, 225), "magenta": (230, 40, 170), "pink": (245, 160, 190), "rose": (220, 100, 130),
    "red": (210, 40, 45), "crimson": (160, 25, 40), "burgundy": (100, 20, 35), "coral": (250, 125, 95),
    "peach": (250, 195, 160),
}


@lru_cache(maxsize=1)
def library() -> dict[str, list[dict[str, Any]]]:
    data = json.loads(LOOK_FILE.read_text(encoding="utf-8"))
    try:
        styles = json.loads(STYLES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        styles = []
    data["director"] = [{"id": s["id"], "label": s["label"], "description": s.get("description", ""),
                         "notes": s.get("notes", "")} for s in styles]
    return data


def option(field: str, oid: Any) -> dict[str, Any] | None:
    if not oid or oid in ("auto", "none"):
        return None
    return next((o for o in library().get(field, []) if o["id"] == oid), None)


def option_ids(field: str) -> list[str]:
    return [o["id"] for o in library().get(field, [])]


def public_options() -> dict[str, list[dict[str, Any]]]:
    """Everything the UI needs, without the planner-only notes."""
    out = {}
    for field, opts in library().items():
        out[field] = [{k: v for k, v in o.items() if k != "notes"} for o in opts]
    return out


def hex_name(hex_code: str) -> str | None:
    h = (hex_code or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    try:
        rgb = tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, IndexError):
        return None
    return min(NAMED_COLORS, key=lambda n: sum((a - b) ** 2 for a, b in zip(NAMED_COLORS[n], rgb)))


def palette_phrase(look: dict[str, Any]) -> str:
    hexes = [n for n in (hex_name(x) for x in (look.get("paletteHex") or [])[:4]) if n]
    if hexes:
        uniq = list(dict.fromkeys(hexes))
        names = uniq[0] if len(uniq) == 1 else ", ".join(uniq[:-1]) + " and " + uniq[-1]
        return f"{names} colour palette"
    opt = option("palette", look.get("palette"))
    return opt["style"] if opt else ""


def focal_phrase(mm: Any) -> str:
    try:
        mm = int(mm)
    except (TypeError, ValueError):
        return ""
    if mm <= 0:
        return ""
    if mm <= 24:
        return f"{mm}mm wide-angle perspective"
    if mm <= 60:
        return f"{mm}mm natural perspective"
    return f"{mm}mm compressed telephoto perspective"


def style_phrase(look: dict[str, Any]) -> str:
    """Comma-form medium + look for h3ir's style line ("The target video is in X style with ...")."""
    medium = "live-action cinematic"
    items: list[str] = []
    for field in ("genre", "era", "cameraBody", "lens", "lighting"):
        opt = option(field, look.get(field))
        if opt and opt.get("style"):
            items.append(opt["style"])
    pal = palette_phrase(look)
    if pal:
        items.append(pal)
    return ", ".join([medium, *items])


def director_notes(look: dict[str, Any]) -> str:
    opt = option("director", look.get("director"))
    return opt["notes"] if opt else ""


def tempo(look: dict[str, Any]) -> dict[str, Any] | None:
    return option("tempo", look.get("tempo"))


def framing_phrase(fid: Any) -> str:
    opt = option("framing", fid)
    return opt["phrase"] if opt else ""


def movement(mid: Any) -> dict[str, Any] | None:
    return option("movement", mid)


def aperture_phrase(aid: Any) -> str:
    opt = option("aperture", aid)
    return opt["shot"] if opt else ""


def performance_phrase(emotion: Any, intensity: Any, subject_text: str) -> str:
    opt = option("emotion", emotion)
    if not opt:
        return ""
    try:
        level = max(1, min(3, int(intensity or 2)))
    except (TypeError, ValueError):
        level = 2
    return opt["levels"][level - 1].replace("{s}", subject_text)
