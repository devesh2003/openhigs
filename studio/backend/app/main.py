"""H3 Studio backend: FastAPI app (run: venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8001)."""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field

from . import agent_runner, agent_scope, chatgpt_auth, config, director_llm, confidential_brief, hosted, loras, media, settings
from .comfy import ComfyClient
from .db import Database
from . import analysis
from .analysis import VideoAnalyst
from .jobs import Broadcaster, JobManager, ValidationError, new_id, prepare_generate
from .cine import frame_routes
from .cine import routes as cine_routes
from .cine.service import CineService

config.setup_logging()
log = logging.getLogger("studio")


class State:
    db: Database
    comfy: ComfyClient
    bus: Broadcaster
    jobs: JobManager
    analyst: VideoAnalyst
    cine: CineService
    runs: agent_scope.Runs
    director: agent_runner.Runner


state = State()


# ---------------------------------------------------------------- health

class Health:
    TTL = 3.0

    def __init__(self) -> None:
        self._cache: tuple[float, dict[str, Any]] | None = None
        self._lock = asyncio.Lock()

    async def _llm(self) -> bool:
        headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.get(f"{config.LLM_BASE_URL}/models", headers=headers)
            return r.status_code == 200
        except Exception:
            return False

    async def _fabric_ok(self) -> bool:
        try:
            proc = await asyncio.create_subprocess_exec(
                "nvidia-smi", "-q", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), 8)
        except asyncio.TimeoutError:
            proc.kill()
            return False
        except Exception:
            return False
        if proc.returncode != 0:
            return False
        states = []
        in_fabric = False
        for line in out.decode(errors="replace").splitlines():
            stripped = line.strip()
            if stripped == "Fabric":
                in_fabric = True
            elif in_fabric and stripped.startswith("State"):
                states.append(stripped.split(":", 1)[1].strip())
                in_fabric = False
        return not any(s.lower() == "in progress" for s in states)

    async def check(self) -> dict[str, Any]:
        async with self._lock:
            if self._cache and time.monotonic() - self._cache[0] < self.TTL:
                return self._cache[1]
            stats, llm, fabric = await asyncio.gather(state.comfy.system_stats(), self._llm(), self._fabric_ok())
            cuda = bool(stats) and any(
                str(d.get("type", "")).lower() == "cuda" for d in (stats.get("devices") or []))
            result = {"comfy": stats is not None, "llm": llm, "gpu": fabric and cuda, "llm_model": "qwen",
                      "llm_local": llm}
            target = settings.remote("generate")
            if target and not config.MOCK:
                # The hosted model answers first and the local one backs it up, so either keeps the LLM up.
                remote = await hosted.reachable(target)
                result.update(llm_model=target["id"], llm_remote=remote, llm=remote or llm)
            self._cache = (time.monotonic(), result)
            return result

    def invalidate(self) -> None:
        self._cache = None


health = Health()


# ---------------------------------------------------------------- app

@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    state.db = Database(config.DB_PATH)
    state.comfy = ComfyClient(config.COMFY_URL)
    state.bus = Broadcaster()
    state.jobs = JobManager(state.db, state.bus, state.comfy)
    state.analyst = VideoAnalyst(state.db)
    state.jobs.analyst = state.analyst
    state.cine = CineService(state.db, state.jobs, state.bus, _upload_api)
    cine_routes.bind(state.cine)
    frame_routes.bind(state.cine)
    state.runs = agent_scope.Runs(state.db)
    agent_scope.bind(state.runs, state.cine, state.jobs)
    state.director = agent_runner.Runner(state.runs, state.cine, state.jobs, state.bus)
    state.director.recover()
    agent_runner.bind(state.director)
    state.director.start_scheduler()
    await state.analyst.start()
    await state.jobs.start()
    await state.cine.start()
    purger = asyncio.create_task(_purge_loop())
    log.info("H3 Studio backend up: mode=%s comfy=%s llm=%s data=%s",
             "MOCK" if config.MOCK else "real", config.COMFY_URL, config.LLM_BASE_URL, config.DATA_DIR)
    try:
        yield
    finally:
        purger.cancel()
        await state.director.shutdown()
        await state.cine.stop()
        await state.jobs.stop()
        await state.analyst.stop()
        await state.comfy.close()
        state.db.close()
        log.info("H3 Studio backend stopped")


