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
import json
import logging
import re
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
    "is visible; no pose, background, brands or speculation. Describe the person or object alone: never what it "
    "stands on, rests on or sits beside (no plinths, blocks, plates, food, props or surfaces). Under 45 words.")

CHAR_SUBJECT_SYSTEM = (
    "You are a forensic casting and visual-continuity specialist on a private local GPU describing ONE recurring "
    "character from their attached reference image(s) so a video generation and character-substitution model "
    "reproduces their exact physical identity from head to toe in every frame.\n"
    "If multiple reference images are provided, synthesize all visible details across them into one unified "
    "description of that same recurring person (anchored by Picture 1; ignore any secondary person, background, "
    "or reference-sheet borders and labels).\n"
    "Return JSON with:\n"
    "- `descriptor`: a concise lowercase-leading noun phrase (4-10 words) naming apparent adult age range, gender, "
    "complexion, and overall physique (e.g. 'a slender young woman in her mid-twenties').\n"
    "- `details`: a thorough, comma-separated inventory of permanent physical and anatomical features ordered "
    "strictly from TOP TO BOTTOM (90-145 words, under 980 characters), covering every visible region in order:\n"
    "  1. Top and hair: hair color, undertones or highlights, length, texture, volume, parting, hairline, and how "
    "it falls around the head, face, neck, and shoulders;\n"
    "  2. Face and head: face shape, forehead, eyebrows (shape, thickness, arch), eye shape and eye color, lashes, "
    "nose bridge and tip, cheekbones, lips and mouth shape and fullness, jawline, chin;\n"
    "  3. Skin and complexion: exact skin tone, undertone, complexion smoothness, and any permanent marks, "
    "freckles, moles, or tattoos;\n"
    "  4. Neck, shoulders, and arms: neck length and contour, collarbone definition, shoulder width and slope, "
    "upper arms, forearms, wrists, and hands proportions;\n"
    "  5. Chest and upper torso: chest, bust, or pectoral size, shape, fullness, cleavage or upper-chest contour, "
    "and ribcage build;\n"
    "  6. Midsection, waist, and abdomen: torso length, waist taper and definition, stomach and abdomen contour;\n"
    "  7. Hips, pelvis, glutes, and lower body to the bottom: hip width and curve, pelvic and lower-body "
    "anatomical features if visible, glutes and buttocks shape and fullness, thighs, knees, calves, legs, ankles, "
    "and feet all the way to the bottom.\n"
    "Rules: Describe permanent physical and anatomical traits ONLY. Omit temporary camera pose, stance, gesture, "
    "and gaze (avoid phrases like 'looking at the camera', 'arms crossed', 'standing pose'). Omit psychological "
    "or personality words (avoid 'confident', 'determined', 'proud', 'exuding'). Omit reference-sheet grids or "
    "studio backdrops. Where clothing covers part of the body, describe the visible body shape, proportions, and "
    "contours rather than temporary outfits unless wardrobe is the sole visible cue. Phrase everything positively "
    "(avoid 'no', 'not', 'without', 'never') using plain ASCII punctuation."
)

GENERIC_SUBJECT_SYSTEM = (
    "You are a visual-continuity specialist on a private local GPU describing a recurring {kind} from its "
    "attached reference image(s) for a video generation model.\n"
    "Return JSON with:\n"
    "- `descriptor`: a concise lowercase-leading noun phrase (3-9 words, e.g. 'a brushed-aluminium espresso cup').\n"
    "- `details`: a thorough, comma-separated inventory of permanent visual features ordered from top to bottom "
    "(50-110 words, under 800 characters): overall geometry and proportions, silhouette, primary and secondary "
    "colors, materials, surface textures and finish, structural parts from top to base, and distinctive markings "
    "or trim. Describe only visible permanent features, phrased positively (avoid 'no', 'not', 'without', 'never') "
    "with plain ASCII punctuation; omit camera angle and background."
)

SUBJECT_DESCRIPTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["descriptor", "details"],
    "properties": {
        "descriptor": {"type": "string"},
        "details": {"type": "string"},
    },
}

_ASCII_PUNCT = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u00a0": " ",
})
_NEG_REWRITES = (
    (re.compile(r"\bwithout any\b", re.I), "free of extra"),
    (re.compile(r"\bwithout\b", re.I), "keeping aside"),
    (re.compile(r"\bno other\b", re.I), "only those"),
)


