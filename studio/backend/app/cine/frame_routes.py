"""/api/studio frame tools: look at renders (sheets, frames, cut boundaries, references vs render,
zooms), ask the local vision model about frames, and have a video model watch and listen to a take.

Under a Director run the files land in that run's folder (and are served from it); otherwise under
outputs/frames for the UI."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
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

REVIEW_SYSTEM = (
    "You review one rendered clip of an AI-generated film for its director. Watch the whole clip carefully and "
    "use the supplied speech transcript + deterministic audio analysis (loudness, beat/foley onsets, cut sync, "
    "quiet tail, speech-vs-music balance). Answer the director's question first, concretely, with timestamps "
    "(seconds from the clip start). Then list EVERY problem you notice: brief flash frames or discontinuity "
    "glitches; oversized edge-to-edge products or cramped framing (on 9:16 vertical video, hero products need "
    "breathing room and titles must stay inside the Instagram mobile safe zone, never touching top/bottom/side "
    "edges or overlapping printed logos/faces); subjects or props that change shape, count, colour or label; "
    "garbled or misspelt on-screen text or hallucinated footers (quote what is actually written); spoken or "
    "narrated lines (quote them as heard, flag any missing/cut-off/hallucinated speech); unwanted objects; "
    "hand/finger anatomy, grip or motion glitches; fresh/wet fruit where dry porous fruit is expected. "
    "Be specific and brief; do not praise."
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
    at: float | None = None               # seconds into the kept window (takes) or the video (assets)
    position: str | None = None           # or: first | middle | last
    box: list[float] | None = None        # crop [x0, y0, x1, y1] as fractions
    object: str | None = None             # or: crop to this object (the local vision model finds it)
    name: str = ""
    subjectId: str | None = None          # attach the still to this subject's references
    textCheckedByAgent: bool = False      # the caller looked at the frame itself and saw no text


async def _save_still(src: Path, body: StillBody, work: Path, name: str, project_id: str | None,
                      warnings: list[str]) -> dict[str, Any]:
    """Crop, text check, save as a library asset, attach to a subject."""
    from ..jobs import new_id
    from PIL import Image as PILImage

    svc = _service
    if body.subjectId:
        try:
            subj = svc.store.subject(body.subjectId)
        except NotFound:
            raise HTTPException(404, f"Subject {body.subjectId} not found")
        if project_id and subj["project_id"] != project_id:
            raise HTTPException(400, "The subject belongs to another project.")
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
    svc.db.save_upload({"id": uid, "kind": "image", "filename": f"{uid}.jpg", "ext": "jpg", "mime": "image/jpeg",
                        "size": dest.stat().st_size, "width": w, "height": h, "duration_s": None,
                        "has_thumb": int(thumb.exists()), "created_at": time.time(), "is_asset": 1, "name": name})
    subject = None
    if body.subjectId:
        assets = list(svc.store.subject(body.subjectId).get("assets") or [])
        subject = svc.patch_subject(body.subjectId, {"assets": assets + [uid]})
    for f in work.glob("*"):
        f.unlink(missing_ok=True)
    return {"asset": svc.upload_api(svc.db.get_upload(uid)), "crop": box, "warnings": warnings, "subject": subject}


@router.post("/takes/{tid}/still")
async def grab_still(tid: str, body: StillBody, request: Request):
    """A reference image from a finished take: a frame inside the kept window (or its first/last kept
    frame), optionally cropped, refused when it shows any writing (H3 copies text it sees in a reference)."""
    fr = frames()
    try:
        view = fr.view(tid)
        if body.position == "first":
            frame = view.keep_start
        elif body.position == "last":
            frame = view.keep_end - 1
        elif body.at is not None:
            frame = view.frame_at(body.at, clamp=False)
        else:
            frame = view.keep_start + view.kept // 2
    except FrameError as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    work = config.WORK_DIR / f"still_{tid}"
    src = await guarded(media_extract(view, frame, work))
    warnings: list[str] = []
    tier = fr.tier(view)
    if tier != "native":
        warnings.append(f"The source take is a {tier}-tier render ({view.take.width}x{view.take.height}); its stills "
                        "are soft, so prefer a native-tier take for references that need fine detail.")
    t = (frame - view.keep_start) / FPS
    label = (body.name.strip() or f"still clip {view.clip['idx'] + 1}")[:50]
    out = await _save_still(src, body, work, f"{label} (take {tid} at {t:.2f}s)",
                            (view.take.extra or {}).get("project_id"), warnings)
    return {**out, "sourceTake": tid, "frame": frame, "t": round(t, 3)}


def _asset_video(uid: str) -> tuple[dict[str, Any], Path]:
    up = _service.db.get_upload(uid)
    if not up or up.get("deleted_at"):
        raise HTTPException(404, f"Asset {uid} not found")
    path = config.UPLOADS_DIR / f"{up['id']}.{up['ext']}"
    if up["kind"] not in ("video", "image") or not path.exists():
        raise HTTPException(400, f"Asset {uid} is not a video or image on disk")
    return up, path


async def _frame_at_time(video: Path, t: float, dst: Path, width: int | None = None) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    vf = ["-vf", f"scale='min({width},iw)':-2"] if width else []
    await media.run([config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, t):.3f}",
                     "-i", str(video), "-frames:v", "1", *vf, "-q:v", "2", str(dst)], timeout=60)
    if not dst.exists():
        raise HTTPException(400, f"no frame at {t:.2f} s")
    return dst


@router.post("/assets/{uid}/still")
async def asset_still(uid: str, body: StillBody, request: Request):
    """A reference image from a library video (a frame at `at` seconds, or first/middle/last) or a crop
    of a library image."""
    up, path = _asset_video(uid)
    work = config.WORK_DIR / f"still_{uid}"
    work.mkdir(parents=True, exist_ok=True)
    if up["kind"] == "image":
        src, t = path, None
    else:
        dur = float(up.get("duration_s") or 0)
        t = {"first": 0.0, "last": max(0.0, dur - 0.08), "middle": dur / 2}.get(body.position or "",
                                                                             body.at if body.at is not None else dur / 2)
        if not 0 <= t <= dur + 0.01:
            raise HTTPException(400, f"at must be within the video (0-{dur:.2f} s)")
        src = await _frame_at_time(path, t, work / "frame.png")
    run = agent_scope.run_of(request)
    label = (body.name.strip() or up.get("name") or uid)[:50]
    name = f"{label} (from {up.get('name') or uid}{f' at {t:.2f}s' if t is not None else ''})"
    out = await _save_still(src, body, work, name, run["project_id"] if run else None, [])
    return {**out, "sourceAsset": uid, "t": t}


@router.get("/frames/assets/{uid}/sheet")
async def asset_sheet(uid: str, request: Request, n: int = 8, start: float = 0.0, end: float | None = None):
    """A labelled contact sheet of a library video (or the image itself), to look at a reference."""
    from .frames import grid, save

    up, path = _asset_video(uid)
    base = out_dir(request)
    if up["kind"] == "image":
        return {"sheet": {"path": str(path), "url": f"/media/uploads/{path.name}", "caption": up.get("name") or uid},
                "kind": "image"}
    dur = float(up.get("duration_s") or 0)
    end = min(dur, end if end is not None else dur)
    n = max(2, min(16, n))
    times = [start + (end - start) * (i + 0.5) / n for i in range(n)]
    cells = []
    for i, t in enumerate(times):
        p = await _frame_at_time(path, t, base[0] / f"{uid}_t{t:.2f}.jpg", width=960)
        cells.append((p, f"t={t:.2f}s"))
    cols = 4 if n > 6 else 3 if n > 4 else n
    sheet = save(grid(cells, cols, title=f"{up.get('name') or uid} ({dur:.1f} s video)"), base[0] / f"{uid}_sheet{n}.jpg")
    return {"sheet": file(sheet, base, f"Contact sheet of {up.get('name') or uid}"), "kind": "video",
            "durationS": dur, "frames": [file(p, base, label) for p, label in cells],
            "analysis": (up.get("analysis") or "")[:1500]}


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


REFERENCE_SYSTEM = (
    "You analyse a reference video (often a commercial) for a director who will recreate it shot for shot with "
    "an AI video model. Watch the whole video and listen to its audio. Answer the director's question first, "
    "concretely, with timestamps (seconds from the video start). Unless asked otherwise, cover: every shot in "
    "order (framing, lens feel, camera move, action, who/what is on screen, wardrobe, setting, lighting and "
    "colour grade); every on-screen text card or super (quote it exactly); every spoken line, voice-over or "
    "lyric (quote it, say who speaks and the tone of voice); the music (genre, tempo, instruments, where it "
    "builds or stops) and sound effects; the edit rhythm; and the ending (logo, packshot, tagline). Be factual "
    "and specific; do not praise."
)


async def _proxy(video: Path, s: float, e: float, with_audio: bool, fps: int, dst: Path) -> Path:
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{s:.3f}", "-to", f"{e:.3f}",
           "-i", str(video), "-vf", f"fps={fps},scale='min(768,iw)':-2,scale=trunc(iw/2)*2:trunc(ih/2)*2",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "aac", "-b:a", "96k"] if with_audio else ["-an"]
    await media.run(cmd + ["-movflags", "+faststart", str(dst)], timeout=300)
    return dst


async def _watch(video: Path, s: float, e: float, question: str, system: str, work: Path,
                 any_language: bool = False, cut_times: list[float] | None = None,
                 base: tuple[Path, str] | None = None, tag: str = "") -> dict[str, Any]:
    """Local video + deterministic audio review (no Gemini/Flash models): runs local Qwen VL on video frames,
    faster-whisper for exact speech timestamps, and audio_worker for loudness, beat/foley onset alignment,
    speech-vs-music balance, quiet-tail check, and a visual audio timeline image."""
    work.mkdir(parents=True, exist_ok=True)
    question = f"{question}\n\nThe video is {e - s:.2f} s long."
    try:
        proxy = await _proxy(video, s, e, False, 6, work / "local.mp4")
        url = "data:video/mp4;base64," + base64.b64encode(proxy.read_bytes()).decode()
        from .evaluate import analyze_audio, transcribe
        heard = await transcribe(video, s, e, any_language=any_language)
        segs = heard.get("english") or heard.get("segments") or []
        spoken = " / ".join(f"[{x['start']:.2f}-{x['end']:.2f}s] {x['text']}" for x in segs) or "(no speech)"
        timeline_path = (base[0] / f"audio_{tag or video.stem}.png") if base else None
        audio_info = await analyze_audio(video, s, e, cut_times=cut_times, segments=segs, out_image=timeline_path)
        audio_summary = json.dumps({k: v for k, v in audio_info.items() if k not in ("onsetTimes", "timelineImage")}, ensure_ascii=False)
        text = await local_chat(
            [{"type": "video_url", "video_url": {"url": url}}, {"type": "text", "text": (
                f"{question}\n\nSpeech heard (faster-whisper): {spoken}\n"
                f"Measured audio metrics (local analyzer): {audio_summary}")}],
            system, 1600, 600,
        )
        out: dict[str, Any] = {
            "model": f"{config.LLM_MODEL or 'local'} + local-audio-analyzer",
            "heardAudio": bool(audio_info.get("hasAudio")),
            "audioAnalysis": audio_info,
            "transcript": heard.get("segments"),
            "answer": text,
        }
        if base and timeline_path and timeline_path.exists():
            out["audioTimeline"] = file(timeline_path, base, f"Audio waveform, beat/foley onsets, cuts & speech ({e - s:.1f}s)")
        return out
    except media.MediaError as err:
        raise HTTPException(500, f"ffmpeg: {err}")
    finally:
        for f in work.glob("*.mp4"):
            f.unlink(missing_ok=True)


@router.post("/takes/{tid}/review-video")
async def review_video(tid: str, body: ReviewBody, request: Request):
    """Watch the take's kept window with local Qwen VL and inspect its audio with local speech + onset analysis."""
    try:
        view = frames().view(tid)
    except FrameError as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    clip = view.clip
    clip_start = float(clip.get("startS") or 0.0)
    cut_times = [round(float(sh.get("startS") or 0.0) - clip_start, 2)
                 for sh in (clip.get("shots") or [])[1:]
                 if float(sh.get("startS") or 0.0) - clip_start > 0.2]
    base = out_dir(request)
    return await _watch(view.video, view.keep_start / FPS, view.keep_end / FPS, body.question, REVIEW_SYSTEM,
                        config.WORK_DIR / f"review_{tid}", cut_times=cut_times, base=base, tag=tid)


