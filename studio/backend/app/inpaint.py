"""Inpaint: regenerate a painted region of a clip with a character, a prompt, or both.

The user trims a source clip (2-15 s), paints over one frame where the video should change, and attaches
reference pictures. The job runs as a Generate draft (so it lands in the gallery, can be upscaled and
retried); its render is workflows.builder.build_inpaint: H3's Fun ControlNet Union regenerates the
painted region from the masked source, and the result is composited back over the source so nothing
outside the region moves.
"""
from __future__ import annotations

import asyncio
import base64
import io
import random
import re
from typing import TYPE_CHECKING, Any

from PIL import Image

from . import config
from .jobs import Job, JobError, ValidationError, nearest_aspect, new_id

if TYPE_CHECKING:
    from .db import Database
    from .jobs import JobManager

MIN_S, MAX_S = 2.0, 15.0
GRID = [5 + 17 * k for k in range(1, 22)]  # 22 .. 362 frames
MASKS_DIR = config.DATA_DIR / "masks"
DATA_URL = re.compile(r"^data:image/(png|jpeg|webp);base64,(.+)$", re.S)


def _frames(seconds: float) -> int:
    fits = [f for f in GRID if f / config.FPS <= seconds + 1e-6]
    if not fits:
        raise ValidationError(f"The selection is {seconds:.1f} s; inpainting needs at least {MIN_S:g} s.")
    return fits[-1]


def _mask_png(data_url: str) -> Image.Image:
    m = DATA_URL.match(data_url or "")
    if not m:
        raise ValidationError("Paint the area to replace first (the mask is missing).")
    try:
        img = Image.open(io.BytesIO(base64.b64decode(m.group(2)))).convert("RGBA")
    except (ValueError, OSError):  # bad base64 or not an image (UnidentifiedImageError is an OSError)
        raise ValidationError("The mask is not a readable PNG; repaint the area and try again.") from None
    # painted strokes are opaque on a transparent canvas; a plain black/white image works too
    alpha, lum = img.getchannel("A"), img.convert("L")
    mask = Image.eval(alpha if alpha.getextrema()[0] < 250 else lum, lambda v: 255 if v > 127 else 0)
    if not mask.getbbox():
        raise ValidationError("The mask is empty: paint over the part of the video to replace.")
    return mask


def prepare(req: dict[str, Any], db: "Database") -> dict[str, Any]:
    """Validate an inpaint request; returns the job's params and extra."""
    src = db.get_upload(req.get("video") or "")
    if not src or src["kind"] != "video":
        raise ValidationError("Pick a source video to inpaint.")
    if not (req.get("prompt") or "").strip():
        raise ValidationError("Describe what should appear in the painted area.")
    dur = float(src.get("duration_s") or 0)
    start = max(0.0, float(req.get("start_s") or 0))
    end = float(req.get("end_s") or min(dur, start + MAX_S))
    end = min(end, dur) if dur else end
    if end - start < MIN_S - 1e-6:
        raise ValidationError(f"Select at least {MIN_S:g} s of the video.")
    if end - start > MAX_S + 0.05:
        raise ValidationError(f"Select at most {MAX_S:g} s of the video.")
    frames = _frames(end - start)
    aspect = nearest_aspect(src["width"] or 16, src["height"] or 9)
    width, height = config.DRAFT_SIZES[aspect]
    refs = []
    for i, r in enumerate(req.get("references") or []):
        up = db.get_upload(r.get("upload_id") or "")
        if not up:
            raise ValidationError(f"Reference #{i + 1} is missing; re-upload it.")
        if up["kind"] != "image":
            raise ValidationError("Inpainting takes pictures as references (the character or object to put in).")
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", (r.get("name") or up["name"] or f"picture{i + 1}").lstrip("@")).strip("_")
        refs.append({"upload_id": up["id"], "ext": up["ext"], "kind": "image", "name": name or f"picture{i + 1}"})
    if len(refs) > 9:
        raise ValidationError("Up to 9 reference pictures.")
    quality = req.get("quality") or "standard"
    if quality not in config.QUALITY_STEPS:
        raise ValidationError(f"Unknown quality '{quality}'.")
    strength = float(req.get("strength") or 1.0)
    if not 0.1 <= strength <= 2.0:
        raise ValidationError("Strength must be between 0.1 and 2.")
    mask_id = new_id("m")
    MASKS_DIR.mkdir(parents=True, exist_ok=True)
    _mask_png(req.get("mask") or "").save(MASKS_DIR / f"{mask_id}.png")
    params = {"mode": "inpaint", "prompt": req["prompt"].strip(), "enhance": False, "quality": quality,
              "duration_s": round(frames / config.FPS, 3), "aspect": aspect, "takes": 1,
              "references": [{"upload_id": r["upload_id"], "name": r["name"]} for r in refs],
              "source": {"upload_id": src["id"], "start_s": round(start, 3), "end_s": round(end, 3)},
              "lora": req.get("lora"), "lora_strength": req.get("lora_strength") or 1.0, "strength": strength,
              "keep_outside": bool(req.get("keep_outside", True)), "keep_audio": bool(req.get("keep_audio", True)),
              "follow_motion": bool(req.get("follow_motion", False))}
    extra = {"inpaint": {"source": src["id"], "ext": src["ext"], "start_s": start, "frames": frames,
                         "mask": mask_id, "has_audio": None},
             "refs": refs, "aspect": aspect, "width": width, "height": height, "frames": frames,
             "steps": config.QUALITY_STEPS[quality]}
    return {"params": params, "extra": extra, "seed": req.get("seed")}


