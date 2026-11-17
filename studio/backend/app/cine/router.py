"""Reference Router: picks at most 9 images, 3 videos and 3 audio clips (12 files) per clip.

Order of preference (cinematic-studios.md section 7):
  1. hard includes: every subject tagged in the clip's shots, pinned subjects, the voice of every
     speaking subject;
  2. compress: a subject with several angles becomes one auto-built reference sheet when the image
     budget is tight;
  3. extra angles and reference videos ranked by how often the clip's shots use the subject, then by
     continuity with the previous clip.
When every subject of the scene fits, the scene's whole cast rides in every clip, which keeps the
brief's subject definitions identical from clip to clip.
"""
from __future__ import annotations

from typing import Any, Callable

MAX_IMAGES, MAX_VIDEOS, MAX_AUDIOS, MAX_FILES = 9, 3, 3, 12
REF_MEDIA_S = (2.0, 15.0)
REF_VIDEO_TOTAL_S = 15.0
VISUAL_KINDS = ("character", "product", "prop", "location", "style", "motion")

DEFAULT_RETENTION = {
    "character": "fully_preserved", "product": "fully_preserved", "prop": "fully_preserved",
    "location": "partially_preserved", "style": "partially_preserved", "motion": "partially_preserved",
    "voice": "reference",
}


def _uses(shots: list[dict[str, Any]], handle: str) -> int:
    n = 0
    for s in shots:
        if handle in (s.get("subjects") or []):
            n += 2
        if f"@{handle}" in (s.get("action") or "").lower():
            n += 1
        if any((d.get("speaker") or "") == handle for d in s.get("dialogue") or []):
            n += 1
    return n