def _clean_subject_text(text: str, max_chars: int) -> str:
    out = re.sub(r"\s+", " ", (text or "").translate(_ASCII_PUNCT)).strip().strip('"').rstrip(".")
    for pat, repl in _NEG_REWRITES:
        out = pat.sub(repl, out)
    if len(out) <= max_chars:
        return out
    cut = out[:max_chars]
    comma = cut.rfind(",")
    return (cut[:comma] if comma >= max_chars // 2 else cut).rstrip(" ,;-.")


def _parse_json_obj(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.S)
    if fenced:
        cleaned = fenced.group(1).strip()
    s, e = cleaned.find("{"), cleaned.rfind("}")
    if s < 0 or e <= s:
        raise ValueError("vision model returned no JSON object")
    return json.loads(cleaned[s : e + 1])


def _image_data_url(path: Path, max_side: int = 1024) -> str:
    with Image.open(path) as im:
        rgb = im.convert("RGB")
        rgb.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        rgb.save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


async def describe_subject(
    kind: str,
    paths: list[Path],
    *,
    existing_descriptor: str = "",
    existing_details: str = "",
) -> dict[str, str]:
    """Generate `descriptor` and full top-to-bottom `details` from attached reference image(s) on the local VLM."""
    if not paths:
        raise ValueError("At least one reference image is required")
    if config.MOCK:
        if kind == "character":
            return {
                "descriptor": "a slender young adult with balanced proportions",
                "details": (
                    "shoulder-length dark hair parted at the center, oval face with arched brows and brown eyes, "
                    "straight nose bridge and full lips, warm medium skin tone, slender neck and defined collarbones, "
                    "proportioned chest and upper torso, tapered waist and flat abdomen, curved hips and toned legs "
                    "down to the ankles and feet"
                ),
            }
        return {
            "descriptor": f"a reference {kind}",
            "details": "clean geometry from top to base, matte finish, balanced proportions",
        }

    t0 = time.monotonic()
    is_char = kind == "character"
    system = CHAR_SUBJECT_SYSTEM if is_char else GENERIC_SUBJECT_SYSTEM.format(kind=kind)
    user_parts: list[dict[str, Any]] = []
    if existing_descriptor.strip() or existing_details.strip():
        user_parts.append({
            "type": "text",
            "text": (
                "Optional existing notes (keep any permanent physical facts consistent with the images, and write "
                "a complete top-to-bottom description grounded in the attached images): "
                f"descriptor={existing_descriptor.strip()!r}, details={existing_details.strip()!r}."
            ),
        })
    for idx, p in enumerate(paths[:6], start=1):
        label = (
            f"Reference Picture {idx} of the target character (inspect hair, face, skin, neck, shoulders, chest, "
            "torso, waist, hips, and lower body down to the bottom):"
            if is_char
            else f"Reference Picture {idx} of the {kind}:"
        )
        user_parts.append({"type": "text", "text": label})
        user_parts.append({"type": "image_url", "image_url": {"url": _image_data_url(p, max_side=1024)}})
    user_parts.append({"type": "text", "text": "Reply with JSON only matching the schema."})

    body: dict[str, Any] = {
        "model": config.LLM_MODEL,
        "temperature": 0.1,
        "max_tokens": 1100,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "subject_description", "schema": SUBJECT_DESCRIPTION_SCHEMA, "strict": True},
        },
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_parts},
        ],
    }
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    async with httpx.AsyncClient(timeout=180.0) as client:
        r = await client.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers)
    if r.status_code != 200:
        raise RuntimeError(f"Vision model returned HTTP {r.status_code}")
    raw = (r.json()["choices"][0]["message"].get("content") or "").strip()
    parsed = _parse_json_obj(raw)
    desc = _clean_subject_text(str(parsed.get("descriptor") or existing_descriptor), 180)
    if desc and desc.split(" ", 1)[0] in ("A", "An", "The"):
        desc = desc[0].lower() + desc[1:]
    details = _clean_subject_text(str(parsed.get("details") or existing_details), 1050)
    if not desc and not details:
        raise RuntimeError("Vision model returned an empty description")
    log.info(
        "subject description (%s, %d image(s)) done in %.1f s (%d + %d chars)",
        kind, len(paths[:6]), time.monotonic() - t0, len(desc), len(details),
    )
    return {"descriptor": desc, "details": details}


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
