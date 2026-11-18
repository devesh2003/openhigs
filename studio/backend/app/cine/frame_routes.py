"""/api/studio frame tools: look at renders (sheets, frames, cut boundaries, references vs render,
zooms), ask the local vision model about frames, and have a video model watch and listen to a take.

Under a Director run the files land in that run's folder (and are served from it); otherwise under
outputs/frames for the UI."""
from __future__ import annotations

import base64
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import agent_scope, config, hosted, media, settings
from .frames import FrameError, Frames
from .models import FPS
from .service import CineService, StudioError
from .store import NotFound

log = logging.getLogger("studio.cine.frames")

router = APIRouter(prefix="/api/studio")
_frames: Frames | None = None
_service: CineService | None = None
REVIEW_MODEL = config.env("DIRECTOR_VIDEO_MODEL", "gemini-3.8-flash")

REVIEW_SYSTEM = (
    "You review one rendered clip of an AI-generated film for its director. Watch the whole clip and listen to "
    "its audio. Answer the director's question first, concretely, with timestamps (seconds from the clip start). "
    "Then list problems you notice: continuity breaks inside the clip, subjects or props that change shape, "
    "count, colour or label; garbled or misspelt on-screen text (quote what is actually written); spoken or "
    "narrated lines (quote them as heard, say if any expected line is missing or cut off); unwanted objects; "
    "anatomy or motion glitches. Be specific and brief; do not praise."
)


def bind(service: CineService) -> None:
    global _frames, _service
    _service, _frames = service, Frames(service)


def frames() -> Frames:
    if _frames is None:
        raise HTTPException(503, "Studio is starting")
    return _frames


def out_dir(request: Request) -> tuple[Path, str]:
    run = agent_scope.run_of(request)
    if run:
        d = agent_scope.run_dir(run) / "frames"
        return d, f"/api/studio/director/runs/{run['id']}/files/frames"
    return config.OUTPUTS_DIR / "frames", "/media/outputs/frames"


def file(path: Path, base: tuple[Path, str], caption: str = "") -> dict[str, Any]:
    return {"path": str(path), "url": f"{base[1]}/{path.name}", "caption": caption}


async def guarded(coro):
    try:
        return await coro
    except (FrameError, StudioError) as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    except media.MediaError as e:
        raise HTTPException(500, f"ffmpeg: {e}")


@router.get("/frames/takes/{tid}/sheet")
async def contact_sheet(tid: str, request: Request, n: int = 8):
    base = out_dir(request)
    r = await guarded(frames().sheet(tid, n, base[0]))
    return {**{k: v for k, v in r.items() if k not in ("sheet", "frames")},
            "sheet": file(r["sheet"], base, f"Contact sheet of {tid}"),
            "frames": [file(f["path"], base, f["label"]) for f in r["frames"]]}


@router.get("/frames/takes/{tid}/at")
async def frames_at(tid: str, request: Request, t: str = "0", full: bool = False):
    try:
        times = [float(x) for x in t.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "t is a comma-separated list of seconds")
    base = out_dir(request)
    r = await guarded(frames().at(tid, times, full, base[0]))
    return {**{k: v for k, v in r.items() if k != "frames"}, "frames": [file(f["path"], base, f["label"]) for f in r["frames"]]}


@router.get("/frames/boundary/{cid_a}/{cid_b}")
async def boundary(cid_a: str, cid_b: str, request: Request, take_a: str | None = None, take_b: str | None = None):
    base = out_dir(request)
    r = await guarded(frames().boundary(cid_a, cid_b, base[0], take_a, take_b))
    return {"pair": file(r["pair"], base, "last frame of the first clip | first frame of the second"),
            "last": {**file(r["last"]["path"], base), "take": r["last"]["take"], "frame": r["last"]["frame"]},
            "first": {**file(r["first"]["path"], base), "take": r["first"]["take"], "frame": r["first"]["frame"]}}


