"""Frames for looking at renders: stills from a take's kept window, labelled contact sheets, the two
frames either side of a cut, a subject's references beside a render, and crops.

Times are seconds into the take's kept window (what the cut shows), so 0 is the first frame a viewer
sees. The labels drawn on sheets are for whoever reviews them; these images are never references.
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .. import config, media
from .models import FPS

SHEET_CELL = 480
LABEL_H = 28
GAP = 8
BG = (24, 24, 28)


class FrameError(ValueError):
    pass


@dataclass
class TakeView:
    take: Any
    clip: dict[str, Any]
    video: Path
    keep_start: int
    keep_end: int  # exclusive

    @property
    def kept(self) -> int:
        return self.keep_end - self.keep_start

    def frame_at(self, t: float, clamp: bool = True) -> int:
        f = self.keep_start + int(round(float(t) * FPS))
        if clamp:
            f = max(self.keep_start, min(self.keep_end - 1, f))
        elif not self.keep_start <= f < self.keep_end:
            raise FrameError(f"{t:.2f} s is outside the kept window (0-{self.kept / FPS:.2f} s)")
        return f

    def label(self, f: int) -> str:
        t = (f - self.keep_start) / FPS
        scene_t = float(self.clip.get("startS") or 0) + t
        return f"t={t:.2f}s  f{f}  scene {scene_t:.2f}s"


def _font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.truetype(config.FONT_FILE, size)
    except OSError:
        return ImageFont.load_default()


async def extract(video: Path, frames: list[int], out_dir: Path, stem: str, width: int | None = None) -> dict[int, Path]:
    """Exact frames (by index) as JPEGs, in one ffmpeg pass."""
    want = sorted(set(int(f) for f in frames))
    if not want:
        return {}
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = secrets.token_hex(4)  # parallel calls on one take must not share temp names
    tmp = out_dir / f".{stem}_{tag}_%03d.jpg"
    expr = "+".join(f"eq(n,{f})" for f in want)
    vf = f"select='{expr}'" + (f",scale='min({width},iw)':-2" if width else "")
    await media.run([config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-vf", vf,
                     "-vsync", "0", "-q:v", "2", str(tmp)], timeout=180)
    out: dict[int, Path] = {}
    for i, f in enumerate(want, start=1):
        src = out_dir / f".{stem}_{tag}_{i:03d}.jpg"
        if not src.exists():
            raise FrameError(f"frame {f} could not be read from {video.name}")
        dst = out_dir / f"{stem}_f{f}.jpg"
        src.replace(dst)
        out[f] = dst
    return out


def grid(cells: list[tuple[Path, str]], cols: int, cell: int = SHEET_CELL, title: str = "",
         labels: bool = True) -> Image.Image:
    """Images in a grid (each fitted into a cell x cell box), with the label under it unless `labels` is off
    (a model judging on-screen text must not read the sheet's own labels)."""
    rows = (len(cells) + cols - 1) // cols
    top = LABEL_H + GAP if title else 0
    label_h = LABEL_H if labels else 0
    sheet = Image.new("RGB", (cols * cell + (cols + 1) * GAP, top + rows * (cell + label_h) + (rows + 1) * GAP), BG)
    draw = ImageDraw.Draw(sheet)
    font = _font(16)
    if title:
        draw.text((GAP, GAP), title, fill=(235, 235, 235), font=_font(18))
    for i, (path, label) in enumerate(cells):
        x = GAP + (i % cols) * (cell + GAP)
        y = top + GAP + (i // cols) * (cell + label_h + GAP)
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((cell, cell), Image.LANCZOS)
            sheet.paste(im, (x + (cell - im.width) // 2, y + (cell - im.height) // 2))
        if labels:
            draw.text((x + 4, y + cell + 5), label, fill=(198, 255, 61), font=font)
    return sheet


def save(img: Image.Image, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=88)
    return path


def even_frames(view: TakeView, n: int) -> list[int]:
    n = max(1, min(int(n), view.kept))
    if n == 1:
        return [view.keep_start + view.kept // 2]
    return [view.keep_start + round(i * (view.kept - 1) / (n - 1)) for i in range(n)]


class Frames:
    def __init__(self, service: Any) -> None:
        self.svc = service

    def view(self, tid: str) -> TakeView:
        job, clip = self.svc._take(tid)
        if job.kind != "clip" or job.status != "done":
            raise FrameError("Only finished takes have frames to look at.")
        video = config.OUTPUTS_DIR / f"{job.id}.mp4"
        if not video.exists():
            raise FrameError(f"The video of take {tid} is missing on disk.")
        s, e, _ = self.svc._take_keep(clip, job)
        return TakeView(job, clip, video, s, e)

    def selected_view(self, cid: str) -> TakeView:
        clip = self.svc.store.clip(cid)
        tid = clip.get("selectedTake")
        if not tid:
            raise FrameError(f"Clip {clip['idx'] + 1} has no selected take yet.")
        return self.view(tid)

    def _take_name(self, view: TakeView) -> str:
        no = (view.take.extra or {}).get("take")
        return f"clip {view.clip['idx'] + 1}{' ' + view.clip['kind'] if view.clip.get('kind', 'scene') != 'scene' else ''}" \
               f", take #{no or '?'} ({view.take.id})"

    async def sheet(self, tid: str, n: int, out: Path, labels: bool = True) -> dict[str, Any]:
        view = self.view(tid)
        frames = even_frames(view, max(2, min(16, n)))
        paths = await extract(view.video, frames, out, f"{tid}", width=SHEET_CELL * 2)
        cols = 4 if len(frames) > 6 else 3 if len(frames) > 4 else len(frames)
        img = grid([(paths[f], view.label(f)) for f in frames], cols, title=self._take_name(view) if labels else "",
                   labels=labels)
        sheet = save(img, out / f"{tid}_sheet{len(frames)}{'' if labels else '_clean'}.jpg")
        return {"sheet": sheet, "frames": [{"path": paths[f], "frame": f, "label": view.label(f)} for f in frames],
                "take": tid, "clip": view.clip["id"], "keptSeconds": round(view.kept / FPS, 3),
                "resolution": [view.take.width, view.take.height], "tier": self.tier(view)}

    async def at(self, tid: str, times: list[float], full: bool, out: Path) -> dict[str, Any]:
        view = self.view(tid)
        if not times:
            raise FrameError("Give at least one time in seconds.")
        frames = [view.frame_at(t) for t in times[:12]]
        paths = await extract(view.video, frames, out, f"{tid}{'_full' if full else ''}",
                              width=None if full else 1024)
        return {"frames": [{"path": paths[f], "frame": f, "label": view.label(f)} for f in frames], "take": tid,
                "keptSeconds": round(view.kept / FPS, 3), "tier": self.tier(view)}

    def take_of_clip(self, cid: str, tid: str | None) -> TakeView:
        if not tid:
            return self.selected_view(cid)
        view = self.view(tid)
        if view.clip["id"] != cid:
            raise FrameError(f"Take {tid} belongs to another clip.")
        return view

    async def boundary(self, cid_a: str, cid_b: str, out: Path, take_a: str | None = None,
                       take_b: str | None = None) -> dict[str, Any]:
        """The cut between two clips, for their selected takes or the candidate takes given."""
        a, b = self.take_of_clip(cid_a, take_a), self.take_of_clip(cid_b, take_b)
        fa, fb = a.keep_end - 1, b.keep_start
        pa = (await extract(a.video, [fa], out, a.take.id, width=1024))[fa]
        pb = (await extract(b.video, [fb], out, b.take.id, width=1024))[fb]
        img = grid([(pa, f"LAST of {self._take_name(a)}"), (pb, f"FIRST of {self._take_name(b)}")], 2, cell=768,
                   title="Cut boundary: does the second frame continue the first?")
        pair = save(img, out / f"boundary_{a.take.id}_{b.take.id}.jpg")
        save(grid([(pa, ""), (pb, "")], 2, cell=768, labels=False), out / f"boundary_{a.take.id}_{b.take.id}_clean.jpg")
        return {"pair": pair, "last": {"path": pa, "take": a.take.id, "frame": fa},
                "first": {"path": pb, "take": b.take.id, "frame": fb}}

    async def reference(self, tid: str, subject_id: str, out: Path) -> dict[str, Any]:
        view = self.view(tid)
        subj = self.svc.store.subject(subject_id)
        refs: list[tuple[Path, str]] = []
        for uid in subj.get("assets") or []:
            up = self.svc.db.get_upload(uid)
            if up and up.get("kind") == "image":
                p = config.UPLOADS_DIR / f"{up['id']}.{up['ext']}"
                if p.exists():
                    refs.append((p, f"@{subj['handle']} ref: {up.get('name') or up['id']}"[:60]))
        if not refs:
            raise FrameError(f"@{subj['handle']} has no reference images.")
        frames = even_frames(view, 3)
        paths = await extract(view.video, frames, out, tid, width=SHEET_CELL * 2)
        cells = refs[:4] + [(paths[f], view.label(f)) for f in frames]
        img = grid(cells, max(3, min(4, len(refs[:4]))) if len(refs) > 1 else 4,
                   title=f"@{subj['handle']} references (first) vs {self._take_name(view)}")
        comp = save(img, out / f"{tid}_vs_{subj['handle']}.jpg")
        routed = any(r.get("subject") == subj["handle"] for r in view.clip.get("refs") or [])
        return {"composite": comp, "subject": subj["handle"], "attachedToClip": routed,
                "frames": [{"path": paths[f], "frame": f, "label": view.label(f)} for f in frames]}

    @staticmethod
    def zoom(src: Path, box: list[float], out: Path) -> Path:
        if len(box) != 4 or not all(0 <= float(v) <= 1 for v in box) or box[0] >= box[2] or box[1] >= box[3]:
            raise FrameError("box is [x0, y0, x1, y1] as fractions of the image (0-1), with x0 < x1 and y0 < y1")
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            crop = im.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)))
        scale = 1024 / max(crop.size)
        if scale > 1:
            crop = crop.resize((int(crop.width * scale), int(crop.height * scale)), Image.LANCZOS)
        tag = hashlib.sha1(f"{src}{box}".encode()).hexdigest()[:8]
        return save(crop, out / f"{src.stem}_zoom_{tag}.jpg")

    @staticmethod
    def tier(view: TakeView) -> str:
        """The tier the take was rendered at, from its size (native ~1 MP, draft 0.4, rough 0.23)."""
        mp = float(view.take.width or 0) * float(view.take.height or 0) / 1e6
        return "native" if mp >= 0.8 else "draft" if mp >= 0.3 else "rough"