def route(*, clip_shots: list[dict[str, Any]], scene_shots: list[dict[str, Any]], subjects: list[dict[str, Any]],
          uploads: dict[str, dict[str, Any]], previous: list[str] | None = None,
          retention_overrides: dict[str, str] | None = None,
          make_sheet: Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any] | None] | None = None,
          budget: dict[str, int] | None = None, motions: list[str] | None = None,
          performers: list[str] | None = None, split_long_videos: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
    """Returns (refs, log). Each ref: upload_id, kind, subject, role, retention, sheet, name.
    `uploads` maps upload id -> upload row (kind, duration_s, name...). `make_sheet(subject, images)`
    returns an upload row for a combined sheet, or None. `motions` are motion subjects the scene asks
    somebody to perform and `performers` the characters who do: both ride in every clip, whatever
    the shot list tagged, because the clip is unusable without them."""
    b = {"images": MAX_IMAGES, "videos": MAX_VIDEOS, "audios": MAX_AUDIOS, "files": MAX_FILES, **(budget or {})}
    previous = previous or []
    overrides = retention_overrides or {}
    log: list[str] = []
    by_handle = {s["handle"]: s for s in subjects}

    in_clip = [h for h in dict.fromkeys(h for s in clip_shots for h in (s.get("subjects") or [])) if h in by_handle]
    for h in list(performers or []) + list(motions or []):
        if h in by_handle and h not in in_clip:
            in_clip.append(h)
            log.append(f"@{h}: rides in every clip because the scene asks for "
                       + ("its movement." if h in (motions or []) else "it to perform a motion reference."))
    pinned = [s["handle"] for s in subjects if s.get("pinned") and s["handle"] not in in_clip]
    in_scene = [h for h in dict.fromkeys(h for s in scene_shots for h in (s.get("subjects") or []))
                if h in by_handle and h not in in_clip and h not in pinned]
    speakers = [h for h in dict.fromkeys((d.get("speaker") or "") for s in clip_shots for d in s.get("dialogue") or [])
                if h in by_handle]

    def assets_of(s: dict[str, Any], kind: str) -> list[dict[str, Any]]:
        return [uploads[a] for a in s.get("assets") or [] if a in uploads and uploads[a]["kind"] == kind]

    def hero_count(handles: list[str]) -> int:
        return sum(1 for h in handles if assets_of(by_handle[h], "image"))

    # Whole cast when it fits, so every clip of the scene carries the same subject definitions.
    candidates = in_clip + pinned
    if hero_count(candidates + in_scene) <= b["images"]:
        candidates += in_scene
        if in_scene:
            log.append("Scene cast fits the budget: "
                       + ", ".join(f"@{h}" for h in in_scene) + " ride along for consistent definitions.")
        # Scene-level order, so <Subject N> numbering is the same in every clip of the scene.
        ranked = sorted(candidates, key=lambda h: (-_uses(scene_shots, h), h))
    else:
        skipped = [h for h in in_scene if assets_of(by_handle[h], "image")]
        if skipped:
            log.append("Budget too tight for the full scene cast; left out " + ", ".join(f"@{h}" for h in skipped) + ".")
        ranked = sorted(candidates, key=lambda h: (-_uses(clip_shots, h), h not in previous, candidates.index(h)))

    images: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    audios: list[dict[str, Any]] = []

    def ref(up: dict[str, Any], subject: dict[str, Any] | None, role: str, sheet: bool = False) -> dict[str, Any]:
        marker = overrides.get(up["id"]) or DEFAULT_RETENTION.get(role, "partially_preserved")
        return {"upload_id": up["id"], "kind": up["kind"], "subject": subject["handle"] if subject else None,
                "role": role, "retention": marker, "sheet": sheet, "name": up.get("name") or up["id"]}

    def files() -> int:
        return len(images) + len(videos) + len(audios)

    # 1. hero image per subject (or a sheet when it has several angles and the budget is tight)
    with_images = [h for h in ranked if assets_of(by_handle[h], "image")]
    tight = sum(len(assets_of(by_handle[h], "image")) for h in with_images) > b["images"]
    for h in with_images:
        s = by_handle[h]
        imgs = assets_of(s, "image")
        if len(images) >= b["images"] or files() >= b["files"]:
            log.append(f"@{h}: no image slot left; described in words only.")
            continue
        if tight and len(imgs) > 1 and make_sheet is not None:
            sheet = make_sheet(s, imgs[:4])
            if sheet:
                images.append(ref(sheet, s, s["kind"], sheet=True))
                log.append(f"@{h}: {min(4, len(imgs))} angles packed into one reference sheet.")
                continue
        images.append(ref(imgs[0], s, s["kind"]))
        log.append(f"@{h}: hero image {imgs[0].get('name') or imgs[0]['id']} ({s['kind']}).")

    # 2. voices for speaking subjects (audio always rides with a visual of the clip)
    for h in speakers:
        s = by_handle[h]
        v = uploads.get(s.get("voice") or "")
        if not v or v["kind"] != "audio":
            continue
        d = float(v.get("duration_s") or 0)
        if not REF_MEDIA_S[0] <= d <= REF_MEDIA_S[1] + 0.05:
            log.append(f"@{h}: voice sample is {d:.1f} s; references must be 2-15 s, so it was skipped.")
            continue
        if len(audios) >= b["audios"] or files() >= b["files"]:
            log.append(f"@{h}: no audio slot left for the voice.")
            continue
        if not images and not videos:
            log.append(f"@{h}: voice skipped because audio needs at least one image or video in the clip.")
            continue
        audios.append(ref(v, s, "voice"))
        log.append(f"@{h}: voice timbre from {v.get('name') or v['id']} (timbre only; the words come from the brief).")

    # 3. reference videos only for subjects this clip actually uses
    video_s = 0.0
    for h in ranked:
        if h not in in_clip:
            continue
        s = by_handle[h]
        for v in assets_of(s, "video"):
            d = float(v.get("duration_s") or 0)
            if (h in (motions or []) or split_long_videos) and d > REF_MEDIA_S[1]:
                d = REF_MEDIA_S[1]  # each clip gets its own timeline-distributed slice of a long reference video
            if not REF_MEDIA_S[0] <= d <= REF_MEDIA_S[1] + 0.05:
                log.append(f"@{h}: video {v.get('name') or v['id']} is {d:.1f} s; clip it to 2-15 s to use it.")
                continue
            if len(videos) >= b["videos"] or files() >= b["files"] or video_s + d > REF_VIDEO_TOTAL_S + 0.05:
                log.append(f"@{h}: video {v.get('name') or v['id']} left out (video budget).")
                continue
            videos.append(ref(v, s, s["kind"]))
            video_s += d
            log.append(f"@{h}: reference video {v.get('name') or v['id']} ({d:.1f} s).")

    # 4. extra angles while budget remains (not when the subject already has a sheet)
    for h in with_images:
        s = by_handle[h]
        if any(r["subject"] == h and r["sheet"] for r in images):
            continue
        for img in assets_of(s, "image")[1:]:
            if len(images) >= b["images"] or files() >= b["files"]:
                break
            images.append(ref(img, s, s["kind"]))
            log.append(f"@{h}: extra angle {img.get('name') or img['id']}.")

    text_only = [h for h in in_clip if not any(r["subject"] == h for r in images + videos)]
    if text_only:
        log.append("Described in words only (no reference attached): " + ", ".join(f"@{h}" for h in text_only) + ".")
    if not images and not videos and not audios:
        log.append("No references: the clip renders text-to-video (fl2va).")
    return images + videos + audios, log