@router.get("/frames/takes/{tid}/reference/{subject_id}")
async def reference_vs_render(tid: str, subject_id: str, request: Request):
    base = out_dir(request)
    r = await guarded(frames().reference(tid, subject_id, base[0]))
    return {"composite": file(r["composite"], base, f"@{r['subject']} references vs take"),
            "subject": r["subject"], "attachedToClip": r["attachedToClip"],
            "frames": [file(f["path"], base, f["label"]) for f in r["frames"]]}


def readable(path: Path, request: Request) -> Path:
    """Files the frame tools may read: this run's folder, renders and uploads."""
    p = Path(path).resolve()
    roots = [config.OUTPUTS_DIR.resolve(), config.UPLOADS_DIR.resolve()]
    run = agent_scope.run_of(request)
    if run:
        roots.append(agent_scope.run_dir(run).resolve())
    if not any(p == r or r in p.parents for r in roots) or not p.is_file():
        raise HTTPException(400, f"{path} is not an image the frame tools can read")
    return p


class ZoomBody(BaseModel):
    path: str
    box: list[float] = Field(min_length=4, max_length=4)


@router.post("/frames/zoom")
async def zoom(body: ZoomBody, request: Request):
    base = out_dir(request)
    try:
        out = Frames.zoom(readable(Path(body.path), request), body.box, base[0])
    except FrameError as e:
        raise HTTPException(400, str(e))
    return {"image": file(out, base, f"zoom {body.box}")}


# ---------------------------------------------------------------- vision helpers

async def local_awake() -> bool:
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(f"{config.LLM_ROOT_URL}/is_sleeping", headers=headers)
        if r.status_code == 200:
            return not bool(r.json().get("is_sleeping"))
        async with httpx.AsyncClient(timeout=5.0) as c:
            return (await c.get(f"{config.LLM_BASE_URL}/models", headers=headers)).status_code == 200
    except (httpx.HTTPError, ValueError):
        return False


