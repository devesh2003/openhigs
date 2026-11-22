"""Evaluation metrics for rendered takes and scenes (Director QA and self-checks).

Per take (its kept window):
  - technical (director/metrics_worker.py, OpenCV): sharpness, motion, frozen and black share,
    flicker, hard cuts inside the clip; ArcFace identity against the characters' reference faces
  - audio (ffmpeg volumedetect): mean and peak loudness, silence
  - rubric (local Qwen VL on a labelled contact sheet plus the clip's planned shots): adherence to
    the shots, within-clip consistency, artifacts, aesthetics, on-screen text read back verbatim
  - narration (Gemini, which hears audio): how many expected spoken/narrated lines are heard
Per cut: pixel continuity of the last/first frames and a Qwen VL continuity rating.
Scores are 0-100; a take's score is a weighted mean of the metrics that apply to it, and a scene's
is 75% its clips and 25% its cuts.
"""
from __future__ import annotations

import asyncio
import base64
import difflib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

import httpx

from .. import config, hosted, media, settings
from .frames import Frames
from .models import FPS

log = logging.getLogger("studio.cine.evaluate")

WORKER_PYTHON = str(config.STUDIO_DIR.parent / "director-venv" / "bin" / "python")  # made by setup.sh (director)
METRICS_PYTHON = config.env("DIRECTOR_METRICS_PYTHON", WORKER_PYTHON)
WORKER = config.BACKEND_DIR / "director" / "metrics_worker.py"
AUDIO_WORKER = config.BACKEND_DIR / "director" / "audio_worker.py"
ASR_PYTHON = config.env("DIRECTOR_ASR_PYTHON", WORKER_PYTHON)
ASR_WORKER = config.BACKEND_DIR / "director" / "asr_worker.py"
QUOTED = re.compile(r"[\"\u201c]([^\"\u201d]{2,120})[\"\u201d]")
WEIGHTS = {"adherence": 0.30, "consistency": 0.20, "artifacts": 0.15, "aesthetic": 0.10, "text": 0.10,
           "identity": 0.10, "narration": 0.15}

TAKE_SYSTEM = (
    "You are a strict QA reviewer for AI-generated film clips. You get a grid of frames sampled in order from one "
    "clip (left to right, top to bottom; their times are listed in the text) and what the clip was supposed to show. "
    "Score each dimension 0-10 harshly and concretely: 10 flawless, 8 broadcast-ready with tiny flaws, 6 usable but "
    "clearly flawed, 4 major problems, 2 mostly wrong, 0 unrelated or broken. Reply with JSON only."
)
TAKE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["adherence", "consistency", "artifacts", "aesthetic", "text_seen", "text_correct", "shots", "issues"],
    "properties": {
        "adherence": {"type": "integer", "minimum": 0, "maximum": 10},
        "consistency": {"type": "integer", "minimum": 0, "maximum": 10},
        "artifacts": {"type": "integer", "minimum": 0, "maximum": 10},
        "aesthetic": {"type": "integer", "minimum": 0, "maximum": 10},
        "text_seen": {"type": "string"},
        "text_correct": {"type": "string", "enum": ["yes", "no", "none_expected"]},
        "shots": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                             "required": ["idx", "shown", "note"],
                                             "properties": {"idx": {"type": "integer"}, "shown": {"type": "boolean"},
                                                            "note": {"type": "string"}}}},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
}
CUT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["continuity", "differences"],
    "properties": {"continuity": {"type": "integer", "minimum": 0, "maximum": 10},
                   "differences": {"type": "array", "items": {"type": "string"}}},
}
NARRATION_SCHEMA_HINT = '{"heard": ["each spoken or narrated line, verbatim, in order"], "music": true|false}'


def _pct(score: float | None) -> float | None:
    """A 0-10 rating as 0-100."""
    return None if score is None else round(max(0.0, min(100.0, float(score) * 10)), 1)


async def _qwen_json(content: list[dict[str, Any]], system: str, schema: dict[str, Any], max_tokens: int = 1500) -> dict:
    if config.MOCK:
        return {}
    body = {"model": config.LLM_MODEL, "temperature": 0.0, "seed": 7, "max_tokens": max_tokens,  # repeatable scores
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {"type": "json_schema", "json_schema": {"name": "eval", "schema": schema, "strict": True}},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    async with httpx.AsyncClient(timeout=300.0) as c:
        r = await c.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, headers=headers)
    if r.status_code != 200:
        raise RuntimeError(f"local vision model HTTP {r.status_code}: {r.text[:200]}")
    from ..analysis import _parse_json_obj
    choice = r.json()["choices"][0]
    text = choice["message"].get("content") or ""
    try:
        return _parse_json_obj(text)
    except ValueError as e:
        raise ValueError(f"{e} (finish={choice.get('finish_reason')}, answer={text[:160]!r})") from e


