"""Timeline-distributed reference video splitting for compiled Studio clips.

When a reference video is longer than a single clip (e.g. a 68 s scene reference split into 7 clips
of 8-14 s along the scene timeline, or any >15 s reference video), each compiled clip should only
associate the corresponding segment of that reference video rather than the full multi-minute upload.

`slice_maker(db)` mirrors `sheets.sheet_maker(db)`: it cuts `[start_s, end_s]` once with ffmpeg,
registers a hidden derived upload (`is_asset=0`, `source_id=parent_id`, `clip_start`, `clip_end`),
and caches it deterministically by `(parent_id, start_s, end_s)` so recompiles are instant.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from .. import config
from .motion import MAX_SLICE_S, MIN_SLICE_S, motion_slice

SLICE_VIDEO_FILTER = (
    f"fps={config.FPS},"
    "scale='if(gte(iw,ih),min(1920,iw),-2)':'if(gte(iw,ih),-2,min(1920,ih))',"
    "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
)


def timeline_slice(
    vid_dur: float,
    scene_dur: float,
    clip_start_s: float,
    clip_end_s: float,
    lead_s: float = 0.0,
) -> tuple[list[float], str]:
    """([start, end] seconds of `vid_dur` for a clip covering `[clip_start_s, clip_end_s]` of `scene_dur`, note).

    - When `vid_dur` covers/matches the scene timeline (`abs(vid_dur - scene_dur) <= 1.5`), maps 1:1 to
      the clip's exact timeline window `[clip_start_s - lead_s, clip_end_s]`.
    - When `vid_dur > MAX_SLICE_S` on a scene of different length, distributes proportionally across the
      scene timeline according to `[clip_start_s, clip_end_s] / scene_dur`.
    - For short (`<= 15 s`) motion references on longer scenes, delegates to `motion_slice`.
    """
    t0 = max(0.0, float(clip_start_s) - max(0.0, float(lead_s)))
    t1 = max(t0 + 0.1, float(clip_end_s))
    span = t1 - t0

    if vid_dur <= 0:
        return [0.0, round(min(MAX_SLICE_S, max(MIN_SLICE_S, span)), 3)], ""

    if vid_dur <= MAX_SLICE_S + 0.05 and scene_dur > vid_dur + 1.5:
        return motion_slice(vid_dur, t0, span)

    if abs(vid_dur - scene_dur) <= 1.5 or scene_dur <= 0:
        s0 = min(max(0.0, t0), max(0.0, vid_dur - MIN_SLICE_S))
        s1 = min(vid_dur, max(s0 + MIN_SLICE_S, t1))
    else:
        r0 = max(0.0, min(1.0, t0 / scene_dur))
        r1 = max(r0, min(1.0, t1 / scene_dur))
        s0 = r0 * vid_dur
        s1 = r1 * vid_dur

    note = ""
    if s1 - s0 > MAX_SLICE_S:
        s1 = s0 + MAX_SLICE_S
        note = (
            f"Reference slice capped to H3's {MAX_SLICE_S:.1f} s reference budget "
            f"({s0:.2f}-{s1:.2f} s of {vid_dur:.1f} s)."
        )
    if s1 - s0 < MIN_SLICE_S:
        if vid_dur <= MIN_SLICE_S:
            s0, s1 = 0.0, vid_dur
        elif s0 + MIN_SLICE_S <= vid_dur:
            s1 = s0 + MIN_SLICE_S
        else:
            s1 = vid_dur
            s0 = max(0.0, vid_dur - MIN_SLICE_S)

    return [round(s0, 3), round(s1, 3)], note


def _probe_sync(path: Path) -> tuple[int | None, int | None, float | None]:
    proc = subprocess.run(
        [
            config.FFPROBE, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height:format=duration",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        return None, None, None
    try:
        data = json.loads(proc.stdout or "{}")
        st = (data.get("streams") or [{}])[0]
        dur = float((data.get("format") or {}).get("duration") or 0) or None
        return st.get("width"), st.get("height"), dur
    except (ValueError, IndexError, TypeError):
        return None, None, None


def slice_maker(db: Any):
    """make_slice(upload, start_s, end_s) -> hidden upload row for `[start_s, end_s]` of `upload`."""

    def make(up: dict[str, Any], start_s: float, end_s: float) -> dict[str, Any] | None:
        if not up or up.get("kind") != "video":
            return up
        full_dur = float(up.get("duration_s") or 0)
        s0, s1 = round(max(0.0, float(start_s)), 3), round(float(end_s), 3)
        if s1 <= s0:
            return up
        # Already matches the full upload within 1 frame and fits H3's 15s cap: keep as-is.
        if full_dur and s0 <= 0.04 and abs(s1 - full_dur) <= 0.05 and full_dur <= MAX_SLICE_S + 0.05:
            return up

        key = hashlib.sha256(f"{up['id']}:{s0:.3f}:{s1:.3f}".encode()).hexdigest()[:10]
        uid = f"u_slice_{key}"
        dst = config.UPLOADS_DIR / f"{uid}.mp4"
        existing = db.get_upload(uid)
        if existing and dst.exists():
            return existing

        src = config.UPLOADS_DIR / f"{up['id']}.{up['ext']}"
        if not src.exists():
            return None

        config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        thumb = config.UPLOADS_DIR / f"{uid}_thumb.jpg"
        length = max(0.2, s1 - s0)
        tmp = dst.with_suffix(".tmp.mp4")
        cmd = [
            config.FFMPEG, "-y", "-v", "error",
            "-ss", f"{s0:.3f}", "-i", str(src), "-t", f"{length:.3f}",
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", SLICE_VIDEO_FILTER,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", str(tmp),
        ]
        res = subprocess.run(cmd, capture_output=True)
        if res.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            return None
        tmp.replace(dst)

        mid = min(max(0.0, length / 2.0), max(0.0, length - 0.05))
        subprocess.run(
            [
                config.FFMPEG, "-y", "-v", "error", "-ss", f"{mid:.3f}", "-i", str(dst),
                "-frames:v", "1", "-vf", "scale='min(640,iw)':-2", "-q:v", "4", str(thumb),
            ],
            capture_output=True,
        )

        w, h, dur = _probe_sync(dst)
        base_name = up.get("name") or Path(up.get("filename") or up["id"]).stem
        record = {
            "id": uid,
            "kind": "video",
            "filename": f"{Path(up.get('filename') or up['id']).stem}_{s0:.2f}-{s1:.2f}s.mp4",
            "ext": "mp4",
            "mime": "video/mp4",
            "size": dst.stat().st_size,
            "width": w or up.get("width"),
            "height": h or up.get("height"),
            "duration_s": round(dur if dur else length, 3),
            "has_thumb": int(thumb.exists()),
            "created_at": time.time(),
            "is_asset": 0,
            "name": f"{base_name}-{s0:.1f}-{s1:.1f}s"[:40],
            "source_id": up["id"],
            "clip_start": s0,
            "clip_end": s1,
        }
        db.save_upload(record)
        return db.get_upload(uid) or record

    return make
