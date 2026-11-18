"""Real (ComfyUI) pipelines plus the upscale window orchestration shared with mock mode."""
from __future__ import annotations

import asyncio
import importlib
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import httpx

from . import analysis, config, confidential_brief, media, roles, settings
from .comfy import ComfyError, ComfyInterrupted, extract_text, find_video_outputs
from .jobs import Job, JobError

if TYPE_CHECKING:
    from .jobs import JobManager

log = logging.getLogger("studio.pipeline")

BUILDER_PATH = config.BACKEND_DIR / "workflows" / "builder.py"
_builder_mtime: float | None = None


def load_builder() -> Any:
    """Import workflows.builder lazily; reload it if the file changed since the last import."""
    global _builder_mtime
    if not BUILDER_PATH.exists():
        raise JobError("workflow builder not installed")
    mtime = BUILDER_PATH.stat().st_mtime
    try:
        mod = sys.modules.get("workflows.builder")
        if mod is None:
            mod = importlib.import_module("workflows.builder")
        elif mtime != _builder_mtime:
            mod = importlib.reload(mod)
    except Exception as e:
        log.exception("failed to import workflows.builder")
        raise JobError(f"workflow builder failed to load: {e}") from e
    _builder_mtime = mtime
    return mod


async def call_builder(fn_name: str, spec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    builder = load_builder()
    fn = getattr(builder, fn_name, None)
    if fn is None:
        raise JobError(f"workflow builder has no {fn_name}()")
    try:
        api_prompt, outputs = await asyncio.to_thread(fn, spec)
    except Exception as e:
        log.exception("builder.%s failed", fn_name)
        raise JobError(f"workflow builder error: {e}") from e
    return api_prompt, outputs or {}


# ---------------------------------------------------------------- comfy progress tracking

def classify_node(class_type: str, title: str) -> str | None:
    s = f"{class_type} {title}".lower()
    if "decode" in s:
        return "Decoding"
    if any(k in class_type.lower() for k in ("save", "combine", "preview")):
        return "Saving"
    if "load" in class_type.lower():
        return "Loading models"
    if "latentupscale" in class_type.lower():
        return "Encoding"
    if any(k in s for k in ("sampler", "sample", "denois")):
        return "Sampling"
    if any(k in s for k in ("brief", "llm", "enhance", "chat", "openai", "compile")):
        return "Writing brief"
    if "encode" in s or "conditioning" in s:
        return "Encoding"
    return None


STAGE_FRACTION = {"Writing brief": 0.05, "Loading models": 0.10, "Encoding": 0.13,
                  "Sampling": 0.15, "Decoding": 0.92, "Saving": 0.97}


class ComfyTracker:
    """Translates ComfyUI events into job stage/progress updates."""

    def __init__(self, mgr: "JobManager", job: Job, api_prompt: dict[str, Any], outputs: dict[str, Any],
                 window: tuple[int, int] | None = None):
        self.mgr, self.job, self.outputs, self.window = mgr, job, outputs, window
        self.nodes = {
            str(nid): (str(n.get("class_type", "")), str((n.get("_meta") or {}).get("title", "")))
            for nid, n in api_prompt.items() if isinstance(n, dict)
        }
        self.category: str | None = None
        self.prompt_id: str | None = None

    def _apply(self, frac: float, label: str) -> None:
        if self.window is None:
            self.mgr.set_progress(self.job, frac, label)
        else:
            i, n = self.window
            prefix = f"Upscaling window {i + 1}/{n}" if n > 1 else "Upscaling"
            self.mgr.set_progress(self.job, 0.02 + (i + frac) / n * 0.88, f"{prefix} · {label}")

    def __call__(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "queued":
            self.prompt_id = data.get("prompt_id")
            self.job.extra["prompt_id"] = self.prompt_id
            self._apply(0.02, "Queued in ComfyUI")
        elif kind == "start":
            self._apply(0.03, "Starting")
        elif kind == "executing":
            node = str(data.get("node"))
            if node == str(self.outputs.get("brief")):
                return
            cat = classify_node(*self.nodes.get(node, ("", "")))
            if cat == "Saving" and node != str(self.outputs.get("video")):
                return
            if cat:
                self.category = cat
                self._apply(STAGE_FRACTION[cat], cat)
        elif kind == "progress":
            value, maximum = data.get("value") or 0, data.get("max") or 1
            ratio = max(0.0, min(1.0, value / maximum)) if maximum else 0.0
            if self.category == "Decoding":
                self._apply(0.90 + 0.06 * ratio, "Decoding")
            elif self.category == "Writing brief":
                self._apply(0.05 + 0.05 * ratio, "Writing brief")
            elif self.category in ("Encoding", "Loading models"):
                self._apply(STAGE_FRACTION[self.category], self.category)
            else:
                self._apply(0.15 + 0.75 * ratio, f"Sampling {value}/{maximum}")
        elif kind == "cached":
            log.info("job %s: %d node(s) cached", self.job.id, len(data.get("nodes") or []))
        elif kind == "executed":
            brief_node = self.outputs.get("brief")
            if brief_node is not None and str(data.get("node")) == str(brief_node):
                text = extract_text(data.get("output"))
                if text:
                    self.mgr.update(self.job, brief=text)


async def run_comfy(mgr: "JobManager", job: Job, api_prompt: dict[str, Any], tracker: ComfyTracker) -> dict[str, Any]:
    try:
        return await mgr.comfy.run(api_prompt, tracker)
    except ComfyInterrupted as e:
        if job.cancel_requested:
            raise asyncio.CancelledError() from e
        raise JobError(str(e)) from e
    except ComfyError as e:
        raise JobError(str(e)) from e
    except httpx.HTTPError as e:
        raise JobError(f"ComfyUI request failed: {e}") from e


# ---------------------------------------------------------------- outputs

async def finalize_output(mgr: "JobManager", job: Job, path: Path) -> None:
    info = await media.probe(path, count_frames=True)
    if not info["has_video"]:
        raise JobError("output file has no video stream")
    thumb = config.OUTPUTS_DIR / f"{job.id}.jpg"
    dur = info["duration"] or 0.0
    await media.video_thumb(path, thumb, at=min(1.0, dur / 2))
    mgr.update(
        job,
        width=info["width"], height=info["height"], frames=info["frames"],
        duration_s=round(dur, 4) if dur else job.duration_s,
        video_url=f"/media/outputs/{path.name}", thumb_url=f"/media/outputs/{thumb.name}",
    )


async def upload_ref(mgr: "JobManager", upload_id: str, ext: str) -> str:
    src = config.UPLOADS_DIR / f"{upload_id}.{ext}"
    if not src.exists():
        raise JobError(f"uploaded file {upload_id} is missing on disk")
    try:
        return await mgr.comfy.upload_input(src, f"h3s_{upload_id}.{ext}")
    except ComfyError as e:
        raise JobError(str(e)) from e


# ---------------------------------------------------------------- draft

async def run_draft(mgr: "JobManager", job: Job) -> None:
    load_builder()  # fail fast before uploading anything
    p, x = job.params, job.extra
    if x.get("inpaint"):
        from . import inpaint
        await inpaint.run(mgr, job)
        return
    refs = x.get("refs", [])
    breakdowns: dict[str, str] = {}
    if roles.needs_inference(refs):
        breakdowns = await _breakdowns(mgr, job, refs)
        mgr.set_progress(job, 0.018, "Reading what each file is for")
        refs, how = await roles.infer(p.get("prompt", ""), refs, breakdowns)
        x["refs"], x["roles_by"] = refs, how
        mgr.update(job, extra=x)
        log.info("job %s: roles %s (%s)", job.id,
                 ", ".join(f"@{r['name']}={r['role']}" + (f"[{r['replaces']}]" if r.get("replaces") else "") for r in refs), how)
    edit = next((r for r in refs if r.get("role") == "edit_source" and r.get("duration_s")), None)
    if edit:
        # an edit is the clip itself, so the render runs as long as the clip does
        frames = _frames_within(float(edit["duration_s"]))
        if frames != job.frames:
            mgr.update(job, frames=frames, duration_s=round(frames / config.FPS, 4))
    mgr.set_progress(job, 0.02, "Uploading references")
    lists: dict[str, list[dict[str, str]]] = {"image": [], "video": [], "audio": []}
    for ref in refs:
        name = await upload_ref(mgr, ref["upload_id"], ref["ext"])
        lists[ref["kind"]].append({"file": name, "name": ref["name"], "role": ref.get("role") or "",
                                   "replaces": ref.get("replaces") or ""})
    start_frame = await upload_ref(mgr, x["start_frame"], x["start_frame_ext"]) if x.get("start_frame") else None
    end_frame = await upload_ref(mgr, x["end_frame"], x["end_frame_ext"]) if x.get("end_frame") else None

    spec = {
        "prompt": p.get("prompt", ""), "enhance": bool(p.get("enhance", True)),
        "frames": job.frames, "width": job.width, "height": job.height, "aspect": x["aspect"],
        "steps": x["steps"], "quality": p["quality"], "seed": job.seed, "music": p["music"],
        "creativity": p["creativity"], "shots": x.get("shots", p.get("shots", "auto")),
        "style": x.get("style") or p.get("style") or config.DEFAULT_STYLE,
        "images": lists["image"], "videos": lists["video"], "audios": lists["audio"],
        "start_frame": start_frame, "end_frame": end_frame,
        "output_prefix": f"h3studio/{job.id}",
        "effort": "max" if settings.thinking("generate") else "standard",
        "loras": [{"name": p["lora"], "strength": float(p.get("lora_strength") or 1.0)}] if p.get("lora") else [],
    }
    remote = settings.remote("generate")
    if remote:
        # The patched OpenH3-IR backend (deploy/patch_h3ir.py) reads how to talk to this model from the
        # URL fragment and falls back to the local model (its H3IR_LLM_* environment) when it fails.
        flags = "".join(f"&{q}=1" for q in ("mct", "notemp", "nostop") if remote.get(q))
        spec["llm"] = {"url": f"{remote['base_url']}#think={remote['think']}&nothink={remote['nothink']}{flags}",
                       "model": remote["id"], "key": remote["key"]}
    elif confidential_brief.target():
        # Confidential: OpenH3-IR writes with the local model, and h3studio_nodes hands only its
        # compose call to the studio, which sends it redacted to the hosted model.
        studio = f"http://127.0.0.1:{config.STUDIO_PORT}/api/internal/confidential-brief"
        spec["llm"] = {"url": f"{config.LLM_BASE_URL}#confidential={studio}",
                       "model": config.LLM_MODEL or "", "key": config.LLM_API_KEY or ""}
    if spec["enhance"] and not await _llm_reachable():
        log.warning("job %s: LLM endpoint unreachable, rendering with the raw prompt", job.id)
        spec["enhance"] = False
        mgr.set_progress(job, 0.02, "Prompt enhancer offline, using raw prompt")
    else:
        if spec["enhance"]:
            spec["prompt"] += await _video_context(mgr, job, refs, breakdowns)
        mgr.set_progress(job, 0.02, "Building workflow")
    api_prompt, outputs = await call_builder("build_draft", spec)
    tracker = ComfyTracker(mgr, job, api_prompt, outputs)
    hist = await run_comfy(mgr, job, api_prompt, tracker)

    out_nodes = hist.get("outputs") or {}
    files = find_video_outputs(out_nodes, outputs.get("video"))
    if not files:
        raise JobError("ComfyUI finished but produced no video output")
    mgr.set_progress(job, 0.98, "Saving")
    dest = config.OUTPUTS_DIR / f"{job.id}.mp4"
    try:
        await mgr.comfy.download(files[0], dest)
    except ComfyError as e:
        raise JobError(str(e)) from e
    brief_node = outputs.get("brief")
    brief = extract_text(out_nodes.get(str(brief_node))) if brief_node is not None else None
    if brief:
        mgr.update(job, brief=brief)
    await finalize_output(mgr, job, dest)


# ---------------------------------------------------------------- studio clip

async def prepare_guides(mgr: "JobManager", job: Job) -> list[dict[str, Any]]:
    """Cut each guide's frames (plus audio) out of the take it anchors to; returns local files."""
    from .cine import stitch_media

    out = []
    for i, g in enumerate(job.extra.get("guides") or []):
        src = config.OUTPUTS_DIR / f"{g['take_id']}.mp4"
        if not src.exists():
            raise JobError("the take this clip continues from is missing; re-render it or pick another take")
        dst = config.WORK_DIR / job.id / f"guide_{i}.mp4"
        dst.parent.mkdir(parents=True, exist_ok=True)
        info = await media.probe(src)
        await stitch_media.extract_range(src, dst, int(g["src_start"]), int(g["frames"]), with_audio=info["has_audio"])
        out.append({"path": dst, "kind": "video", "frame_idx": int(g["frame_idx"]), "frames": int(g["frames"]),
                    "audio": bool(info["has_audio"])})
    return out


async def _upload_slice(mgr: "JobManager", job: Job, ref: dict[str, Any], i: int) -> str:
    """The stretch of a motion video this clip follows, conformed to 24 fps, uploaded to ComfyUI."""
    src = config.UPLOADS_DIR / f"{ref['upload_id']}.{ref['ext']}"
    if not src.exists():
        raise JobError(f"uploaded file {ref['upload_id']} is missing on disk")
    start, end = (float(t) for t in ref["trim"])
    dst = config.WORK_DIR / job.id / f"motion_{i}.mp4"
    dst.parent.mkdir(parents=True, exist_ok=True)
    # no larger than the clip's own canvas: reference tokens ride through every sampling step
    fit = (f"scale='min(iw,{job.width})':'min(ih,{job.height})':force_original_aspect_ratio=decrease,"
           "scale=trunc(iw/2)*2:trunc(ih/2)*2")
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src),
        "-vf", f"fps={config.FPS},{fit}", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-an", str(dst),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0 or not dst.exists():
        raise JobError(f"could not cut the motion video: {err.decode(errors='replace')[-300:]}")
    try:
        return await mgr.comfy.upload_input(dst, f"h3s_{job.id}_m{i}.mp4")
    except ComfyError as e:
        raise JobError(str(e)) from e


async def run_clip(mgr: "JobManager", job: Job) -> None:
    load_builder()
    x = job.extra
    mgr.set_progress(job, 0.01, "Uploading references")
    lists: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
    for i, ref in enumerate(x.get("refs", [])):
        if ref.get("trim") and ref["kind"] == "video":
            name = await _upload_slice(mgr, job, ref, i)
        else:
            name = await upload_ref(mgr, ref["upload_id"], ref["ext"])
        lists[ref["kind"]].append({"file": name, "audio": False})
    guides = []
    for i, g in enumerate(await prepare_guides(mgr, job)):
        try:
            name = await mgr.comfy.upload_input(g.pop("path"), f"h3s_{job.id}_g{i}.mp4")
        except ComfyError as e:
            raise JobError(str(e)) from e
        guides.append({"file": name, **g})
    spec = {
        "brief": job.brief or x.get("brief") or "", "mode": x["mode"], "width": job.width, "height": job.height,
        "frames": job.frames, "steps": x["steps"], "turbo": bool(x.get("turbo")), "seed": job.seed,
        "images": lists["image"], "videos": lists["video"], "audios": lists["audio"], "guides": guides,
        "loras": x.get("loras") or [],
        "output_prefix": f"h3studio/{job.id}",
    }
    mgr.set_progress(job, 0.02, "Building workflow")
    api_prompt, outputs = await call_builder("build_clip", spec)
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
    await finalize_output(mgr, job, dest)


# ---------------------------------------------------------------- upscale

WindowFn = Callable[["JobManager", Job, Job, int, int, Path, Path], Awaitable[None]]


async def comfy_upscale_window(mgr: "JobManager", job: Job, parent: Job, i: int, n: int,
                               src: Path, out: Path) -> None:
    try:
        name = await mgr.comfy.upload_input(src, f"h3s_{job.id}_w{i}.mp4")
    except ComfyError as e:
        raise JobError(str(e)) from e
    spec = {
        "video": name, "brief": parent.brief or parent.params.get("prompt", ""),
        "resolution": job.resolution, "width": parent.width, "height": parent.height,
        "seed": job.seed, "output_prefix": f"h3studio/{job.id}_w{i}",
    }
    api_prompt, outputs = await call_builder("build_upscale", spec)
    tracker = ComfyTracker(mgr, job, api_prompt, outputs, window=(i, n))
    hist = await run_comfy(mgr, job, api_prompt, tracker)
    files = find_video_outputs(hist.get("outputs") or {}, outputs.get("video"))
    if not files:
        raise JobError(f"ComfyUI produced no video for upscale window {i + 1}/{n}")
    try:
        await mgr.comfy.download(files[0], out)
    except ComfyError as e:
        raise JobError(str(e)) from e


def _frames_within(seconds: float) -> int:
    """The longest legal frame count that fits inside `seconds`."""
    fits = [f for f in config.LEGAL_FRAMES if f / config.FPS <= seconds + 1e-6]
    return fits[-1] if fits else config.LEGAL_FRAMES[0]


async def _breakdowns(mgr: "JobManager", job: Job, refs: list[dict[str, Any]]) -> dict[str, str]:
    """upload id -> the LLM's timestamped breakdown of each reference video (cached per upload)."""
    videos = [r for r in refs if r.get("kind") == "video"]
    if not videos or mgr.analyst is None:
        return {}
    mgr.set_progress(job, 0.015, "Watching reference videos")
    out = {}
    for r in videos:
        text = await mgr.analyst.ensure(r["upload_id"])
        if text:
            out[r["upload_id"]] = text
    return out


async def _video_context(mgr: "JobManager", job: Job, refs: list[dict[str, Any]],
                         known: dict[str, str] | None = None) -> str:
    """Breakdowns of the reference videos, watched in full by the LLM, as context for the brief."""
    videos = [r for r in refs if r.get("kind") == "video"]
    if not videos or mgr.analyst is None:
        return ""
    texts = known if known else await _breakdowns(mgr, job, refs)
    items = []
    for r in videos:
        text = texts.get(r["upload_id"])
        if text:
            items.append((r["name"], r.get("duration_s"), text))
        else:
            log.info("job %s: no breakdown for video @%s; the brief uses OpenH3-IR's own frames", job.id, r["name"])
    return analysis.context_block(items)


async def _llm_reachable() -> bool:
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{config.LLM_BASE_URL}/models", headers=headers)
        return r.status_code == 200
    except Exception:
        return False


async def _llm_power(action: str) -> None:
    url = f"{config.LLM_ROOT_URL}/sleep?level=1" if action == "sleep" else f"{config.LLM_ROOT_URL}/wake_up"
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(url, headers=headers)
        log.info("LLM %s -> HTTP %s", action, r.status_code)
    except Exception as e:
        log.warning("LLM %s failed (ignored): %s", action, e)


async def run_upscale(mgr: "JobManager", job: Job, window_fn: WindowFn) -> None:
    parent = mgr.jobs.get(job.parent_id or "")
    if not parent or parent.status != "done":
        raise JobError("source draft is no longer available")
    src = config.OUTPUTS_DIR / f"{parent.id}.mp4"
    if not src.exists():
        raise JobError("source draft video is missing")
    if not config.MOCK:
        load_builder()

    mgr.set_progress(job, 0.005, "Preparing windows")
    info = await media.probe(src, count_frames=True)
    frames = info["frames"] or parent.frames
    if not frames:
        raise JobError("could not determine the draft's frame count")
    plans = media.plan_windows(frames)
    mgr.update(job, extra={**job.extra, "windows": plans, "source_frames": frames})
    log.info("upscale %s: %d frames -> windows %s", job.id, frames,
             ", ".join(f"[{p['start']},{p['end']}) drop={p['drop']} pad={p['pad']}" for p in plans))

    work = config.WORK_DIR / job.id
    work.mkdir(parents=True, exist_ok=True)
    n = len(plans)
    windows = []
    for i, plan in enumerate(plans):
        path = work / f"win_{i}.mp4"
        await media.extract_window(src, path, plan, info["has_audio"])
        windows.append(path)
        mgr.set_progress(job, 0.01 + 0.01 * (i + 1) / n)

    sleep_llm = config.SLEEP_LLM_DURING_UPSCALE and not config.MOCK
    if sleep_llm:
        await _llm_power("sleep")
    try:
        outs = []
        for i, path in enumerate(windows):
            mgr.set_progress(job, 0.02 + i / n * 0.88, f"Upscaling window {i + 1}/{n}")
            out = work / f"up_{i}.mp4"
            await window_fn(mgr, job, parent, i, n, path, out)
            if not out.exists():
                raise JobError(f"upscale window {i + 1}/{n} produced no file")
            outs.append(out)
    finally:
        if sleep_llm:
            await asyncio.shield(_llm_power("wake"))

    mgr.set_progress(job, 0.9, "Merging windows")
    merged = work / "merged.mp4"
    await media.merge_windows(outs, plans, src, info["has_audio"], merged, frames)
    dest = config.OUTPUTS_DIR / f"{job.id}.mp4"
    merged.replace(dest)
    mgr.set_progress(job, 0.98, "Saving")
    await finalize_output(mgr, job, dest)
