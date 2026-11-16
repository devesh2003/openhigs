"""Deep video understanding for the prompt enhancer: the LLM watches each reference clip in full.

OpenH3-IR shows the model three stills per video and, in reference mode, passes the brief writer only
the subjects and setting from them. Here the same Qwen VL endpoint watches the whole clip as native
video and writes a timestamped breakdown, cached per upload, which the pipeline hands to the writer
as context next to the user's request.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from . import config, hosted, media, settings

log = logging.getLogger("studio.analysis")

ANALYSIS_VERSION = "v1"
MAX_VIDEO_SECONDS = config.REF_MEDIA_SECONDS[1] + 0.05  # only clips that can be references
PROXY_LONG_SIDE = 1024
PROXY_FPS = 4
MAX_CHARS = 2600

CAMERA_TERMS = ("Push In, Pull Out, Zoom In, Zoom Out, Pan Left, Pan Right, Truck Left, Truck Right, "
                "Tilt Up, Tilt Down, Pedestal Up, Pedestal Down, Arc Shot, Tracking Shot, Static Shot, "
                "Shake Slightly, Shake Strongly, POV, Roll Clockwise, Roll Counterclockwise")

SYSTEM = (
    "You are a film editor and cinematographer writing a precise breakdown of a reference video clip "
    "for a director who will generate a new video from it. Describe only what is visible. You cannot "
    "hear the audio, so never describe sound, music or speech content. Be concrete: name colours, "
    "materials, shapes and proportions. Never name a brand, company or product line anywhere, even if "
    "you think you recognise it: describe a logo or lettering by where it sits and how it looks (for "
    "example, small embossed lettering on the upper edge of the ear cup). The clip is downscaled, so "
    "small text is not readable; only report large, clearly readable text such as titles, signs or "
    f"captions. When the camera moves, name the move with these terms: {CAMERA_TERMS}."
)

USER = (
    "Watch this {seconds:.1f} second clip from start to finish and write the breakdown in exactly this "
    "plain-text layout, with no markdown:\n"
    "Overview: one or two sentences on what the clip is.\n"
    "Timeline:\n"
    "- 00:00.0-00:02.4 shot size and angle; what is in frame; what moves and how; camera movement.\n"
    "(one line per shot or distinct beat, in order, covering the whole clip; write 'cut to' where the "
    "shot changes; timestamps as mm:ss.s)\n"
    "Subjects: each person, product or object with identifying detail (appearance, clothing, materials, "
    "colours, logos, proportions).\n"
    "Setting and light: location, time of day, light sources and direction, colour palette, lens feel "
    "and depth of field.\n"
    "On-screen text: large, clearly readable titles, signs or captions verbatim; otherwise none.\n"
    "Pace: the editing rhythm and the energy of the motion.\n"
    "Keep it under 280 words."
)


def eligible(up: dict[str, Any]) -> bool:
    return up.get("kind") == "video" and bool(up.get("duration_s")) and up["duration_s"] <= MAX_VIDEO_SECONDS


def current(up: dict[str, Any]) -> bool:
    return (up.get("analysis_status") == "done" and bool(up.get("analysis"))
            and up.get("analysis_version") == ANALYSIS_VERSION)


class VideoAnalyst:
    """One LLM video call at a time; a background queue for new uploads plus on-demand `ensure`."""

    def __init__(self, db: Any):
        self.db = db
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._lock = asyncio.Lock()
        self._worker: asyncio.Task | None = None

    async def start(self) -> None:
        self._worker = asyncio.create_task(self._run(), name="video-analyst")

    async def stop(self) -> None:
        if self._worker:
            self._worker.cancel()
            try:
                await self._worker
            except (asyncio.CancelledError, Exception):
                pass

    def schedule(self, upload_id: str, force: bool = False) -> None:
        up = self.db.get_upload(upload_id)
        if not up or not eligible(up) or (current(up) and not force):
            return
        self.db.update_upload(upload_id, analysis_status="pending")
        self._queue.put_nowait(upload_id)

    async def ensure(self, upload_id: str) -> str | None:
        """The breakdown for an upload, analysing it now if needed; None if it cannot be had."""
        up = self.db.get_upload(upload_id)
        if not up or not eligible(up):
            return None
        if current(up):
            return up["analysis"]
        return await self._analyse(upload_id)

    async def _run(self) -> None:
        while True:
            upload_id = await self._queue.get()
            try:
                await self._analyse(upload_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("background analysis of %s failed", upload_id)

    async def _analyse(self, upload_id: str) -> str | None:
        async with self._lock:
            up = self.db.get_upload(upload_id)
            if not up or not eligible(up):
                return None
            if current(up):
                return up["analysis"]
            self.db.update_upload(upload_id, analysis_status="running")
            t0 = time.monotonic()
            try:
                text = await (self._mock(up) if config.MOCK else self._describe(up))
            except Exception as e:
                log.warning("video analysis of %s failed: %s", upload_id, e)
                self.db.update_upload(upload_id, analysis_status="error")
                return None
            self.db.update_upload(upload_id, analysis=text, analysis_status="done",
                                  analysis_version=ANALYSIS_VERSION, analysis_at=time.time())
            log.info("video analysis of %s done in %.1f s (%d chars)", upload_id, time.monotonic() - t0, len(text))
            return text

    async def _describe(self, up: dict[str, Any]) -> str:
        src = config.UPLOADS_DIR / f"{up['id']}.{up['ext']}"
        proxy = config.WORK_DIR / f"analysis_{up['id']}.mp4"
        config.WORK_DIR.mkdir(parents=True, exist_ok=True)
        scale = (f"scale='if(gte(iw,ih),min({PROXY_LONG_SIDE},iw),-2)':'if(gte(iw,ih),-2,min({PROXY_LONG_SIDE},ih))',"
                 "scale=trunc(iw/2)*2:trunc(ih/2)*2")
        try:
            await media.run([config.FFMPEG, "-y", "-v", "error", "-i", str(src), "-t", f"{MAX_VIDEO_SECONDS:.2f}",
                             "-an", "-vf", f"fps={PROXY_FPS},{scale}", "-c:v", "libx264", "-preset", "veryfast",
                             "-crf", "26", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(proxy)],
                            timeout=300)
            video_b64 = base64.b64encode(proxy.read_bytes()).decode()
            data_url = "data:video/mp4;base64," + video_b64
        finally:
            proxy.unlink(missing_ok=True)

        remote = settings.remote("analysis")
        if remote and remote["provider"] == "gemini":  # the only hosted API here that takes video
            try:
                text = await hosted.gemini_video(
                    remote, SYSTEM, [{"inline_data": {"mime_type": "video/mp4", "data": video_b64}},
                                     {"text": USER.format(seconds=float(up["duration_s"]))}],
                    max_tokens=24000, temperature=0.2)
                return text[:MAX_CHARS]
            except hosted.HostedError as e:
                log.warning("%s could not analyse %s (%s); using the local model", remote["label"], up["id"], e)

        thinking = settings.thinking("analysis")
        body = {
            "model": config.LLM_MODEL,
            "temperature": 0.2,
            # reasoning tokens count against max_tokens; the answer itself stays ~1400
            "max_tokens": 8000 if thinking else 1400,
            "chat_template_kwargs": {"enable_thinking": thinking},
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": [
                    {"type": "video_url", "video_url": {"url": data_url}},
                    {"type": "text", "text": USER.format(seconds=float(up["duration_s"]))},
                ]},
            ],
        }
        headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
        async with httpx.AsyncClient(timeout=600.0 if thinking else 240.0) as client:
            r = await client.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers)
        if r.status_code != 200:
            raise RuntimeError(f"LLM returned HTTP {r.status_code}: {r.text[:300]}")
        text = (r.json()["choices"][0]["message"].get("content") or "").strip()
        if not text:
            raise RuntimeError("LLM returned an empty description")
        return text[:MAX_CHARS]

    async def _mock(self, up: dict[str, Any]) -> str:
        await asyncio.sleep(2)
        d = float(up["duration_s"])
        return (f"Overview: a test clip ({d:.1f} s).\nTimeline:\n- 00:00.0-{int(d // 60):02d}:{d % 60:04.1f} "
                "medium shot; colour bars and a moving gradient line; Static Shot.\nSubjects: test pattern.\n"
                "Setting and light: flat synthetic image.\nOn-screen text: none.\nPace: steady.")


IDENTITY_PROMPT = (
    "Describe the main person or object in this reference picture for a video model that must draw the same "
    "identity. One line: a short noun phrase first (for example 'a young woman' or 'a red ceramic mug'), then a "
    "comma and the identifying details: hair, face, skin tone, build, clothing, colours, materials. Only what "
    "is visible; no pose, background, brands or speculation. Under 45 words.")


async def describe_identity(path: Path) -> str | None:
    """'a young woman, long wavy red hair, ...' for a reference picture, from the local vision model."""
    if config.MOCK:
        return None
    img = Image.open(path).convert("RGB")
    img.thumbnail((768, 768))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    body = {"model": config.LLM_MODEL, "temperature": 0.1, "max_tokens": 160,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}},
                {"type": "text", "text": IDENTITY_PROMPT}]}]}
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            r = await client.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        text = (r.json()["choices"][0]["message"].get("content") or "").strip().strip('"').rstrip(".")
        if text.split(" ", 1)[0] in ("A", "An", "The"):
            text = text[0].lower() + text[1:]
        return text[:300] or None
    except Exception as e:
        log.warning("identity description of %s failed: %s", path.name, e)
        return None


def context_block(items: list[tuple[str, float | None, str]]) -> str:
    """The text appended under the user's request: (ref name, seconds, breakdown) per video."""
    if not items:
        return ""
    parts = ["\n\nWhat the attached reference videos contain (from a vision model that watched each clip "
             "in full; use it to understand the references, take from each only what the request above "
             "asks for, and where the request differs, follow the request; do not add on-screen text, "
             "logos or brand names that the request does not ask for):"]
    for name, seconds, text in items:
        dur = f" ({seconds:.1f} s)" if seconds else ""
        parts.append(f"\n@{name}{dur}:\n{text.strip()}")
    return "\n".join(parts)