class AssetReviewBody(BaseModel):
    question: str = "Break this video down so it can be recreated shot for shot."
    start: float = 0.0
    end: float | None = None


def _video_window(up: dict[str, Any], start: float, end: float | None) -> tuple[float, float]:
    if up["kind"] != "video":
        raise HTTPException(400, f"Asset {up['id']} is not a video")
    dur = float(up.get("duration_s") or 0)
    s, e = max(0.0, start), min(dur, end if end is not None else dur)
    if e - s < 0.2:
        raise HTTPException(400, f"empty window (the video is {dur:.2f} s)")
    return s, e


@router.post("/assets/{uid}/review-video")
async def review_asset(uid: str, body: AssetReviewBody):
    """A video model watches and listens to a library video (e.g. an ad to recreate) and answers."""
    up, path = _asset_video(uid)
    s, e = _video_window(up, body.start, body.end)
    return await _watch(path, s, e, body.question, REFERENCE_SYSTEM, config.WORK_DIR / f"review_{uid}",
                        any_language=True)


@router.get("/assets/{uid}/transcript")
async def asset_transcript(uid: str, start: float = 0.0, end: float | None = None):
    """What is spoken, sung or narrated in a library video (local speech-to-text, any language, with an
    English translation when it is not English)."""
    from .evaluate import transcribe
    up, path = _asset_video(uid)
    s, e = _video_window(up, start, end)
    r = await transcribe(path, s, e, any_language=True)
    if "error" in r:
        raise HTTPException(503, r["error"])
    return r