app = FastAPI(title="H3 Studio", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    msgs = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", []) if x not in ("body",))
        msgs.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return JSONResponse({"detail": "Invalid request: " + "; ".join(msgs)}, status_code=400)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    t0 = time.monotonic()
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        log.info("%s %s -> %d (%.0f ms)", request.method, request.url.path, response.status_code,
                 (time.monotonic() - t0) * 1000)
    return response


app.middleware("http")(agent_scope.middleware)


@app.get("/api/config")
async def get_config():
    h = await health.check()
    return {
        "aspect_ratios": config.ASPECT_RATIOS,
        "draft_sizes": {k: list(v) for k, v in config.DRAFT_SIZES.items()},
        "legal_frames": config.LEGAL_FRAMES,
        "fps": config.FPS,
        "duration_range": list(config.DURATION_RANGE),
        "qualities": config.QUALITIES,
        "creativity": config.CREATIVITY,
        "limits": config.LIMITS,
        "upscale_resolutions": config.UPSCALE_RESOLUTIONS,
        "styles": config.styles(), "default_style": config.DEFAULT_STYLE, "shot_modes": config.SHOT_MODES,
        "llm_ready": h["llm"], "comfy_ready": h["comfy"], "gpu_ready": h["gpu"],
        "loras": await loras.available(), "lora_strength_range": list(loras.STRENGTH_RANGE),
        "mock": config.MOCK,
    }


@app.get("/api/settings")
async def get_settings():
    return settings.public()


@app.patch("/api/settings")
async def patch_settings(body: dict[str, Any]):
    try:
        settings.update(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    health.invalidate()
    return settings.public()


@app.get("/api/health")
async def get_health():
    h = await health.check()
    return {"ok": config.MOCK or (h["comfy"] and h["llm"] and h["gpu"]), **h, "mock": config.MOCK}


class ConfidentialCompose(BaseModel):
    system: str
    ask: str
    max_tokens: int = Field(20000, ge=1000, le=64000)


@app.post("/api/internal/confidential-brief")
async def confidential_brief_compose(body: ConfidentialCompose, request: Request):
    """The compose step of a confidential Generate compile, called by ComfyUI (h3studio_nodes).
    nginx forwards /api/ from outside with X-Forwarded-For, so only a local caller holding the
    LLM key gets past this."""
    if request.headers.get("x-forwarded-for") or \
            request.headers.get("authorization", "") != f"Bearer {config.LLM_API_KEY}":
        raise HTTPException(404, "Not Found")
    return await confidential_brief.compose(body.system, body.ask, body.max_tokens)


# ---------------------------------------------------------------- uploads

IMAGE_CODECS = {"png", "mjpeg", "webp", "bmp", "tiff", "gif", "jpegls", "jpeg2000", "av1", "hevc"}


def _asset_name(raw: str | None, fallback: str = "asset") -> str:
    stem = Path(raw or "").stem if raw and "." in raw else (raw or "")
    name = re.sub(r"[^a-z0-9_-]+", "-", stem.lower()).strip("-_")[:40].strip("-_")
    return name or fallback


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def _upload_api(u: dict[str, Any]) -> dict[str, Any]:
    clip = None
    if u.get("clip_start") is not None and u.get("clip_end") is not None:
        clip = {"start_s": u["clip_start"], "end_s": u["clip_end"]}
    return {
        "id": u["id"], "kind": u["kind"], "filename": u["filename"],
        "name": u.get("name") or _asset_name(u["filename"]),
        "url": f"/media/uploads/{u['id']}.{u['ext']}",
        "thumb_url": f"/media/uploads/{u['id']}_thumb.jpg" if u["has_thumb"] else None,
        "width": u["width"], "height": u["height"], "duration_s": u["duration_s"],
        "size": u.get("size"), "is_asset": bool(u.get("is_asset")), "source_id": u.get("source_id"),
        "clip": clip, "created_at": _iso(u.get("created_at")),
        "deleted_at": _iso(u.get("deleted_at")) if u.get("deleted_at") else None,
        "purge_at": _iso(u["deleted_at"] + TRASH_DAYS * 86400) if u.get("deleted_at") else None,
        "analysis": _analysis_api(u),
    }


def _analysis_api(u: dict[str, Any]) -> dict[str, Any] | None:
    """What the LLM saw when it watched a video (only clips short enough to be references)."""
    if not analysis.eligible(u):
        return None
    status = u.get("analysis_status") or "none"
    if status == "done" and u.get("analysis_version") != analysis.ANALYSIS_VERSION:
        status = "stale"
    return {"status": status, "text": u.get("analysis") if status in ("done", "stale") else None}


def _is_image(path: Path) -> bool:
    try:
        with Image.open(path) as im:
            im.verify()
        return True
    except Exception:
        return False


@app.post("/api/uploads")
async def create_upload(file: UploadFile = File(...)):
    return _upload_api(await _ingest(file, is_asset=False, name=None))


async def _ingest(file: UploadFile, *, is_asset: bool, name: str | None) -> dict[str, Any]:
    filename = Path(file.filename or "upload").name[:200] or "upload"
    ext = Path(filename).suffix.lower().lstrip(".")
    if not re.fullmatch(r"[a-z0-9]{1,5}", ext or ""):
        guessed = mimetypes.guess_extension(file.content_type or "") or ""
        ext = guessed.lstrip(".") or "bin"
    uid = new_id("u")
    dest = config.UPLOADS_DIR / f"{uid}.{ext}"
    thumb = config.UPLOADS_DIR / f"{uid}_thumb.jpg"
    size = 0
    try:
        with open(dest, "wb") as fh:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > config.MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"File is too large (max {config.MAX_UPLOAD_BYTES // 2**20} MB).")
                fh.write(chunk)
        if size == 0:
            raise HTTPException(400, "Uploaded file is empty.")

        kind, width, height, duration, has_thumb = None, None, None, None, False
        if await asyncio.to_thread(_is_image, dest):
            kind = "image"
            width, height = await asyncio.to_thread(media.image_thumb_sync, dest, thumb)
            has_thumb = True
        else:
            try:
                info = await media.probe(dest)
            except Exception as e:
                log.info("ffprobe rejected upload %s: %s", filename, e)
                raise HTTPException(400, f"Unsupported file type: {filename}")
            is_still = info["has_video"] and (
                info["format"] in ("image2", "png_pipe", "jpeg_pipe", "webp_pipe", "bmp_pipe", "tiff_pipe")
                or (info["video_codec"] in IMAGE_CODECS and (info["frames"] or 0) <= 1 and not info["has_audio"]
                    and not info["duration"]))
            if is_still:
                kind = "image"
            elif info["has_video"]:
                kind = "video"
                duration = info["duration"]
            elif info["has_audio"]:
                kind = "audio"
                duration = info["duration"]
            else:
                raise HTTPException(400, f"Unsupported file type: {filename}")
            width, height = info["width"], info["height"]
            if kind in ("image", "video"):
                try:
                    await media.video_thumb(dest, thumb)
                    has_thumb = True
                except media.MediaError as e:
                    log.warning("thumbnail failed for %s: %s", uid, e)
    except BaseException:
        dest.unlink(missing_ok=True)
        thumb.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    record = {
        "id": uid, "kind": kind, "filename": filename, "ext": ext, "mime": file.content_type,
        "size": size, "width": width, "height": height,
        "duration_s": round(duration, 3) if duration else None, "has_thumb": int(has_thumb),
        "created_at": time.time(), "is_asset": int(is_asset),
        "name": _asset_name(name or filename),
    }
    state.db.save_upload(record)
    log.info("upload %s: %s %.1f MB %sx%s dur=%s asset=%s", uid, kind, size / 2**20, width, height,
             record["duration_s"], is_asset)
    state.analyst.schedule(uid)
    return state.db.get_upload(uid) or record


# ---------------------------------------------------------------- assets

def _get_upload(upload_id: str) -> dict[str, Any]:
    up = state.db.get_upload(upload_id)
    if not up:
        raise HTTPException(404, f"Asset {upload_id} not found")
    return up


def _active_job_uses(upload_id: str) -> bool:
    for job in state.jobs.jobs.values():
        if job.status not in ("queued", "running"):
            continue
        x = job.extra or {}
        used = {r.get("upload_id") for r in x.get("refs", [])} | {x.get("start_frame"), x.get("end_frame")}
        if upload_id in used:
            return True
    return False


class AssetPatch(BaseModel):
    name: str


class ClipRequest(BaseModel):
    source_id: str
    start_s: float
    end_s: float
    save_as_asset: bool = True
    name: str | None = None


@app.get("/api/assets")
async def list_assets(kind: str | None = None, trash: bool = False):
    if kind and kind not in ("image", "video", "audio"):
        raise HTTPException(400, "kind must be image, video or audio")
    return {"assets": [_upload_api(u) for u in state.db.list_assets(kind, trash=trash)]}


@app.post("/api/assets")
async def create_asset(file: UploadFile = File(...), name: str | None = Form(None)):
    return _upload_api(await _ingest(file, is_asset=True, name=name))


@app.patch("/api/assets/{upload_id}")
async def rename_asset(upload_id: str, body: AssetPatch):
    _get_upload(upload_id)
    if not re.search(r"[a-z0-9]", body.name.lower()):
        raise HTTPException(400, "Names need at least one letter or digit.")
    state.db.update_upload(upload_id, name=_asset_name(body.name))
    return _upload_api(_get_upload(upload_id))


@app.post("/api/assets/{upload_id}/analyze")
async def analyze_asset(upload_id: str):
    up = _get_upload(upload_id)
    if not analysis.eligible(up):
        raise HTTPException(400, "Only videos of 2-15 s (reference length) are analysed; clip it first.")
    state.analyst.schedule(upload_id, force=True)
    return _upload_api(_get_upload(upload_id))


@app.post("/api/assets/{upload_id}/save")
async def save_asset(upload_id: str):
    _get_upload(upload_id)
    state.db.update_upload(upload_id, is_asset=1)
    return _upload_api(_get_upload(upload_id))


@app.delete("/api/assets/{upload_id}")
async def delete_asset(upload_id: str, purge: bool = False):
    """Moves an asset to the trash (restorable for TRASH_DAYS); purge=true deletes it for good."""
    up = _get_upload(upload_id)
    if _active_job_uses(upload_id):
        raise HTTPException(409, "This asset is used by a queued or running generation; delete it after it finishes.")
    if purge:
        _purge_upload(up)
    elif not up.get("deleted_at"):
        state.db.update_upload(upload_id, deleted_at=time.time())
    return {"ok": True}


@app.post("/api/assets/{upload_id}/restore")
async def restore_asset(upload_id: str):
    _get_upload(upload_id)
    state.db.update_upload(upload_id, deleted_at=None)
    return _upload_api(_get_upload(upload_id))


TRASH_DAYS = 7


def _purge_upload(up: dict[str, Any]) -> None:
    (config.UPLOADS_DIR / f"{up['id']}.{up['ext']}").unlink(missing_ok=True)
    (config.UPLOADS_DIR / f"{up['id']}_thumb.jpg").unlink(missing_ok=True)
    state.db.delete_upload(up["id"])
    state.cine.forget_upload(up["id"])


async def _purge_loop() -> None:
    while True:
        try:
            purge_trash()
        except Exception:  # never let the sweep take the app down
            log.exception("trash sweep failed")
        await asyncio.sleep(3600)


def purge_trash() -> None:
    for up in state.db.trashed_before(time.time() - TRASH_DAYS * 86400):
        if not _active_job_uses(up["id"]):
            log.info("trash: deleting %s (%s) for good", up["id"], up.get("name") or up.get("filename"))
            _purge_upload(up)


# Long side capped at 1920, even dimensions, 24 fps (H3 reads reference video as 24 fps).
CLIP_VIDEO_FILTER = ("fps=24,scale='if(gte(iw,ih),min(1920,iw),-2)':'if(gte(iw,ih),-2,min(1920,ih))',"
                     "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1")


@app.post("/api/clip")
async def create_clip(req: ClipRequest):
    src = _get_upload(req.source_id)
    if src["kind"] not in ("video", "audio"):
        raise HTTPException(400, "Only video and audio can be clipped.")
    src_path = config.UPLOADS_DIR / f"{src['id']}.{src['ext']}"
    src_dur = src["duration_s"]
    if not src_dur:
        try:
            src_dur = (await media.probe(src_path))["duration"]
        except media.MediaError as e:
            raise HTTPException(400, f"Cannot read the source media: {e}")
    start, end = float(req.start_s), float(req.end_s)
    rmin, rmax = config.REF_MEDIA_SECONDS
    length = end - start
    if start < 0 or end <= start:
        raise HTTPException(400, "The clip must end after it starts.")
    if src_dur and end > src_dur + 0.05:
        raise HTTPException(400, f"The clip ends at {end:.2f} s but the source is only {src_dur:.2f} s long.")
    if not (rmin - 1e-6 <= length <= rmax + 1e-6):
        raise HTTPException(400, f"Clips must be {rmin:g}-{rmax:g} s long (this one is {length:.2f} s).")

    uid = new_id("u")
    is_video = src["kind"] == "video"
    ext = "mp4" if is_video else "m4a"
    dest = config.UPLOADS_DIR / f"{uid}.{ext}"
    thumb = config.UPLOADS_DIR / f"{uid}_thumb.jpg"
    cmd = [config.FFMPEG, "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(src_path), "-t", f"{length:.3f}"]
    if is_video:
        cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-vf", CLIP_VIDEO_FILTER,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(dest)]
    else:
        cmd += ["-map", "0:a:0", "-vn", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(dest)]
    try:
        await media.run(cmd, timeout=600)
        info = await media.probe(dest)
        has_thumb = False
        if is_video:
            await media.video_thumb(dest, thumb)
            has_thumb = True
    except media.MediaError as e:
        dest.unlink(missing_ok=True)
        thumb.unlink(missing_ok=True)
        log.warning("clip of %s failed: %s", src["id"], e)
        raise HTTPException(500, f"Clipping failed: {e}")

    base_name = src.get("name") or _asset_name(src["filename"])
    record = {
        "id": uid, "kind": src["kind"], "filename": f"{Path(src['filename'] or 'clip').stem}_clip.{ext}",
        "ext": ext, "mime": "video/mp4" if is_video else "audio/mp4", "size": dest.stat().st_size,
        "width": info["width"], "height": info["height"],
        "duration_s": round(info["duration"], 3) if info["duration"] else round(length, 3),
        "has_thumb": int(has_thumb), "created_at": time.time(), "is_asset": int(req.save_as_asset),
        "name": _asset_name(req.name or f"{base_name}-clip"), "source_id": src["id"],
        "clip_start": round(start, 3), "clip_end": round(end, 3),
    }
    state.db.save_upload(record)
    log.info("clip %s from %s: %.2f-%.2f s asset=%s", uid, src["id"], start, end, req.save_as_asset)
    state.analyst.schedule(uid)
    return _upload_api(state.db.get_upload(uid) or record)


# ---------------------------------------------------------------- jobs

class Reference(BaseModel):
    upload_id: str
    name: str | None = None
    role: str | None = None          # jobs.REF_ROLES; None = inferred from the prompt
    replaces: str | None = None      # replacement_subject only: who in the edited clip it replaces


class GenerateRequest(BaseModel):
    prompt: str = ""
    enhance: bool = True
    duration_s: float = 8
    aspect: str = "auto"
    quality: str = "standard"
    takes: int = 1
    seed: int | None = None
    music: str = "auto"
    creativity: str = "bold"
    shots: int | str = "auto"
    style: str | None = None
    references: list[Reference] = Field(default_factory=list)
    start_frame: str | None = None
    end_frame: str | None = None
    lora: str | None = None          # a style LoRA from /api/config "loras"
    lora_strength: float = loras.DEFAULT_STRENGTH


class InpaintRequest(BaseModel):
    video: str                       # upload id of the source clip
    start_s: float = 0
    end_s: float | None = None
    mask: str                        # PNG data URL painted over the source frame, opaque/white = replace
    prompt: str = ""
    references: list[Reference] = Field(default_factory=list)
    quality: str = "standard"
    strength: float = 1.0
    keep_outside: bool = True
    keep_audio: bool = True
    follow_motion: bool = False      # the new subject keeps the old one's movement (edges of the source)
    seed: int | None = None
    lora: str | None = None
    lora_strength: float = loras.DEFAULT_STRENGTH


class UpscaleRequest(BaseModel):
    resolution: str = "2k"


def _get_job(job_id: str):
    job = state.jobs.jobs.get(job_id)
    if not job:
        raise HTTPException(404, f"Job {job_id} not found")
    return job


@app.post("/api/generate")
async def generate(req: GenerateRequest):
    data = req.model_dump()
    problem = await loras.check(data.get("lora"), data.get("lora_strength"))
    if problem:
        raise HTTPException(400, problem)
    try:
        resolved = prepare_generate(data, state.db)
    except ValidationError as e:
        raise HTTPException(400, str(e))
    jobs = state.jobs.create_drafts(data, resolved)
    return {"jobs": [state.jobs.to_api(j) for j in jobs]}


@app.post("/api/inpaint")
async def inpaint_job(req: InpaintRequest):
    from . import inpaint
    data = req.model_dump()
    problem = await loras.check(data.get("lora"), data.get("lora_strength"))
    if problem:
        raise HTTPException(400, problem)
    try:
        job = inpaint.create(state.jobs, inpaint.prepare(data, state.db))
    except ValidationError as e:
        raise HTTPException(400, str(e))
    return {"jobs": [state.jobs.to_api(job)]}


@app.get("/api/inpaint/trail")
async def inpaint_trail(video: str, start: float = 0, end: float = 0):
    """Every frame of the selection averaged into one still: the ghost of everything that moves, to paint over."""
    up = _get_upload(video)
    if up["kind"] != "video":
        raise HTTPException(400, "Not a video.")
    start = max(0.0, start)
    length = max(0.5, min(15.0, (end or start + 5) - start))
    out = config.WORK_DIR / "trails" / f"{up['id']}_{start:.2f}_{length:.2f}.jpg"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        n = max(2, min(40, int(length * 3)))
        try:
            await media.run([config.FFMPEG, "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
                             "-i", str(config.UPLOADS_DIR / f"{up['id']}.{up['ext']}"), "-an",
                             "-vf", f"fps={n / length:.4f},tmix=frames={n}", "-update", "1", "-q:v", "3", str(out)],
                            timeout=120)
        except Exception as e:
            raise HTTPException(500, f"Could not build the movement preview: {e}")
    return FileResponse(out, media_type="image/jpeg")


@app.post("/api/jobs/{job_id}/again")
async def again(job_id: str):
    """The same draft or inpaint once more with a new seed."""
    src = _get_job(job_id)
    if src.kind != "draft":
        raise HTTPException(400, "Only generations can be run again.")
    job = state.jobs.again(src)
    return {"jobs": [state.jobs.to_api(job)]}


@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": state.jobs.list_drafts()}


@app.get("/api/queue")
async def queue_counts():
    """Counts only (every job kind, studio takes included): used by deploy and GPU-sharing checks."""
    jobs = list(state.jobs.jobs.values())
    return {"queued": sum(1 for j in jobs if j.status == "queued"),
            "running": sum(1 for j in jobs if j.status == "running")}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    return state.jobs.to_api(_get_job(job_id))


@app.post("/api/jobs/{job_id}/upscale")
async def upscale(job_id: str, req: UpscaleRequest):
    parent = _get_job(job_id)
    try:
        job = state.jobs.create_upscale(parent, req.resolution)
    except ValidationError as e:
        raise HTTPException(400, str(e))
    return state.jobs.to_api(job)


@app.post("/api/jobs/{job_id}/cancel")
async def cancel(job_id: str):
    job = await state.jobs.cancel(_get_job(job_id))
    if (job.extra or {}).get("scope") == "studio" and job.extra.get("clip_id"):
        try:
            state.cine._release_cancelled(job.extra["clip_id"])
        except Exception as e:  # the clip may be gone; the cancel itself succeeded
            log.warning("release after cancel of %s: %s", job_id, e)
    return state.jobs.to_api(job)


@app.delete("/api/jobs/{job_id}")
async def delete(job_id: str):
    await state.jobs.delete(_get_job(job_id))
    return {"ok": True}


app.include_router(cine_routes.router)
app.include_router(frame_routes.router)
app.include_router(agent_runner.router)
app.include_router(director_llm.router)
app.include_router(chatgpt_auth.router)


# ---------------------------------------------------------------- websocket

@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    q = state.bus.register(ws)
    for job in list(state.jobs.jobs.values()):
        if job.status in ("queued", "running"):
            state.bus.publish({"type": "job", "job": state.jobs.to_api(job)})

    async def writer() -> None:
        while True:
            await ws.send_text(await q.get())

    wt = asyncio.create_task(writer())
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        state.bus.unregister(ws)
        wt.cancel()


# ---------------------------------------------------------------- static

config.ensure_dirs()
app.mount("/media/uploads", StaticFiles(directory=config.UPLOADS_DIR), name="uploads")
app.mount("/media/outputs", StaticFiles(directory=config.OUTPUTS_DIR), name="outputs")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa(full_path: str):
    if full_path.startswith(("api/", "media/")) or full_path in ("api", "ws"):
        raise HTTPException(404, "Not found")
    dist = config.FRONTEND_DIST.resolve()
    index = dist / "index.html"
    if not index.exists():
        raise HTTPException(404, "Frontend not built")
    if full_path:
        candidate = (dist / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(dist):
            headers = {"Cache-Control": "public, max-age=31536000, immutable"} if "/assets/" in f"/{full_path}" else {}
            return FileResponse(candidate, headers=headers)
        if "." in full_path.rsplit("/", 1)[-1]:
            raise HTTPException(404, "Not found")
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
