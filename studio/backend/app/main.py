"""H3 Studio backend: FastAPI app (run: venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8001)."""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field

from . import config, media
from .comfy import ComfyClient
from .db import Database
from .jobs import Broadcaster, JobManager, ValidationError, new_id, prepare_generate

config.setup_logging()
log = logging.getLogger("studio")


class State:
    db: Database
    comfy: ComfyClient
    bus: Broadcaster
    jobs: JobManager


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
            result = {"comfy": stats is not None, "llm": llm, "gpu": fabric and cuda}
            self._cache = (time.monotonic(), result)
            return result


health = Health()


# ---------------------------------------------------------------- app

@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    state.db = Database(config.DB_PATH)
    state.comfy = ComfyClient(config.COMFY_URL)
    state.bus = Broadcaster()
    state.jobs = JobManager(state.db, state.bus, state.comfy)
    await state.jobs.start()
    log.info("H3 Studio backend up: mode=%s comfy=%s llm=%s data=%s",
             "MOCK" if config.MOCK else "real", config.COMFY_URL, config.LLM_BASE_URL, config.DATA_DIR)
    try:
        yield
    finally:
        await state.jobs.stop()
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
        "llm_ready": h["llm"], "comfy_ready": h["comfy"], "gpu_ready": h["gpu"],
        "mock": config.MOCK,
    }


@app.get("/api/health")
async def get_health():
    h = await health.check()
    return {"ok": config.MOCK or (h["comfy"] and h["llm"] and h["gpu"]), **h, "mock": config.MOCK}


# ---------------------------------------------------------------- uploads

IMAGE_CODECS = {"png", "mjpeg", "webp", "bmp", "tiff", "gif", "jpegls", "jpeg2000", "av1", "hevc"}


def _upload_api(u: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": u["id"], "kind": u["kind"], "filename": u["filename"],
        "url": f"/media/uploads/{u['id']}.{u['ext']}",
        "thumb_url": f"/media/uploads/{u['id']}_thumb.jpg" if u["has_thumb"] else None,
        "width": u["width"], "height": u["height"], "duration_s": u["duration_s"],
    }


def _is_image(path: Path) -> bool:
    try:
        with Image.open(path) as im:
            im.verify()
        return True
    except Exception:
        return False


@app.post("/api/uploads")
async def create_upload(file: UploadFile = File(...)):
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
        "created_at": time.time(),
    }
    state.db.save_upload(record)
    log.info("upload %s: %s %s %.1f MB %sx%s dur=%s", uid, kind, filename, size / 2**20, width, height,
             record["duration_s"])
    return _upload_api(record)


# ---------------------------------------------------------------- jobs

class Reference(BaseModel):
    upload_id: str
    name: str | None = None


class GenerateRequest(BaseModel):
    prompt: str = ""
    enhance: bool = True
    duration_s: float = 8
    aspect: str = "auto"
    quality: str = "standard"
    takes: int = 1
    seed: int | None = None
    music: str = "auto"
    creativity: str = "balanced"
    shots: int | str = "auto"
    references: list[Reference] = Field(default_factory=list)
    start_frame: str | None = None
    end_frame: str | None = None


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
    try:
        resolved = prepare_generate(data, state.db)
    except ValidationError as e:
        raise HTTPException(400, str(e))
    jobs = state.jobs.create_drafts(data, resolved)
    return {"jobs": [state.jobs.to_api(j) for j in jobs]}


@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": state.jobs.list_drafts()}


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
    return state.jobs.to_api(job)


@app.delete("/api/jobs/{job_id}")
async def delete(job_id: str):
    await state.jobs.delete(_get_job(job_id))
    return {"ok": True}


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