async def scene_cuts(video: Path, threshold: float) -> list[float]:
    """Times (s) where the picture changes shot, from ffmpeg's scene-change score."""
    out = await media.run([config.FFMPEG, "-hide_banner", "-nostats", "-loglevel", "error", "-i", str(video), "-an",
                           "-vf", f"select='gt(scene,{threshold})',metadata=print:file=-", "-f", "null", "-"],
                          timeout=300)
    return [float(m) for m in re.findall(r"pts_time:([0-9.]+)", out)]


def shot_spans(cuts: list[float], dur: float, min_s: float) -> list[tuple[float, float]]:
    """Shots between cuts; cuts closer than `min_s` to the previous one (flashes, fast pans) are merged."""
    bounds = [0.0]
    for t in sorted(cuts):
        if min_s <= t - bounds[-1] and dur - t >= min_s:
            bounds.append(t)
    bounds.append(dur)
    return list(zip(bounds[:-1], bounds[1:]))


@router.get("/frames/assets/{uid}/shots")
async def asset_shots(uid: str, request: Request, threshold: float = 0.3, min_s: float = 0.4):
    """The shot list of a library video: cut times and a labelled sheet with each shot's first, middle
    and last frame, to plan a shot-for-shot recreation."""
    from .frames import grid, save

    up, path = _asset_video(uid)
    _, dur = _video_window(up, 0.0, None)
    spans = shot_spans(await guarded(scene_cuts(path, max(0.05, min(0.9, threshold)))), dur, max(0.1, min_s))
    base = out_dir(request)
    shots, sheets, cells = [], [], []
    per_sheet = 4
    for i, (s, e) in enumerate(spans):
        n = i + 1
        shots.append({"n": n, "start": round(s, 2), "end": round(e, 2), "durationS": round(e - s, 2)})
        for label, t in (("first", s + 0.05), ("mid", (s + e) / 2), ("last", max(s, e - 0.08))):
            p = await _frame_at_time(path, t, base[0] / f"{uid}_shot{n}_{label}.jpg", width=640)
            cells.append((p, f"#{n} {label} {t:.2f}s" + (f" ({e - s:.2f} s shot)" if label == "first" else "")))
        if n % per_sheet == 0 or n == len(spans):
            k = len(sheets) + 1
            first = shots[-(len(cells) // 3)]["n"]
            sheet = save(grid(cells, 3, title=f"{up.get('name') or uid}: shots {first}-{n} of {len(spans)}"),
                         base[0] / f"{uid}_shots_{threshold:.2f}_{k}.jpg")
            sheets.append(file(sheet, base, f"Shots {first}-{n}"))
            cells = []
    return {"durationS": dur, "threshold": threshold, "shots": shots, "sheets": sheets,
            "width": up.get("width"), "height": up.get("height")}


# ---------------------------------------------------------------- evaluation

class EvalBody(BaseModel):
    rubric: bool = True        # local Qwen VL rubric (adherence, consistency, artifacts, text)
    narration: bool = True     # Gemini transcript of expected spoken/narrated lines
    takes: dict[str, str] | None = None  # scenes: clip id -> take to judge instead of the selected one


def _eval_dir(request: Request) -> Path:
    d, _ = out_dir(request)
    return d.parent / "eval" if agent_scope.run_of(request) else d / "eval"


@router.post("/takes/{tid}/evaluate")
async def evaluate_take(tid: str, body: EvalBody, request: Request):
    from .evaluate import Evaluator
    out = _eval_dir(request)
    try:
        r = await Evaluator(_service).take(tid, out, rubric=body.rubric, narration=body.narration)
    except FrameError as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    (out / f"take_{tid}.json").write_text(json.dumps(r, indent=1, default=str))
    return r


@router.post("/scenes/{sid}/evaluate")
async def evaluate_scene(sid: str, body: EvalBody, request: Request):
    from .evaluate import Evaluator
    out = _eval_dir(request)
    try:
        r = await Evaluator(_service).scene(sid, out, takes=body.takes, rubric=body.rubric, narration=body.narration)
    except FrameError as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    out.mkdir(parents=True, exist_ok=True)
    (out / f"scene_{sid}_{int(time.time())}.json").write_text(json.dumps(r, indent=1, default=str))
    return r


@router.get("/takes/{tid}/transcript")
async def take_transcript(tid: str):
    """What is spoken or narrated in a take's kept window (local speech-to-text), with timestamps."""
    from .evaluate import transcribe
    try:
        view = frames().view(tid)
    except FrameError as e:
        raise HTTPException(400, str(e))
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    r = await transcribe(view.video, view.keep_start / FPS, view.keep_end / FPS)
    if "error" in r:
        raise HTTPException(503, r["error"])
    return r
