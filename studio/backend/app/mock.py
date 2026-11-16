"""Mock pipeline (STUDIO_MOCK=1): simulates ComfyUI stages and produces real media via ffmpeg."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import config, media
from .jobs import Job
from .pipeline import finalize_output

if TYPE_CHECKING:
    from .jobs import JobManager

log = logging.getLogger("studio.mock")

SAMPLING_SECONDS = {"fast": 12.0, "standard": 20.0, "high": 25.0}


def fake_brief(job: Job) -> str:
    p, x = job.params, job.extra
    refs = x.get("refs", [])
    ref_lines = [f"  - @{r['name']}: {r['kind']} ({r['filename']})" for r in refs] or ["  - none"]
    shots = x.get("shots", "auto")
    return "\n".join([
        "[CONTEXT-IR v1 | MOCK]",
        f"FORMAT: {job.width}x{job.height} ({x.get('aspect')}), {job.frames} frames @ {config.FPS} fps "
        f"= {job.duration_s:.3f} s",
        f"SEED: {job.seed}   QUALITY: {p.get('quality')} ({x.get('steps')} steps)   "
        f"CREATIVITY: {p.get('creativity')}",
        f"SHOTS: {shots}   MUSIC: {p.get('music')}   ENHANCE: {'on' if p.get('enhance') else 'off'}",
        "REFERENCES:",
        *ref_lines,
        f"START FRAME: {x.get('start_frame') or '-'}   END FRAME: {x.get('end_frame') or '-'}",
        "",
        "SHOT 1 [0.0s - {:.1f}s]".format(job.duration_s or 0),
        f"  SCENE: {(p.get('prompt') or '').strip()[:600]}",
        "  CAMERA: slow push-in, shallow depth of field, natural motion blur",
        "  LIGHT: soft key from camera left, warm practicals, gentle haze",
        "  AUDIO: ambient room tone" + (", underscore music" if p.get("music") == "auto" else ""),
    ])


async def _sleep_progress(mgr: "JobManager", job: Job, seconds: float, p0: float, p1: float,
                          stage: str, ticks: int = 8) -> None:
    for k in range(1, ticks + 1):
        await asyncio.sleep(seconds / ticks)
        mgr.set_progress(job, p0 + (p1 - p0) * k / ticks, stage)


async def run_draft(mgr: "JobManager", job: Job) -> None:
    x = job.extra
    mgr.set_progress(job, 0.01, "Writing brief")
    await _sleep_progress(mgr, job, 3.0, 0.01, 0.10, "Writing brief", ticks=6)
    mgr.update(job, brief=fake_brief(job))

    steps = int(x.get("steps") or 20)
    per_step = SAMPLING_SECONDS.get(job.params.get("quality"), 20.0) / steps
    for s in range(1, steps + 1):
        await asyncio.sleep(per_step)
        mgr.set_progress(job, 0.12 + 0.78 * s / steps, f"Sampling {s}/{steps}")

    mgr.set_progress(job, 0.92, "Decoding")
    t0 = time.monotonic()
    dest = config.OUTPUTS_DIR / f"{job.id}.mp4"
    tmp = config.WORK_DIR / job.id / "draft.mp4"
    text = f"{job.params.get('prompt') or ''}  [take {x.get('take', 1)} / seed {job.seed}]"
    await media.mock_draft_video(tmp, job.width or 1344, job.height or 768, job.frames or 124, text,
                                 config.WORK_DIR / job.id, freq=220 + (job.seed or 0) % 660)
    remaining = 2.5 - (time.monotonic() - t0)
    if remaining > 0:
        await asyncio.sleep(remaining)
    tmp.replace(dest)
    await finalize_output(mgr, job, dest)


async def run_clip(mgr: "JobManager", job: Job) -> None:
    """A studio take: exercises guide extraction for real, then renders a labelled test video."""
    from .pipeline import prepare_guides

    x = job.extra
    mgr.set_progress(job, 0.01, "Uploading references")
    guides = await prepare_guides(mgr, job)
    if guides:
        mgr.set_progress(job, 0.03, f"Anchored {len(guides)} guide clip(s)")
    steps = int(x.get("steps") or 20)
    for s in range(1, steps + 1):
        await asyncio.sleep(6.0 / steps)
        mgr.set_progress(job, 0.12 + 0.78 * s / steps, f"Sampling {s}/{steps}")
    mgr.set_progress(job, 0.92, "Decoding")
    dest = config.OUTPUTS_DIR / f"{job.id}.mp4"
    tmp = config.WORK_DIR / job.id / "clip.mp4"
    text = f"{x.get('label', 'clip')}  take {x.get('take', 1)}  seed {job.seed}"
    await media.mock_draft_video(tmp, job.width or 1344, job.height or 768, job.frames or 124, text,
                                 config.WORK_DIR / job.id, freq=220 + (job.seed or 0) % 660)
    tmp.replace(dest)
    await finalize_output(mgr, job, dest)


async def upscale_window(mgr: "JobManager", job: Job, parent: Job, i: int, n: int,
                         src: Path, out: Path) -> None:
    tw, th = job.extra.get("target") or [1920, 1080]
    stage = f"Upscaling window {i + 1}/{n}"
    task = asyncio.create_task(media.mock_upscale_window(src, out, tw, th, f"MOCK {job.resolution} w{i + 1}"))
    try:
        ticks, seconds = 10, 6.0
        for k in range(1, ticks + 1):
            await asyncio.sleep(seconds / ticks)
            mgr.set_progress(job, 0.02 + (i + 0.95 * k / ticks) / n * 0.88, stage)
        await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