async def local_chat(content: list[dict[str, Any]], system: str, max_tokens: int = 1200,
                     timeout: float = 240.0) -> str:
    if config.MOCK:
        return "(mock) The local vision model is not running in mock mode."
    if not await local_awake():
        raise HTTPException(503, "The local vision model is asleep or unreachable (a master upscale may be "
                                 "running); try again after it finishes, or look at the frames yourself.")
    body = {"model": config.LLM_MODEL, "temperature": 0.2, "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers)
    if r.status_code != 200:
        raise HTTPException(502, f"local vision model: HTTP {r.status_code} {r.text[:200]}")
    return (r.json()["choices"][0]["message"].get("content") or "").strip()


def image_part(path: Path, max_side: int = 1280) -> dict[str, Any]:
    from ..analysis import _image_data_url
    return {"type": "image_url", "image_url": {"url": _image_data_url(path, max_side)}}


class DescribeBody(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=8)
    question: str = "Describe what is visible: subjects, props, on-screen text (verbatim), framing."


@router.post("/frames/describe")
async def describe(body: DescribeBody, request: Request):
    paths = [readable(Path(p), request) for p in body.paths]
    content = [image_part(p) for p in paths] + [{"type": "text", "text": body.question}]
    text = await local_chat(content, "You inspect frames from AI-generated film renders and answer precisely. "
                                     "Quote any on-screen text exactly as written, including misspellings.")
    return {"model": config.LLM_MODEL or "local", "answer": text}


def _json_answer(text: str) -> dict[str, Any]:
    from ..analysis import _parse_json_obj
    try:
        return _parse_json_obj(text)
    except ValueError:
        return {}


async def object_box(path: Path, what: str) -> list[float]:
    """[x0, y0, x1, y1] fractions around `what`, from the local vision model."""
    text = await local_chat([image_part(path), {"type": "text", "text": (
        f"Find {what} in this image. Reply with JSON only: {{\"found\": true|false, \"box\": [x0, y0, x1, y1]}} where "
        "the box is the tight bounding box as fractions of the image width and height (0 to 1), with a small margin.")}],
        "You locate objects in images and answer with JSON only.", 200)
    data = _json_answer(text)
    box = [float(v) for v in data.get("box") or []]
    if not data.get("found", bool(box)) or len(box) != 4:
        raise HTTPException(400, f"The local vision model could not find {what!r}; pass an explicit crop box.")
    if max(box) > 1.5:  # some VL models answer on a 0-1000 grid
        box = [v / 1000 for v in box]
    box = [max(0.0, min(1.0, v)) for v in box]
    if box[0] >= box[2] or box[1] >= box[3]:
        raise HTTPException(400, f"The box found for {what!r} is empty; pass an explicit crop box.")
    return box


async def text_in(path: Path) -> tuple[bool, str]:
    text = await local_chat([image_part(path), {"type": "text", "text": (
        "Is there any written text in this image: letters, words, numbers, captions, titles, labels or logos with "
        "lettering? Reply with JSON only: {\"hasText\": true|false, \"text\": \"what is written, verbatim\"}.")}],
        "You check images for any visible writing and answer with JSON only.", 200)
    data = _json_answer(text)
    return bool(data.get("hasText")), str(data.get("text") or "")


class StillBody(BaseModel):
    at: float | None = None               # seconds into the kept window; default the middle
    box: list[float] | None = None        # crop [x0, y0, x1, y1] as fractions
    object: str | None = None             # or: crop to this object (the local vision model finds it)
    name: str = ""
    subjectId: str | None = None          # attach the still to this subject's references
    textCheckedByAgent: bool = False      # the caller looked at the frame itself and saw no text


@router.post("/takes/{tid}/still")
async def grab_still(tid: str, body: StillBody, request: Request):
    """A reference image from a finished take: a frame inside the kept window, optionally cropped,
    refused when it shows any writing (H3 copies text it sees in a reference)."""
    from ..jobs import new_id
    from PIL import Image as PILImage

    svc, fr = _service, frames()
    try:
        view = fr.view(tid)
        frame = view.frame_at(body.at, clamp=False) if body.at is not None else view.keep_start + view.kept // 2
    except FrameError as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    if body.subjectId:
        try:
            subj = svc.store.subject(body.subjectId)
        except NotFound:
            raise HTTPException(404, f"Subject {body.subjectId} not found")
        if subj["project_id"] != (view.take.extra or {}).get("project_id"):
            raise HTTPException(400, "The subject belongs to another project.")
    work = config.WORK_DIR / f"still_{tid}"
    src = await guarded(media_extract(view, frame, work))
    warnings: list[str] = []
    box = body.box
    if body.object and not box:
        box = await object_box(src, body.object)
    if box:
        try:
            src = _crop(src, box, work)
        except FrameError as e:
            raise HTTPException(400, str(e))
    if not body.textCheckedByAgent:
        has, words = await text_in(src)
        if has:
            raise HTTPException(400, f"This frame shows writing ({words[:120]!r}); H3 would copy it into every clip "
                                     "that uses the reference. Crop it out (box/object) or pick another moment.")
    tier = fr.tier(view)
    if tier != "native":
        warnings.append(f"The source take is a {tier}-tier render ({view.take.width}x{view.take.height}); its stills "
                        "are soft, so prefer a native-tier take for references that need fine detail.")
    uid = new_id("u")
    dest = config.UPLOADS_DIR / f"{uid}.jpg"
    with PILImage.open(src) as im:
        im.convert("RGB").save(dest, "JPEG", quality=95)
        w, h = im.size
    thumb = config.UPLOADS_DIR / f"{uid}_thumb.jpg"
    try:
        await media.video_thumb(dest, thumb)
    except media.MediaError:
        pass
    t = (frame - view.keep_start) / FPS
    label = (body.name.strip() or f"still clip {view.clip['idx'] + 1}")[:50]
    name = f"{label} (take {tid} at {t:.2f}s)"
    svc.db.save_upload({"id": uid, "kind": "image", "filename": f"{uid}.jpg", "ext": "jpg", "mime": "image/jpeg",
                        "size": dest.stat().st_size, "width": w, "height": h, "duration_s": None,
                        "has_thumb": int(thumb.exists()), "created_at": time.time(), "is_asset": 1,
                        "name": name})
    subject = None
    if body.subjectId:
        assets = list(svc.store.subject(body.subjectId).get("assets") or [])
        subject = svc.patch_subject(body.subjectId, {"assets": assets + [uid]})
    for f in work.glob("*"):
        f.unlink(missing_ok=True)
    return {"asset": svc.upload_api(svc.db.get_upload(uid)), "sourceTake": tid, "frame": frame, "t": round(t, 3),
            "crop": box, "warnings": warnings, "subject": subject}


async def media_extract(view, frame: int, work: Path) -> Path:
    from .frames import extract
    return (await extract(view.video, [frame], work, "still"))[frame]


def _crop(src: Path, box: list[float], work: Path) -> Path:
    """A crop at source resolution (references are not upscaled)."""
    from PIL import Image as PILImage
    if len(box) != 4 or not all(0 <= float(v) <= 1 for v in box) or box[0] >= box[2] or box[1] >= box[3]:
        raise FrameError("box is [x0, y0, x1, y1] as fractions of the image (0-1), with x0 < x1 and y0 < y1")
    with PILImage.open(src) as im:
        w, h = im.size
        out = work / f"{src.stem}_crop.png"
        im.convert("RGB").crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h))).save(out)
    return out


