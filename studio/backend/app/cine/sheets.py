"""Reference sheets: several angles of one subject packed into one image, so they cost one slot.

Panels sit on a neutral grey backdrop with no drawn labels, because text on a reference can end up
rendered into the video."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .. import config

PANEL = 768
GAP = 16
BACKDROP = (128, 128, 128)


def _layout(n: int) -> tuple[int, int]:
    return {1: (1, 1), 2: (2, 1), 3: (3, 1)}.get(n, (2, 2))


def build_sheet(paths: list[Path], dst: Path) -> tuple[int, int]:
    cols, rows = _layout(len(paths))
    w, h = cols * PANEL + (cols + 1) * GAP, rows * PANEL + (rows + 1) * GAP
    sheet = Image.new("RGB", (w, h), BACKDROP)
    for i, p in enumerate(paths[: cols * rows]):
        with Image.open(p) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((PANEL, PANEL), Image.LANCZOS)
            x = GAP + (i % cols) * (PANEL + GAP) + (PANEL - im.width) // 2
            y = GAP + (i // cols) * (PANEL + GAP) + (PANEL - im.height) // 2
            sheet.paste(im, (x, y))
    dst.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dst, "PNG", optimize=True)
    return w, h


def sheet_maker(db: Any):
    """make_sheet(subject, images) for the router: builds (or reuses) a hidden upload row."""

    def make(subject: dict[str, Any], images: list[dict[str, Any]]) -> dict[str, Any] | None:
        ids = [u["id"] for u in images]
        key = hashlib.sha256("|".join(ids).encode()).hexdigest()[:10]
        uid = f"u_sheet_{key}"
        existing = db.get_upload(uid)
        if existing:
            return existing
        paths = [config.UPLOADS_DIR / f"{u['id']}.{u['ext']}" for u in images]
        if not all(p.exists() for p in paths):
            return None
        dst = config.UPLOADS_DIR / f"{uid}.png"
        try:
            w, h = build_sheet(paths, dst)
            thumb = config.UPLOADS_DIR / f"{uid}_thumb.jpg"
            with Image.open(dst) as im:
                im.thumbnail((640, 640))
                im.convert("RGB").save(thumb, "JPEG", quality=85)
        except OSError:
            return None
        record = {"id": uid, "kind": "image", "filename": f"{subject['handle']}-sheet.png", "ext": "png",
                  "mime": "image/png", "size": dst.stat().st_size, "width": w, "height": h, "duration_s": None,
                  "has_thumb": 1, "created_at": time.time(), "is_asset": 0, "name": f"{subject['handle']}-sheet",
                  "source_id": ids[0]}
        db.save_upload(record)
        return db.get_upload(uid)

    return make