async def _qwen_json_retry(content: list[dict[str, Any]], system: str, schema: dict[str, Any], max_tokens: int) -> dict:
    """One retry with twice the budget: long issue lists sometimes run out of tokens mid-JSON."""
    try:
        return await _qwen_json(content, system, schema, max_tokens)
    except ValueError as e:
        log.info("rubric retry after: %s", e)
        return await _qwen_json(content, system, schema, max_tokens * 2)


async def _gemini_once(target: dict[str, Any], system: str, parts: list[dict[str, Any]], timeout: float = 90.0) -> str:
    """One bounded generateContent call (evaluation must not stall on a busy provider's retries)."""
    body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 2000,
                                 "thinkingConfig": {"thinkingLevel": target["nothink"]}}}
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(f"{config.GEMINI_BASE_URL}/models/{target['id']}:generateContent", json=body,
                             headers={"x-goog-api-key": target["key"]})
    except httpx.HTTPError as e:
        raise hosted.HostedError(e.__class__.__name__) from e
    if r.status_code != 200:
        raise hosted.HostedError(f"HTTP {r.status_code}: {r.text[:200]}")
    cand = (r.json().get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or [] if not p.get("thought"))
    if not text.strip():
        raise hosted.HostedError(f"empty answer ({cand.get('finishReason')})")
    return text


def _image(path: Path, side: int = 1600) -> dict[str, Any]:
    from ..analysis import _image_data_url
    return {"type": "image_url", "image_url": {"url": _image_data_url(path, side)}}


async def _worker(job: dict[str, Any]) -> dict[str, Any]:
    if config.MOCK or not Path(METRICS_PYTHON).exists():
        return {"takes": {}, "pairs": {}}
    proc = await asyncio.create_subprocess_exec(METRICS_PYTHON, str(WORKER), stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(proc.communicate(json.dumps(job).encode()), 600)
    if proc.returncode != 0:
        log.warning("metrics worker failed: %s", err.decode(errors="replace")[-500:])
        return {"takes": {}, "pairs": {}}
    return json.loads(out or b"{}")


async def transcribe(video: Path, start: float, end: float, any_language: bool = False) -> dict[str, Any]:
    """Local speech-to-text of a time range (faster-whisper on CPU). `any_language` detects the language and
    adds an English translation when it is not English."""
    if config.MOCK or not Path(ASR_PYTHON).exists():
        return {"error": "no local speech-to-text available"}
    args = [str(video), f"{start:.3f}", f"{end:.3f}"] + (["--any-language"] if any_language else [])
    proc = await asyncio.create_subprocess_exec(ASR_PYTHON, str(ASR_WORKER), *args,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                env={**os.environ, "HF_HUB_DISABLE_TELEMETRY": "1"})
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 300)
    except asyncio.TimeoutError:
        proc.kill()
        return {"error": "speech-to-text timed out"}
    if proc.returncode != 0:
        return {"error": err.decode(errors="replace")[-300:]}
    return json.loads(out or b"{}")


async def analyze_audio(
    video: Path,
    start: float,
    end: float,
    *,
    cut_times: list[float] | None = None,
    segments: list[dict[str, Any]] | None = None,
    out_image: Path | None = None,
) -> dict[str, Any]:
    """Deterministic local audio analysis (loudness, beat/foley onsets, cut sync, speech-vs-music balance,
    hallucination & quiet-tail checks) + optional waveform/onset/speech timeline PNG."""
    if config.MOCK or not Path(METRICS_PYTHON).exists() or not AUDIO_WORKER.exists():
        return await _loudness(video, start, end)
    job = {
        "video": str(video),
        "start": float(start),
        "end": float(end),
        "cutTimes": list(cut_times or []),
        "segments": list(segments or []),
        "outImage": str(out_image) if out_image else None,
    }
    proc = await asyncio.create_subprocess_exec(
        METRICS_PYTHON, str(AUDIO_WORKER),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(json.dumps(job).encode()), 180)
    except asyncio.TimeoutError:
        proc.kill()
        return await _loudness(video, start, end)
    if proc.returncode != 0:
        log.warning("audio worker failed: %s", err.decode(errors="replace")[-300:])
        return await _loudness(video, start, end)
    try:
        data = json.loads(out or b"{}")
        # Keep legacy `audio` boolean key for backwards compatibility with existing callers/tests
        data["audio"] = bool(data.get("hasAudio"))
        return data
    except ValueError:
        return await _loudness(video, start, end)