def create(mgr: "JobManager", prepared: dict[str, Any]) -> Job:
    x = prepared["extra"]
    seed = prepared["seed"] if prepared["seed"] is not None else random.randint(0, 2**31 - 1)
    job = Job(id=new_id("j"), kind="draft", params=prepared["params"], seed=seed, width=x["width"],
              height=x["height"], frames=x["frames"], duration_s=round(x["frames"] / config.FPS, 4),
              resolution=f"{min(x['width'], x['height'])}p", extra={**x, "take": 1, "takes": 1})
    mgr.enqueue(job)
    return job


async def _ffmpeg(*args: str) -> None:
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-y", *args,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise JobError(f"ffmpeg failed: {err.decode(errors='replace')[-300:]}")


def _fit_mask(mask: Image.Image, src_w: int, src_h: int, width: int, height: int) -> Image.Image:
    """The mask painted over the source frame, given the same cover-scale + centre-crop as the clip."""
    mask = mask.resize((src_w, src_h), Image.NEAREST)
    scale = max(width / src_w, height / src_h)
    sw, sh = round(src_w * scale), round(src_h * scale)
    mask = mask.resize((sw, sh), Image.BILINEAR)
    left, top = (sw - width) // 2, (sh - height) // 2
    return mask.crop((left, top, left + width, top + height)).point(lambda v: 255 if v > 127 else 0)


async def run(mgr: "JobManager", job: Job) -> None:
    from . import media
    from .comfy import ComfyError, find_video_outputs
    from .pipeline import ComfyTracker, call_builder, finalize_output, run_comfy, upload_ref

    p, x = job.params, job.extra
    ip = x["inpaint"]
    src = config.UPLOADS_DIR / f"{ip['source']}.{ip['ext']}"
    mask_file = MASKS_DIR / f"{ip['mask']}.png"
    if not src.exists():
        raise JobError("the source video is no longer on disk")
    if not mask_file.exists():
        raise JobError("the painted mask is missing; paint it again")
    work = config.WORK_DIR / job.id
    work.mkdir(parents=True, exist_ok=True)
    mgr.set_progress(job, 0.01, "Cutting the source clip")
    info = await media.probe(src)
    w, h, n = job.width, job.height, int(job.frames)
    clip = work / "source.mp4"
    cover = f"fps={config.FPS},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    audio = ["-c:a", "aac", "-b:a", "192k"] if info["has_audio"] else ["-an"]
    await _ffmpeg("-ss", f"{float(ip['start_s']):.3f}", "-i", str(src), "-vf", cover, "-frames:v", str(n),
                  "-t", f"{n / config.FPS:.3f}", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", *audio, str(clip))
    mask = _fit_mask(Image.open(mask_file).convert("L"), int(info["width"] or w), int(info["height"] or h), w, h)
    mask_path = work / "mask.png"
    mask.save(mask_path)

    mgr.set_progress(job, 0.02, "Uploading")
    try:
        clip_name = await mgr.comfy.upload_input(clip, f"h3s_{job.id}_src.mp4")
        mask_name = await mgr.comfy.upload_input(mask_path, f"h3s_{job.id}_mask.png")
    except ComfyError as e:
        raise JobError(str(e)) from e
    images = [{"file": await upload_ref(mgr, r["upload_id"], r["ext"]), "name": r["name"]} for r in x.get("refs", [])]
    spec = {"video": clip_name, "mask": mask_name, "prompt": p["prompt"], "frames": n, "width": w, "height": h,
            "images": images, "quality": p.get("quality") or "standard", "steps": x["steps"], "seed": job.seed,
            "strength": float(p.get("strength") or 1.0), "keep": bool(p.get("keep_outside", True)),
            "keep_audio": bool(p.get("keep_audio", True)) and bool(info["has_audio"]),
            "follow_motion": bool(p.get("follow_motion")),
            "loras": [{"name": p["lora"], "strength": float(p.get("lora_strength") or 1.0)}] if p.get("lora") else [],
            "output_prefix": f"h3studio/{job.id}"}
    api_prompt, outputs = await call_builder("build_inpaint", spec)
    tracker = ComfyTracker(mgr, job, api_prompt, outputs)
    hist = await run_comfy(mgr, job, api_prompt, tracker)
    files = find_video_outputs(hist.get("outputs") or {}, outputs.get("video"))
    if not files:
        raise JobError("ComfyUI finished but produced no video output")
    mgr.set_progress(job, 0.98, "Saving")
    dest = config.OUTPUTS_DIR / f"{job.id}.mp4"
    try:
        await mgr.comfy.download(files[0], dest)
    except ComfyError as e:
        raise JobError(str(e)) from e
    mgr.update(job, brief=api_prompt.get("9", {}).get("inputs", {}).get("value") or p["prompt"])
    await finalize_output(mgr, job, dest)

