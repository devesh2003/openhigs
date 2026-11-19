"""Job model, request validation, single-worker queue and websocket broadcasting."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import secrets
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import WebSocket

from . import config
from .db import JOB_COLUMNS, Database

log = logging.getLogger("studio.jobs")

TERMINAL = ("done", "error", "cancelled")
PROGRESS_INTERVAL = 0.25  # max ~4 progress pushes per second per job
# What each attached file is for (OpenH3-IR tray roles); empty = inferred from the prompt at render time.
REF_ROLES = {
    "image": ("subject", "environment", "style", "placed_subject", "replacement_subject"),
    "video": ("subject", "structure", "edit_source", "continuation_source"),
    "audio": ("bgm", "music_style", "beat_reference", "sfx", "voice_timbre"),
}


class JobError(Exception):
    """Expected failure with a user-readable message."""


class ValidationError(Exception):
    """Invalid generate/upscale request (-> HTTP 400)."""


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Job:
    id: str
    kind: str
    status: str = "queued"
    parent_id: str | None = None
    progress: float = 0.0
    stage: str | None = "Queued"
    params: dict[str, Any] = field(default_factory=dict)
    brief: str | None = None
    seed: int | None = None
    width: int | None = None
    height: int | None = None
    frames: int | None = None
    duration_s: float | None = None
    video_url: str | None = None
    thumb_url: str | None = None
    resolution: str | None = None
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    cancel_requested: bool = False

    def to_db(self) -> dict[str, Any]:
        return {c: getattr(self, c) for c in JOB_COLUMNS}

    @classmethod
    def from_db(cls, d: dict[str, Any]) -> "Job":
        job = cls(**{c: d.get(c) for c in JOB_COLUMNS})
        job.progress = job.progress or 0.0
        return job


# ---------------------------------------------------------------- generate validation

def snap_frames(duration_s: float) -> int:
    for f in config.LEGAL_FRAMES:
        if f / config.FPS >= duration_s - 1e-9:
            return f
    return config.LEGAL_FRAMES[-1]


def nearest_aspect(width: int, height: int) -> str:
    ratio = math.log(width / height)
    return min(config.DRAFT_SIZES, key=lambda a: abs(math.log(_aspect_value(a)) - ratio))


def _aspect_value(aspect: str) -> float:
    a, b = aspect.split(":")
    return int(a) / int(b)


def _clean_name(raw: str | None, fallback: str) -> str:
    name = (raw or "").strip().lstrip("@").strip()
    if not name:
        stem = fallback.rsplit(".", 1)[0]
        name = re.sub(r"[^A-Za-z0-9_\-]+", "_", stem).strip("_").lower()
    return name or "ref"


def prepare_generate(req: dict[str, Any], db: Database) -> dict[str, Any]:
    """Validate a generate request; returns resolved settings shared by all takes."""
    prompt = req.get("prompt") or ""
    if not prompt.strip() and not req.get("start_frame"):
        raise ValidationError("Prompt is empty.")
    lo, hi = config.DURATION_RANGE
    duration = req.get("duration_s")
    if not isinstance(duration, (int, float)) or not (lo <= duration <= hi):
        raise ValidationError(f"Duration must be between {lo} and {hi} seconds.")
    if req.get("aspect") not in config.ASPECT_RATIOS:
        raise ValidationError(f"Unknown aspect ratio '{req.get('aspect')}'.")
    if req.get("quality") not in config.QUALITY_STEPS:
        raise ValidationError(f"Unknown quality '{req.get('quality')}'.")
    if req.get("creativity") not in config.CREATIVITY:
        raise ValidationError(f"Unknown creativity '{req.get('creativity')}'.")
    if req.get("music") not in config.MUSIC:
        raise ValidationError(f"Music must be one of {config.MUSIC}.")
    takes = req.get("takes")
    if not isinstance(takes, int) or not (1 <= takes <= config.LIMITS["takes"]):
        raise ValidationError(f"Takes must be between 1 and {config.LIMITS['takes']}.")
    shots = req.get("shots")
    if isinstance(shots, str) and shots.strip().isdigit():
        shots = int(shots)
    if shots not in config.SHOT_MODES and not (
            isinstance(shots, int) and not isinstance(shots, bool) and 1 <= shots <= 10):
        raise ValidationError("Shots must be 'auto', 'writer' or an integer from 1 to 10.")
    style = req.get("style") or config.DEFAULT_STYLE
    if style != "none" and style not in {s["id"] for s in config.styles()}:
        raise ValidationError(f"Unknown style '{style}'.")
    seed = req.get("seed")
    if seed is not None and (not isinstance(seed, int) or seed < 0):
        raise ValidationError("Seed must be a non-negative integer or null.")

    refs: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for i, ref in enumerate(req.get("references") or []):
        uid = ref.get("upload_id")
        up = db.get_upload(uid) if uid else None
        if not up:
            raise ValidationError(f"Reference #{i + 1}: upload '{uid}' not found (re-upload the file).")
        name = _clean_name(ref.get("name"), up["filename"] or uid)
        base, n = name, 2
        while name.lower() in used_names:
            name, n = f"{base}_{n}", n + 1
        used_names.add(name.lower())
        role = (ref.get("role") or "").strip()
        allowed = REF_ROLES[up["kind"]]
        if role and role not in allowed:
            raise ValidationError(f"Reference '@{name}' can't be used as '{role}' (a {up['kind']} is one of: "
                                  f"{', '.join(allowed)}).")
        refs.append({"upload_id": uid, "name": name, "kind": up["kind"], "ext": up["ext"],
                     "width": up["width"], "height": up["height"], "duration_s": up["duration_s"],
                     "filename": up["filename"], "role": role,
                     "replaces": (ref.get("replaces") or "").strip()[:120] if role == "replacement_subject" else ""})
    if sum(1 for r in refs if r["role"] == "edit_source") > 1:
        raise ValidationError("Only one video can be the clip being edited.")

    counts = {k: sum(1 for r in refs if r["kind"] == k) for k in ("image", "video", "audio")}
    for kind, key in (("image", "images"), ("video", "videos"), ("audio", "audios")):
        if counts[kind] > config.LIMITS[key]:
            raise ValidationError(f"Too many {kind} references: {counts[kind]} (max {config.LIMITS[key]}).")
    if len(refs) > config.LIMITS["total"]:
        raise ValidationError(f"Too many references: {len(refs)} (max {config.LIMITS['total']} in total).")
    rmin, rmax = config.REF_MEDIA_SECONDS
    for kind in ("video", "audio"):
        total = 0.0
        for r in refs:
            if r["kind"] != kind:
                continue
            d = r["duration_s"] or 0.0
            if not (rmin <= d <= rmax + 0.05):
                raise ValidationError(
                    f"{kind.capitalize()} reference '@{r['name']}' is {d:.1f} s; each {kind} must be "
                    f"{rmin:g}-{rmax:g} s long.")
            total += d
        if total > config.REF_MEDIA_TOTAL_SECONDS + 0.05:
            raise ValidationError(
                f"{kind.capitalize()} references total {total:.1f} s; the limit is "
                f"{config.REF_MEDIA_TOTAL_SECONDS:g} s per type.")

    frame_uploads: dict[str, dict[str, Any] | None] = {}
    for key in ("start_frame", "end_frame"):
        uid = req.get(key)
        if not uid:
            frame_uploads[key] = None
            continue
        up = db.get_upload(uid)
        if not up:
            raise ValidationError(f"{key.replace('_', ' ').capitalize()} upload '{uid}' not found.")
        if up["kind"] != "image":
            raise ValidationError(f"{key.replace('_', ' ').capitalize()} must be an image.")
        frame_uploads[key] = up
    if refs and (frame_uploads["start_frame"] or frame_uploads["end_frame"]):
        raise ValidationError("Start/end frames cannot be combined with @references "
                              "(H3's frame mode takes no reference pictures, clips or sounds).")

    aspect = req["aspect"]
    if aspect == "auto":
        first_img = next((r for r in refs if r["kind"] == "image" and r["width"] and r["height"]), None)
        src = first_img or frame_uploads.get("start_frame")
        aspect = nearest_aspect(src["width"], src["height"]) if src and src.get("width") else "16:9"
    width, height = config.DRAFT_SIZES[aspect]
    frames = snap_frames(float(duration))
    return {
        "aspect": aspect, "width": width, "height": height, "frames": frames,
        "steps": config.QUALITY_STEPS[req["quality"]], "shots": shots, "style": style, "refs": refs,
        "start_frame": (frame_uploads["start_frame"] or {}).get("id"),
        "start_frame_ext": (frame_uploads["start_frame"] or {}).get("ext"),
        "end_frame": (frame_uploads["end_frame"] or {}).get("id"),
        "end_frame_ext": (frame_uploads["end_frame"] or {}).get("ext"),
    }


# ---------------------------------------------------------------- broadcasting

class Broadcaster:
    def __init__(self) -> None:
        self.clients: dict[WebSocket, asyncio.Queue[str]] = {}
        self._last: dict[str, float] = {}
        self._pending: dict[str, asyncio.TimerHandle] = {}
        self.render: Callable[[str], dict[str, Any] | None] = lambda _id: None

    def register(self, ws: WebSocket) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=2000)
        self.clients[ws] = q
        return q

    def unregister(self, ws: WebSocket) -> None:
        self.clients.pop(ws, None)

    def publish(self, message: dict[str, Any]) -> None:
        text = json.dumps(message)
        for ws, q in list(self.clients.items()):
            try:
                q.put_nowait(text)
            except asyncio.QueueFull:
                log.warning("websocket client too slow; dropping it")
                self.clients.pop(ws, None)

    def notify(self, job_id: str, force: bool = False) -> None:
        now = time.monotonic()
        pending = self._pending.get(job_id)
        if not force and pending is not None:
            return  # a flush is already scheduled and will send the latest state
        if force or now - self._last.get(job_id, 0.0) >= PROGRESS_INTERVAL:
            if pending is not None:
                pending.cancel()
                self._pending.pop(job_id, None)
            self._send(job_id)
        else:
            delay = PROGRESS_INTERVAL - (now - self._last.get(job_id, 0.0))
            self._pending[job_id] = asyncio.get_running_loop().call_later(delay, self._flush, job_id)

    def _flush(self, job_id: str) -> None:
        self._pending.pop(job_id, None)
        self._send(job_id)

    def _send(self, job_id: str) -> None:
        self._last[job_id] = time.monotonic()
        job = self.render(job_id)
        if job is not None:
            self.publish({"type": "job", "job": job})

    def forget(self, job_id: str) -> None:
        h = self._pending.pop(job_id, None)
        if h:
            h.cancel()
        self._last.pop(job_id, None)


# ---------------------------------------------------------------- manager

class JobManager:
    def __init__(self, db: Database, broadcaster: Broadcaster, comfy: Any):
        self.db = db
        self.bus = broadcaster
        self.comfy = comfy
        self.analyst: Any = None
        self.jobs: dict[str, Job] = {}
        self.queue: list[str] = []
        # Called with a job after it reaches a terminal state (done, error, cancelled).
        self.listeners: list[Callable[[Job], None]] = []
        self.loaded_checkpoint: str | None = None
        self.current: str | None = None
        self.current_task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._stopping = False
        broadcaster.render = self._render

    # lifecycle
    async def start(self) -> None:
        now = time.time()
        for row in self.db.load_jobs():
            job = Job.from_db(row)
            self.jobs[job.id] = job
            if job.status == "running":
                # the process died mid-render (no clean shutdown): run it again rather than fail it
                job.status, job.stage, job.progress, job.started_at = "queued", "Queued", 0.0, None
                self.db.save_job(job.to_db())
                log.info("job %s was running at shutdown -> queued again", job.id)
        for job in sorted(self.jobs.values(), key=lambda j: j.created_at):
            if job.status == "queued":
                self.queue.append(job.id)
        if self.queue:
            log.info("re-queued %d job(s) from previous run", len(self.queue))
        self._worker = asyncio.create_task(self._work_loop(), name="job-worker")

    async def stop(self) -> None:
        self._stopping = True
        if self.current_task:
            self.current_task.cancel()
            await asyncio.wait({self.current_task}, timeout=10)
        if self._worker:
            self._worker.cancel()
            await asyncio.wait({self._worker}, timeout=5)

    # scheduling
    @staticmethod
    def priority(job: Job) -> int:
        """0 = interactive (generator), 1 = studio batch renders."""
        return int((job.extra or {}).get("priority") or 0)

    def ordered_queue(self) -> list[str]:
        """Interactive jobs first, FIFO. Within studio batches, jobs for the checkpoint already in
        VRAM go first so a switch (tens of GB) happens once per batch rather than once per clip."""
        order = {jid: i for i, jid in enumerate(self.queue)}

        def key(jid: str) -> tuple[int, int, int]:
            job = self.jobs.get(jid)
            if job is None:
                return (9, 0, order[jid])
            pri = self.priority(job)
            switch = 0 if pri == 0 or (job.extra or {}).get("checkpoint") in (None, self.loaded_checkpoint) else 1
            return (pri, switch, order[jid])

        return sorted(self.queue, key=key)

    # serialization
    def queue_position(self, job: Job) -> int:
        if job.status != "queued" or job.id not in self.queue:
            return 0
        return self.ordered_queue().index(job.id) + (1 if self.current else 0)

    def children(self, job: Job) -> list[Job]:
        return sorted((j for j in self.jobs.values() if j.parent_id == job.id), key=lambda j: j.created_at)

    def to_api(self, job: Job) -> dict[str, Any]:
        if job.started_at:
            elapsed = (job.finished_at or time.time()) - job.started_at
        else:
            elapsed = 0.0
        return {
            "id": job.id, "kind": job.kind, "parent_id": job.parent_id, "status": job.status,
            "progress": round(job.progress, 4), "stage": job.stage,
            "queue_position": self.queue_position(job), "params": job.params, "brief": job.brief,
            "seed": job.seed, "width": job.width, "height": job.height, "frames": job.frames,
            "duration_s": job.duration_s, "video_url": job.video_url, "thumb_url": job.thumb_url,
            "resolution": job.resolution, "error": job.error, "created_at": iso(job.created_at),
            "finished_at": iso(job.finished_at), "elapsed_s": round(max(0.0, elapsed), 1),
            "upscales": [
                {"resolution": c.resolution, "job_id": c.id, "status": c.status,
                 "progress": round(c.progress, 4), "video_url": c.video_url}
                for c in self.children(job)
            ] if job.kind in ("draft", "clip") else [],
            "ref_roles": [{"name": r["name"], "role": r.get("role") or "", "replaces": r.get("replaces") or ""}
                          for r in (job.extra or {}).get("refs") or [] if r.get("role")] if job.kind == "draft" else [],
            **self._studio_fields(job),
        }

    @staticmethod
    def _studio_fields(job: Job) -> dict[str, Any]:
        x = job.extra or {}
        if x.get("scope") != "studio":
            return {}
        return {"scope": "studio", "clip_id": x.get("clip_id"), "take": x.get("take")}

    def _render(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return self.to_api(job) if job else None

    def list_drafts(self) -> list[dict[str, Any]]:
        drafts = [j for j in self.jobs.values() if j.kind == "draft"]
        drafts.sort(key=lambda j: j.created_at, reverse=True)
        return [self.to_api(j) for j in drafts]

    # mutation
    def update(self, job: Job, force: bool = False, **fields: Any) -> None:
        for k, v in fields.items():
            setattr(job, k, v)
        if job.id not in self.jobs:
            return  # deleted while running
        force = force or "status" in fields
        self.db.save_job(job.to_db())
        self.bus.notify(job.id, force=force)
        if job.parent_id and job.parent_id in self.jobs:
            self.bus.notify(job.parent_id, force=force)

    def set_progress(self, job: Job, progress: float, stage: str | None = None) -> None:
        fields: dict[str, Any] = {"progress": max(job.progress, min(progress, 0.999))}
        if stage is not None:
            fields["stage"] = stage
        self.update(job, **fields)

    def _notify_queued(self) -> None:
        for jid in self.queue:
            self.bus.notify(jid, force=True)

    def enqueue(self, job: Job) -> None:
        self._enqueue(job)

    def _notify_listeners(self, job: Job) -> None:
        for fn in list(self.listeners):
            try:
                fn(job)
            except Exception:
                log.exception("job listener failed for %s", job.id)

    def _enqueue(self, job: Job) -> None:
        self.jobs[job.id] = job
        self.queue.append(job.id)
        self.db.save_job(job.to_db())
        self.bus.notify(job.id, force=True)
        if job.parent_id:
            self.bus.notify(job.parent_id, force=True)
        self._wake.set()

    def create_drafts(self, req: dict[str, Any], resolved: dict[str, Any]) -> list[Job]:
        jobs = []
        base_seed = req.get("seed")
        for i in range(req["takes"]):
            seed = base_seed + i if base_seed is not None else random.randint(0, 2**31 - 1)
            job = Job(
                id=new_id("j"), kind="draft", params=dict(req), seed=seed,
                width=resolved["width"], height=resolved["height"], frames=resolved["frames"],
                duration_s=round(resolved["frames"] / config.FPS, 4),
                resolution=f"{min(resolved['width'], resolved['height'])}p",
                extra={**resolved, "take": i + 1, "takes": req["takes"]},
            )
            self._enqueue(job)
            jobs.append(job)
            log.info("queued draft %s take %d/%d seed=%d %dx%d %d frames", job.id, i + 1, req["takes"],
                     seed, job.width, job.height, job.frames)
        return jobs

    def again(self, src: Job) -> Job:
        """A copy of a draft with a new seed: same params, references, roles and (for inpaints) mask."""
        extra = {k: v for k, v in (src.extra or {}).items() if k not in ("prompt_id", "roles_by")}
        job = Job(id=new_id("j"), kind="draft", params=dict(src.params), seed=random.randint(0, 2**31 - 1),
                  width=src.width, height=src.height, frames=src.frames, duration_s=src.duration_s,
                  resolution=src.resolution, extra={**extra, "take": 1, "takes": 1})
        self._enqueue(job)
        return job

    def create_upscale(self, parent: Job, resolution: str) -> Job:
        if resolution not in config.UPSCALE_RESOLUTIONS:
            raise ValidationError(f"Resolution must be one of {config.UPSCALE_RESOLUTIONS}.")
        if parent.kind not in ("draft", "clip"):
            raise ValidationError("Only drafts and studio takes can be upscaled.")
        if parent.status != "done":
            raise ValidationError("The draft must finish before it can be upscaled.")
        for c in self.children(parent):
            if c.resolution == resolution and c.status in ("queued", "running", "done"):
                return c
        aspect = parent.extra.get("aspect") or nearest_aspect(parent.width or 16, parent.height or 9)
        tw, th = config.UPSCALE_SIZES[resolution].get(aspect, config.UPSCALE_SIZES[resolution]["16:9"])
        job = Job(
            id=new_id("j"), kind="upscale", parent_id=parent.id,
            params={"resolution": resolution, "prompt": parent.params.get("prompt")},
            brief=parent.brief, seed=parent.seed, width=tw, height=th, frames=parent.frames,
            duration_s=parent.duration_s, resolution=resolution,
            extra={"aspect": aspect, "target": [tw, th]},
        )
        if (parent.extra or {}).get("scope") == "studio":
            job.extra.update({"scope": "studio", "priority": 1, "checkpoint": "ic",
                              "clip_id": parent.extra.get("clip_id")})
        self._enqueue(job)
        log.info("queued upscale %s of %s to %s", job.id, parent.id, resolution)
        return job

    async def cancel(self, job: Job) -> Job:
        if job.status == "queued":
            if job.id in self.queue:
                self.queue.remove(job.id)
            self.update(job, status="cancelled", stage="Cancelled", finished_at=time.time())
            self._notify_queued()
            self._notify_listeners(job)
            log.info("cancelled queued job %s", job.id)
        elif job.status == "running":
            job.cancel_requested = True
            self.update(job, stage="Cancelling")
            if self.current == job.id and self.current_task:
                self.current_task.cancel()
                await asyncio.wait({self.current_task}, timeout=15)
            log.info("cancelled running job %s", job.id)
        return job

    async def delete(self, job: Job) -> None:
        for child in self.children(job):
            await self.delete(child)
        if job.status in ("queued", "running"):
            await self.cancel(job)
        self.jobs.pop(job.id, None)
        if job.id in self.queue:
            self.queue.remove(job.id)
        self.db.delete_job(job.id)
        self.bus.forget(job.id)
        for suffix in (".mp4", ".jpg"):
            (config.OUTPUTS_DIR / f"{job.id}{suffix}").unlink(missing_ok=True)
        shutil.rmtree(config.WORK_DIR / job.id, ignore_errors=True)
        self.bus.publish({"type": "job_deleted", "id": job.id, "parent_id": job.parent_id})
        if job.parent_id and job.parent_id in self.jobs:
            self.bus.notify(job.parent_id, force=True)
        log.info("deleted job %s", job.id)

    # worker
    async def _work_loop(self) -> None:
        while True:
            try:
                while not self.queue:
                    self._wake.clear()
                    await self._wake.wait()
                if not config.MOCK and await self.comfy.system_stats(timeout=3.0) is None:
                    head = self.jobs.get(self.queue[0]) if self.queue else None
                    if head and head.stage != "Waiting for ComfyUI":
                        log.warning("ComfyUI unreachable; holding %d queued job(s)", len(self.queue))
                        self.update(head, stage="Waiting for ComfyUI")
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), 5.0)
                    except asyncio.TimeoutError:
                        pass
                    continue
                ordered = self.ordered_queue()
                if not ordered:
                    continue
                jid = ordered[0]
                head = self.jobs.get(jid)
                if head and config.YIELD_TO_URL and self.priority(head) >= 1 and await self._other_studio_busy():
                    if head.stage != "Waiting for the main studio's queue":
                        self.update(head, stage="Waiting for the main studio's queue")
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), 10.0)
                    except asyncio.TimeoutError:
                        pass
                    continue
                if jid not in self.queue:
                    continue
                self.queue.remove(jid)
                job = self.jobs.get(jid)
                if not job or job.status != "queued":
                    continue
                if (job.extra or {}).get("checkpoint"):
                    self.loaded_checkpoint = job.extra["checkpoint"]
                self.current = jid
                self.update(job, status="running", started_at=time.time(), stage="Starting", progress=0.0)
                self._notify_queued()
                log.info("starting %s job %s", job.kind, job.id)
                task = asyncio.create_task(self._run(job), name=f"job-{job.id}")
                self.current_task = task
                try:
                    await asyncio.wait({task})
                except asyncio.CancelledError:
                    task.cancel()
                    await asyncio.wait({task}, timeout=10)
                    raise
                finally:
                    self.current = None
                    self.current_task = None
                self._finish(job, task)
                self._notify_queued()
                self._notify_listeners(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("job worker loop error; continuing")
                await asyncio.sleep(1.0)

    async def _other_studio_busy(self) -> bool:
        """Counts only: whether the other studio has any queued or running job (incl. upscales)."""
        import httpx

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(f"{config.YIELD_TO_URL}/api/queue")
                if r.status_code == 200:
                    q = r.json()
                    return bool(q.get("queued") or q.get("running"))
                r = await client.get(f"{config.YIELD_TO_URL}/api/jobs")
            jobs = r.json().get("jobs", []) if r.status_code == 200 else None
        except Exception:
            jobs = None
        if jobs is None:
            return True  # cannot tell: stay out of the way
        active = ("queued", "running")
        return any(j.get("status") in active or any(u.get("status") in active for u in j.get("upscales") or [])
                   for j in jobs)

    def _finish(self, job: Job, task: asyncio.Task) -> None:
        now = time.time()
        if self._stopping and not job.cancel_requested:
            # back in line: the next start runs it again from the beginning
            self.update(job, status="queued", stage="Queued", progress=0.0, started_at=None, error=None)
            log.info("job %s interrupted by shutdown; it will run again after the restart", job.id)
            return
        if task.cancelled() or job.cancel_requested:
            self.update(job, status="cancelled", stage="Cancelled", finished_at=now)
            log.info("job %s cancelled", job.id)
            return
        exc = task.exception()
        if exc is None:
            self.update(job, status="done", stage="Done", progress=1.0, finished_at=now, error=None)
            log.info("job %s done in %.1fs", job.id, now - (job.started_at or now))
            return
        from .media import MediaError

        if isinstance(exc, (JobError, MediaError)):
            msg = str(exc)
            log.error("job %s failed: %s", job.id, msg)
        else:
            msg = str(exc) or exc.__class__.__name__
            log.error("job %s crashed", job.id, exc_info=exc)
        self.update(job, status="error", stage="Error", error=msg[:2000], finished_at=now)

    async def _run(self, job: Job) -> None:
        from . import mock, pipeline

        try:
            if job.kind == "draft":
                if config.MOCK:
                    await mock.run_draft(self, job)
                else:
                    await pipeline.run_draft(self, job)
            elif job.kind == "clip":
                if config.MOCK:
                    await mock.run_clip(self, job)
                else:
                    await pipeline.run_clip(self, job)
            else:
                window_fn = mock.upscale_window if config.MOCK else pipeline.comfy_upscale_window
                await pipeline.run_upscale(self, job, window_fn)
        finally:
            if not config.KEEP_WORK:
                shutil.rmtree(config.WORK_DIR / job.id, ignore_errors=True)