async def _loudness(video: Path, start: float, end: float) -> dict[str, Any]:
    try:
        cmd = [config.FFMPEG, "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(video),
               "-af", "volumedetect", "-vn", "-f", "null", "-"]
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        _, err = await asyncio.wait_for(proc.communicate(), 120)
        text = err.decode(errors="replace")
        mean = re.search(r"mean_volume: (-?[\d.]+) dB", text)
        peak = re.search(r"max_volume: (-?[\d.]+) dB", text)
        if not mean:
            return {"audio": False}
        m = float(mean.group(1))
        return {"audio": True, "meanDb": m, "peakDb": float(peak.group(1)) if peak else None, "silent": m < -50}
    except (asyncio.TimeoutError, OSError) as e:
        return {"audio": None, "error": str(e)}


def expected_text(shots: list[dict[str, Any]]) -> list[str]:
    return [m.group(1).strip() for s in shots for m in QUOTED.finditer(s.get("action") or "")]


def expected_lines(shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"line": d.get("line"), "voiceover": bool(d.get("voiceover")), "speaker": d.get("speaker")}
            for s in shots for d in s.get("dialogue") or [] if d.get("line")]


def line_coverage(expected: list[str], heard: list[str]) -> dict[str, Any]:
    """Share of expected lines heard (best fuzzy match >= 0.75 of normalised words)."""
    norm = lambda t: re.sub(r"[^a-z0-9 ]+", "", (t or "").lower()).strip()  # noqa: E731
    heard_all = " ".join(norm(h) for h in heard)
    rows = []
    for line in expected:
        target = norm(line)
        best = 0.0
        if target and heard_all:
            words = heard_all.split()
            n = max(1, len(target.split()))
            for i in range(max(1, len(words) - n + 1)):
                window = " ".join(words[i:i + n + 2])
                best = max(best, difflib.SequenceMatcher(None, target, window).ratio())
        rows.append({"line": line, "match": round(best, 2), "heard": best >= 0.75})
    return {"lines": rows, "coverage": round(sum(r["heard"] for r in rows) / len(rows), 3) if rows else None}