class ReviewBody(BaseModel):
    question: str = "Does this clip work? List every problem you see or hear."


async def _proxy(view, with_audio: bool, fps: int, dst: Path) -> Path:
    s, e = view.keep_start / FPS, view.keep_end / FPS
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{s:.3f}", "-to", f"{e:.3f}",
           "-i", str(view.video), "-vf", f"fps={fps},scale='min(768,iw)':-2,scale=trunc(iw/2)*2:trunc(ih/2)*2",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "aac", "-b:a", "96k"] if with_audio else ["-an"]
    await media.run(cmd + ["-movflags", "+faststart", str(dst)], timeout=300)
    return dst


@router.post("/takes/{tid}/review-video")
async def review_video(tid: str, body: ReviewBody, request: Request):
    """A video model watches (and with Gemini, hears) the take's kept window and answers."""
    try:
        view = frames().view(tid)
    except FrameError as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    work = config.WORK_DIR / f"review_{tid}"
    work.mkdir(parents=True, exist_ok=True)
    question = f"{body.question}\n\nThe clip is {view.kept / FPS:.2f} s long."
    ids = [REVIEW_MODEL] + [m["id"] for m in config.REMOTE_MODELS if m.get("video") and m["id"] != REVIEW_MODEL]
    targets = [t for t in (settings.target(i, "analysis") for i in ids) if t and t["provider"] == "gemini"]
    try:
        if targets and not config.MOCK:
            proxy = await _proxy(view, True, 12, work / "gemini.mp4")
            parts = [{"inline_data": {"mime_type": "video/mp4", "data": base64.b64encode(proxy.read_bytes()).decode()}},
                     {"text": question}]
            for target in targets:
                try:
                    text = await hosted.gemini_video(target, REVIEW_SYSTEM, parts, max_tokens=4000, temperature=0.2,
                                                     timeout=180.0, unfiltered=True)
                    return {"model": target["label"], "heardAudio": True, "answer": text}
                except hosted.HostedError as e:
                    log.warning("%s could not review %s (%s)", target["label"], tid, e)
        proxy = await _proxy(view, False, 4, work / "local.mp4")
        url = "data:video/mp4;base64," + base64.b64encode(proxy.read_bytes()).decode()
        text = await local_chat([{"type": "video_url", "video_url": {"url": url}}, {"type": "text", "text": question}],
                                REVIEW_SYSTEM + " (You cannot hear the audio; say so if asked about sound.)", 1600, 600)
        return {"model": config.LLM_MODEL or "local", "heardAudio": False, "answer": text}
    except media.MediaError as e:
        raise HTTPException(500, f"ffmpeg: {e}")
    finally:
        for f in work.glob("*.mp4"):
            f.unlink(missing_ok=True)