class Evaluator:
    def __init__(self, service: Any) -> None:
        self.svc = service
        self.frames = Frames(service)

    def _chars(self, clip: dict[str, Any]) -> dict[str, list[str]]:
        """Characters routed to this clip with their reference image paths (for identity)."""
        out: dict[str, list[str]] = {}
        scene = self.svc.store.scene(clip["scene_id"])
        subjects = {s["handle"]: s for s in self.svc.store.subjects(scene["project_id"])}
        for r in clip.get("refs") or []:
            s = subjects.get(r.get("subject") or "")
            if not s or s.get("kind") != "character":
                continue
            paths = []
            for uid in s.get("assets") or []:
                up = self.svc.db.get_upload(uid)
                if up and up.get("kind") == "image":
                    paths.append(str(config.UPLOADS_DIR / f"{up['id']}.{up['ext']}"))
            if paths:
                out[s["handle"]] = paths
        return out

    async def _rubric(self, sheet: Path, clip: dict[str, Any], scene: dict[str, Any], times: list[float]) -> dict[str, Any]:
        shots = clip.get("shots") or []
        start = float(clip.get("startS") or 0)
        lines = [f"Shot {i} (from {max(0.0, float(s.get('startS') or 0) - start):.1f} s, {s.get('framing')}, "
                 f"{s.get('movement')}): {s.get('action')}" for i, s in enumerate(shots)]
        texts = expected_text(shots)
        subjects = {s["handle"]: s for s in self.svc.store.subjects(scene["project_id"])}
        cast = [f"@{h}: {(subjects[h].get('descriptor') or '')} {(subjects[h].get('details') or '')[:200]}".strip()
                for h in dict.fromkeys(r.get("subject") for r in clip.get("refs") or [] if r.get("subject"))
                if h in subjects]
        aspect = ((clip.get("resolvedConfig") or {}).get("output") or {}).get("aspect") or ""
        mobile_note = (
            "\nVERTICAL 9:16 MOBILE & IG SAFE-ZONE RULES (STRICT — DEDUCT FROM aesthetic/artifacts/adherence IF VIOLATED): "
            "1) Hero products/pouches must NOT fill >75% of the frame width edge-to-edge (needs comfortable breathing room on all 4 sides for 9:19.5 phone screens). "
            "2) On-screen titles/captions must stay inside the IG mobile safe zone (NOT in the top 14%, NOT in the bottom 25%, NOT touching/clipped at left or right edges). "
            "3) On-screen text must NEVER overlap printed packaging logos/wordmarks or people's faces. "
            "4) Check hands/fingers (no stiff, warped, or extra fingers; natural grips) and material textures (if dry porous freeze-dried fruit is expected, report any fresh/wet/smooth fruit as an issue)."
            if aspect == "9:16" else
            "\nCheck hands/fingers (no warped or extra fingers), stray/hallucinated text/URLs, and material textures accurately."
        )
        user = (f"Frame times (seconds into the clip): {', '.join(f'{t:.1f}' for t in times)}\n\n"
                "What this clip should show:\n" + "\n".join(lines) +
                ("\n\nSubjects (@handles in the shots):\n" + "\n".join(cast) if cast else "") +
                (f"\n\nOn-screen text expected (exact): {json.dumps(texts)}" if texts else
                 "\n\nNo on-screen text (titles, captions, overlays) is expected; overlay lettering is an issue.") +
                "\nPrinted text that belongs to objects in the scene (product packaging, labels, signs, logos on "
                "products) is not on-screen text: leave it out of text_seen and text_correct, but report it as an "
                "issue if it is misspelt, garbled, or obscured by overlay text." +
                mobile_note +
                "\n\nScore: adherence (shots shown as described), consistency (subjects and props keep shape, colour, "
                "count, wardrobe and setting across frames), artifacts (10 = flawless, 5 = minor flaws; deduct harshly for warped hands or faces, "
                "melting/morphing objects, extra limbs, flash frames, text colliding with logos/edges, or hallucinated footers), "
                "aesthetic (light, composition, mobile breathing room, polish). text_seen: every piece "
                "of overlay lettering visible (titles, captions), verbatim. text_correct: yes only if every expected string is "
                "legible, spelled exactly, and inside safe bounds; none_expected when none is expected and no overlay text appears. "
                "shots: one entry per planned shot. issues: concrete problems with times.")
        try:
            return await _qwen_json_retry([_image(sheet), {"type": "text", "text": user + " Keep each issue under 25 words; "
                                           "at most 6 issues."}], TAKE_SYSTEM, TAKE_SCHEMA, 2000)
        except Exception as e:  # the pixel metrics still stand
            log.warning("rubric for %s failed: %s", clip["id"], e)
            return {"error": str(e)[:300]}

    async def _narration(self, view, lines: list[dict[str, Any]], asr: dict[str, Any] | None = None) -> dict[str, Any]:
        """Expected spoken/narrated lines against what is heard via local speech-to-text (no flash models)."""
        asr = asr if asr is not None else await transcribe(view.video, view.keep_start / FPS, view.keep_end / FPS)
        if "error" not in asr:
            heard = [s["text"] for s in asr.get("segments") or []]
            return {"model": "faster-whisper (local)", "heard": heard, "segments": asr.get("segments") or [],
                    **line_coverage([ln["line"] for ln in lines], heard)}
        return {"error": f"local speech-to-text failed: {asr['error'][:200]}"}

    async def take(self, tid: str, out: Path, *, rubric: bool = True, narration: bool = True,
                   tech: dict[str, Any] | None = None) -> dict[str, Any]:
        view = self.frames.view(tid)
        clip = view.clip
        scene = self.svc.store.scene(clip["scene_id"])
        sheet = await self.frames.sheet(tid, 8, out)
        clean = await self.frames.sheet(tid, 8, out, labels=False)
        times = [round((f["frame"] - view.keep_start) / FPS, 2) for f in clean["frames"]]
        if tech is None:
            job = {"takes": [{"id": tid, "video": str(view.video), "keep_start": view.keep_start,
                              "keep_end": view.keep_end, "chars": self._chars(clip)}]}
            tech = (await _worker(job))["takes"].get(tid, {})
        lines = expected_lines(clip.get("shots") or [])
        clip_start = float(clip.get("startS") or 0.0)
        cut_times = [round(float(s.get("startS") or 0.0) - clip_start, 2)
                     for s in (clip.get("shots") or [])[1:]
                     if float(s.get("startS") or 0.0) - clip_start > 0.2]
        # Run speech-to-text whenever narration check is enabled (also catches unwanted hallucinated speech!)
        asr = await transcribe(view.video, view.keep_start / FPS, view.keep_end / FPS) if narration else None
        segs = (asr or {}).get("segments") if isinstance(asr, dict) and "error" not in asr else []
        tasks = [
            self._rubric(clean["sheet"], clip, scene, times) if rubric else asyncio.sleep(0, {}),
            self._narration(view, lines, asr=asr) if narration and lines else asyncio.sleep(0, None),
            analyze_audio(view.video, view.keep_start / FPS, view.keep_end / FPS,
                          cut_times=cut_times, segments=segs),
        ]
        rub, narr, audio = await asyncio.gather(*tasks)
        result = {"take": tid, "clip": clip["id"], "n": clip["idx"] + 1, "tier": self.frames.tier(view),
                  "keptSeconds": round(view.kept / FPS, 2), "sheet": str(sheet["sheet"]), "technical": tech,
                  "audio": audio, "rubric": rub, "expectedText": expected_text(clip.get("shots") or []),
                  "expectedLines": lines, "narration": narr}
        result["scores"] = score_take(result)
        return result

    async def scene(self, sid: str, out: Path, *, takes: dict[str, str] | None = None, rubric: bool = True,
                    narration: bool = True) -> dict[str, Any]:
        scene = self.svc.store.scene(sid)
        clips = [self.svc.store.clip(c) for c in scene.get("sequence") or []]
        chosen = []
        for c in clips:
            tid = (takes or {}).get(c["id"]) or c.get("selectedTake")
            job = self.svc.jobs.jobs.get(tid or "")
            if job and job.status == "done":
                chosen.append((c, tid))
        views = {tid: self.frames.view(tid) for _, tid in chosen}
        pairs = []
        for (a, ta), (b, tb) in zip(chosen, chosen[1:]):
            if b["idx"] != a["idx"] + 1 and b.get("kind", "scene") == "scene" == a.get("kind", "scene"):
                continue
            pairs.append((a, ta, b, tb, await self.frames.boundary(a["id"], b["id"], out, ta, tb)))
        job = {"takes": [{"id": tid, "video": str(views[tid].video), "keep_start": views[tid].keep_start,
                          "keep_end": views[tid].keep_end, "chars": self._chars(c)} for c, tid in chosen],
               "pairs": [{"id": f"{ta}|{tb}", "a": str(p["last"]["path"]), "b": str(p["first"]["path"])}
                         for _, ta, _, tb, p in pairs]}
        tech = await _worker(job)
        clip_results = []
        for c, tid in chosen:
            clip_results.append(await self.take(tid, out, rubric=rubric, narration=narration,
                                                tech=tech["takes"].get(tid, {})))
        cut_results = []
        for a, ta, b, tb, p in pairs:
            joined = bool(b.get("guides")) and (b["guides"][0].get("clip_id") == a["id"])
            rating: dict[str, Any] = {}
            if rubric:
                try:
                    clean_pair = Path(str(p["pair"]).replace(".jpg", "_clean.jpg"))
                    a_shot = ((a.get("shots") or [{}])[-1].get("action") or "")[:400]
                    b_shot = ((b.get("shots") or [{}])[0].get("action") or "")[:400]
                    rating = await _qwen_json_retry([_image(clean_pair if clean_pair.exists() else Path(p["pair"]), 1600),
                                                     {"type": "text", "text": (
                        "Left: the last frame of one clip. Right: the first frame of the next clip in the same film. "
                        f"Left was meant to show: {a_shot}\nRight was meant to show: {b_shot}\n"
                        "When the right shot deliberately shows a different subject, product variant, place or step, "
                        "that change is by design: judge only what both shots share (the same people, props, wardrobe, "
                        "light, palette and style) and whether the change reads as an intended cut. "
                        + ("The second clip is meant to continue straight on from the first frame, so they should look "
                           "almost identical." if joined else
                           "There is a camera cut between them, so framing may change, but the same objects, people, "
                           "wardrobe, colours, props and lighting must stay consistent.")
                        + " On-screen titles and captions may appear or disappear at a cut: ignore them and judge only "
                          "the physical scene. Rate continuity 0-10 (10 seamless, 7 a believable cut, 4 an obvious "
                          "mismatch, 0 unrelated) and list every concrete difference.")}],
                        "You check continuity between consecutive film shots. Reply with JSON only.", CUT_SCHEMA, 800)
                except Exception as e:
                    rating = {"error": str(e)[:200]}
            px = tech["pairs"].get(f"{ta}|{tb}", {})
            cut = {"from": a["id"], "to": b["id"], "takes": [ta, tb], "join": "continues" if joined else "cut",
                   "pixels": px, "rating": rating, "pair": str(p["pair"])}
            cut["score"] = score_cut(cut)
            cut_results.append(cut)
        clip_scores = [r["scores"]["overall"] for r in clip_results if r["scores"]["overall"] is not None]
        cut_scores = [c["score"] for c in cut_results if c["score"] is not None]
        mean = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
        overall = None
        if clip_scores:
            overall = mean(clip_scores) if not cut_scores else round(0.75 * mean(clip_scores) + 0.25 * mean(cut_scores), 1)
        missing = [c["id"] for c in clips if c["id"] not in {x["id"] for x, _ in chosen}]
        return {"scene": sid, "clips": clip_results, "cuts": cut_results, "missingTakes": missing,
                "scores": {"overall": overall, "clips": mean(clip_scores), "cuts": mean(cut_scores),
                           "coverage": round(len(chosen) / max(1, len(clips)), 2)}}


def score_take(r: dict[str, Any]) -> dict[str, Any]:
    rub, tech, narr = r.get("rubric") or {}, r.get("technical") or {}, r.get("narration") or {}
    parts: dict[str, float | None] = {k: _pct(rub.get(k)) for k in ("adherence", "consistency", "artifacts", "aesthetic")}
    tc = rub.get("text_correct")
    seen = str(rub.get("text_seen") or "").strip().strip("[]").strip()
    unexpected = bool(seen) and seen.lower().strip(".'\"") not in ("none", "no text", "n/a", "")
    if tc is None:
        parts["text"] = None
    elif r.get("expectedText"):
        parts["text"] = 100.0 if tc == "yes" else 0.0
    else:
        parts["text"] = 0.0 if unexpected else None  # lettering nobody asked for is a flaw
    ids = [v.get("p75", v.get("median")) for v in (tech.get("identity") or {}).values()
           if v.get("refFace") and v.get("median") is not None and float(v.get("faceRate") or 0) >= 0.2]
    parts["identity"] = round(max(0.0, min(100.0, (sum(ids) / len(ids) - 0.2) / 0.4 * 100)), 1) if ids else None
    parts["narration"] = round(narr["coverage"] * 100, 1) if isinstance(narr, dict) and narr.get("coverage") is not None else None
    used = {k: v for k, v in parts.items() if v is not None}
    overall = None
    if used:
        w = sum(WEIGHTS[k] for k in used)
        overall = sum(WEIGHTS[k] * v for k, v in used.items()) / w
        penalty = 0.0
        if float(tech.get("frozen") or 0) > 0.5:
            penalty += 15
        if float(tech.get("black") or 0) > 0.2:
            penalty += 15
        if r.get("expectedLines") and (r.get("audio") or {}).get("silent"):
            penalty += 20
        if (r.get("audio") or {}).get("hallucinations"):
            penalty += 12
        if len((tech.get("spikes") or [])) >= 2:
            penalty += 8
        overall = round(max(0.0, overall - penalty), 1)
    return {**parts, "overall": overall}


def score_cut(c: dict[str, Any]) -> float | None:
    rating = (c.get("rating") or {}).get("continuity")
    px = c.get("pixels") or {}
    vlm = _pct(rating)
    pixel = None
    if "histCorr" in px:
        if c["join"] == "continues":
            pixel = max(0.0, min(100.0, (px["structure"] * 0.6 + px["histCorr"] * 0.4) * 100))
        else:
            pixel = max(0.0, min(100.0, px["histCorr"] * 100 - max(0.0, px["colorDelta"] - 10) * 2))
    if vlm is None and pixel is None:
        return None
    if vlm is None:
        return round(pixel, 1)
    if pixel is None:
        return vlm
    w = 0.7 if c["join"] == "continues" else 0.85  # a camera cut changes composition by design
    return round(w * vlm + (1 - w) * pixel, 1)
