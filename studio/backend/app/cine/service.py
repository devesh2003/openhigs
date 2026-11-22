"""Cinematic studio orchestration: plan -> compile -> render -> pick takes -> extend -> stitch."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import random
import re
import shutil
import time
from typing import Any, Callable

from .. import config, settings
from ..jobs import Job, JobManager, ValidationError, new_id
from . import brief as brieflib
from . import clips as cliplib
from . import look as looklib
from . import shots as shotlib
from .llm import LLMError
from .models import (CONTINUITY, DEFAULT_AUDIO, DEFAULT_CONFIG, DEFAULT_LOOK, DIALOGUE_LANGUAGES, FPS, LOOK_FIELDS,
                     MASTER_TARGETS, POLICIES, QUALITIES, QUALITY_STEPS, SEAMS, SUBJECT_KINDS, TIERS, ASPECTS, ConfigError, clean_handle,
                     deep_merge, is_continuous, new_project, new_scene, new_subject, prune_overrides, resolve_audio,
                     resolve_config, resolve_look, sampling_plan, validate_config)
from .motion import MODES as MOTION_MODES
from .motion import motion_plan, motion_slice
from .router import route
from .sheets import sheet_maker
from .store import CineStore, NotFound

log = logging.getLogger("studio.cine")

ACTIVE = ("queued", "running")
CUT_RESOLUTIONS = ("draft", "1080p", "2k")


class StudioError(ValueError):
    """A user-facing 400."""


class Conflict(Exception):
    def __init__(self, message: str, custom: list[str]):
        super().__init__(message)
        self.message, self.custom = message, custom


class Finished(Exception):
    """A cancel of a take that already ended (a 409)."""


class Stale(Exception):
    """A PATCH pinned to a version that someone else has since replaced (a 409)."""

    def __init__(self, what: str, have: int, want: int):
        super().__init__(f"This {what} changed since you loaded it (version {have}, you had {want}); "
                         "reload it and apply your change again.")
        self.version = have


def check_version(doc: dict[str, Any], body: dict[str, Any], what: str) -> None:
    """Rejects a PATCH whose `ifVersion` is not the document's current version (UI and agent both write)."""
    want = body.get("ifVersion")
    have = int(doc.get("version") or 0)
    if want is not None and int(want) != have:
        raise Stale(what, have, int(want))


HANDLE_MENTION = r"(?<![A-Za-z0-9_-])@{}(?![A-Za-z0-9_-])"


def described(subjects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Subjects with an empty descriptor take the vision model's description of their picture."""
    return [{**s, "descriptor": s["autoDescriptor"]} if not (s.get("descriptor") or "").strip() and s.get("autoDescriptor")
            else s for s in subjects]


def _check_shot(i: int, s: Any) -> dict[str, Any]:
    """Shape-checks one PATCHed shot so a malformed field is a 400 naming it, not a 500. A single
    subject handle given as a string is taken as a one-item list."""
    where = f"Shot {i + 1}"
    if not isinstance(s, dict):
        raise StudioError(f"{where} must be an object.")
    s = dict(s)
    try:
        s["startS"] = float(s.get("startS") or 0)
    except (TypeError, ValueError):
        raise StudioError(f"{where}: startS must be a number of seconds.") from None
    if s.get("camera") and not isinstance(s["camera"], dict):
        raise StudioError(f"{where}: camera must be an object like {{\"lens\": \"50mm\"}}.")
    if isinstance(s.get("subjects"), str):
        s["subjects"] = [s["subjects"]] if s["subjects"].strip() else []
    for key in ("subjects", "performance", "dialogue"):
        if s.get(key) and not isinstance(s[key], list):
            raise StudioError(f"{where}: {key} must be a list.")
    for key in ("action", "sound"):
        if s.get(key) is not None and not isinstance(s[key], str):
            raise StudioError(f"{where}: {key} must be text.")
    return s


def _sig(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


class CineService:
    def __init__(self, db: Any, jobs: JobManager, bus: Any, upload_api: Callable[[dict[str, Any]], dict[str, Any]]):
        self.db, self.jobs, self.bus = db, jobs, bus
        self.store = CineStore(db)
        self.upload_api = upload_api
        self.make_sheet = sheet_maker(db)
        self._locks: dict[str, asyncio.Lock] = {}
        self._stitches: dict[str, asyncio.Task] = {}
        jobs.listeners.append(self.on_job_finished)

    async def start(self) -> None:
        self.repair_take_numbers()
        self.resume_waiting()

    def repair_take_numbers(self) -> None:
        """Takes numbered before numbers only grew can share one; keep the first and move the rest past
        the clip's highest number."""
        by_clip: dict[str, list[Job]] = {}
        for j in self.jobs.jobs.values():
            if j.kind == "clip" and (j.extra or {}).get("clip_id"):
                by_clip.setdefault(j.extra["clip_id"], []).append(j)
        for cid, takes in by_clip.items():
            takes.sort(key=lambda j: j.created_at)
            top = max(int(j.extra.get("take") or 0) for j in takes)
            seen: set[int] = set()
            for j in takes:
                no = int(j.extra.get("take") or 0)
                if no and no not in seen:
                    seen.add(no)
                    continue
                top += 1
                seen.add(top)
                self.jobs.update(j, extra={**j.extra, "take": top})
                log.info("renumbered take %s of %s: #%s -> #%s", j.id, cid, no, top)
            try:
                clip = self.store.clip(cid)
            except NotFound:
                continue
            if int(clip.get("takeCounter") or 0) < top:
                clip["takeCounter"] = top
                self.store.save_clip(clip)

    async def stop(self) -> None:
        for t in self._stitches.values():
            t.cancel()

    def lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    def notify(self, project_id: str, scene_id: str | None = None) -> None:
        msg: dict[str, Any] = {"type": "studio", "project_id": project_id}
        if scene_id:
            msg["scene_id"] = scene_id
        self.bus.publish(msg)

    # ------------------------------------------------------------ options

    def options(self) -> dict[str, Any]:
        return {
            "look": looklib.public_options(),
            "defaults": {"config": DEFAULT_CONFIG, "look": DEFAULT_LOOK, "audio": DEFAULT_AUDIO},
            "aspects": list(ASPECTS), "policies": list(POLICIES), "seams": list(SEAMS), "continuity": list(CONTINUITY), "tiers": list(TIERS),
            "masterTargets": list(MASTER_TARGETS), "subjectKinds": list(SUBJECT_KINDS),
            "languages": list(DIALOGUE_LANGUAGES), "grid": cliplib.grid_frames(), "fps": FPS,
            "costTable": cliplib.cost_table(),
            "qualities": [{"id": q, "label": q.capitalize(), "steps": list(QUALITY_STEPS[q])} for q in QUALITIES],
        }

    # ------------------------------------------------------------ serialization

    def _upload(self, uid: str | None) -> dict[str, Any] | None:
        up = self.db.get_upload(uid) if uid else None
        return self.upload_api(up) if up else None

    def subject_api(self, s: dict[str, Any]) -> dict[str, Any]:
        info = [a for a in (self._upload(u) for u in s.get("assets") or []) if a]
        return {**s, "assetInfo": info, "voiceInfo": self._upload(s.get("voice"))}

    def takes_of(self, clip_id: str) -> list[Job]:
        return sorted((j for j in self.jobs.jobs.values()
                       if j.kind == "clip" and (j.extra or {}).get("clip_id") == clip_id),
                      key=lambda j: j.created_at)

    def clip_status(self, clip: dict[str, Any], takes: list[Job]) -> str:
        if any(t.status == "running" for t in takes):
            return "rendering"
        if any(t.status == "queued" for t in takes):
            return "queued"
        if clip.get("pendingTakes") and clip.get("waitingFor"):
            return "waiting"
        if any(t.status == "done" for t in takes):
            return "done"
        if takes and all(t.status in ("error",) for t in takes):
            return "error"
        return "idle"

    def clip_api(self, clip: dict[str, Any]) -> dict[str, Any]:
        takes = self.takes_of(clip["id"])
        refs = []
        for r in clip.get("refs") or []:
            up = self._upload(r["upload_id"])
            refs.append({**r, "thumb_url": (up or {}).get("thumb_url"), "url": (up or {}).get("url"),
                         "name": (up or {}).get("name") or r.get("name")})
        sig = clip.get("renderSig")
        stale = clip.get("stale", False) or any(
            t.status == "done" and (t.extra or {}).get("render_sig") not in (None, sig) for t in takes
            if t.id == clip.get("selectedTake"))
        return {**clip, "refs": refs, "takes": [self.jobs.to_api(t) for t in takes],
                "status": self.clip_status(clip, takes), "stale": stale}

    def scene_api(self, scene: dict[str, Any], project: dict[str, Any] | None = None) -> dict[str, Any]:
        project = project or self.store.project(scene["project_id"])
        by_id = {c["id"]: c for c in self.store.clips(scene["id"])}
        ordered = [by_id[c] for c in scene.get("sequence") or [] if c in by_id]
        ordered += [c for c in by_id.values() if c["id"] not in (scene.get("sequence") or [])]
        clips = [self.clip_api(c) for c in ordered]
        remaining = sum(c.get("estimateS", 0) for c in clips if c["status"] in ("idle", "error") and not c["takes"])
        cfg = resolve_config(project, scene)
        look = shotlib.effective_look(resolve_look(project, scene), project.get("resolvedLook") or {})
        plan = scene.get("plan")
        if plan and plan.get("confidential"):
            # the withheld originals stay in the database; the UI only shows what the cloud saw
            plan = {**plan, "confidential": {k: v for k, v in plan["confidential"].items() if k != "vault"}}
        return {**{k: v for k, v in scene.items() if k not in ("cut", "plan")}, "plan": plan,
                "cuts": scene.get("cuts") or {},
                "effective": {"config": cfg, "look": look}, "clips": clips,
                "estimateS": round(remaining * int(cfg["takes"])), "warnings": scene.get("warnings") or []}

    def bundle(self, pid: str) -> dict[str, Any]:
        project = self.store.project(pid)
        return {
            "project": project,
            "effective": {"config": resolve_config(project),
                          "look": shotlib.effective_look(resolve_look(project), project.get("resolvedLook") or {}),
                          "audio": resolve_audio(project)},
            "subjects": [self.subject_api(s) for s in self.store.subjects(pid)],
            "scenes": [self.scene_api(s, project) for s in self.store.scenes(pid)],
        }

    def projects(self) -> list[dict[str, Any]]:
        return [{"id": p["id"], "name": p["name"], "updated_at": p.get("updated_at"),
                 "scenes": len(self.store.scenes(p["id"]))} for p in self.store.projects()]

    # ------------------------------------------------------------ projects, subjects, scenes

    def create_project(self, name: str) -> dict[str, Any]:
        name = (name or "").strip()[:80] or "Untitled project"
        p = self.store.save_project(new_project(new_id("p"), name))
        return self.bundle(p["id"])

    def clone_project(self, pid: str, name: str = "") -> dict[str, Any]:
        """Deep-clone a project (subjects, scenes, compiled clips, finished takes, and scene cuts)
        into a standalone Studio project so QA fixes or alternate cuts leave the base project intact."""
        src_proj = self.store.project(pid)
        now = time.time()
        new_pid = new_id("p")
        dst_proj = copy.deepcopy(src_proj)
        dst_proj.update({"id": new_pid, "name": (name or f"{src_proj['name']}-qa").strip()[:80],
                         "created_at": now, "updated_at": now})
        self.store.save_project(dst_proj)

        for s in self.store.subjects(pid):
            ns = copy.deepcopy(s)
            ns.update({"id": new_id("s"), "project_id": new_pid, "created_at": now, "updated_at": now})
            self.store.save_subject(ns)

        src_scenes = self.store.scenes(pid)
        scene_map = {sc["id"]: new_id("sc") for sc in src_scenes}
        clip_map: dict[str, str] = {}
        take_map: dict[str, str] = {}
        src_clips_by_scene: dict[str, list[dict[str, Any]]] = {}

        for sc in src_scenes:
            c_list = self.store.clips(sc["id"])
            src_clips_by_scene[sc["id"]] = c_list
            for c in c_list:
                clip_map[c["id"]] = new_id("c")
                for j in self.takes_of(c["id"]):
                    if j.status == "done":
                        take_map[j.id] = new_id("j")

        def _link_or_copy(src_file: Any, dst_file: Any) -> bool:
            if not src_file.exists():
                return False
            dst_file.unlink(missing_ok=True)
            try:
                os.link(src_file, dst_file)
            except OSError:
                shutil.copy2(src_file, dst_file)
            return True

        for sc in src_scenes:
            new_sid = scene_map[sc["id"]]
            for c in src_clips_by_scene[sc["id"]]:
                new_cid = clip_map[c["id"]]
                for old_j in self.takes_of(c["id"]):
                    if old_j.id not in take_map:
                        continue
                    new_tid = take_map[old_j.id]
                    has_mp4 = _link_or_copy(config.OUTPUTS_DIR / f"{old_j.id}.mp4",
                                            config.OUTPUTS_DIR / f"{new_tid}.mp4")
                    has_jpg = _link_or_copy(config.OUTPUTS_DIR / f"{old_j.id}.jpg",
                                            config.OUTPUTS_DIR / f"{new_tid}.jpg")
                    nj = copy.deepcopy(old_j)
                    nj.id = new_tid
                    if has_mp4:
                        nj.video_url = f"/media/outputs/{new_tid}.mp4"
                    if has_jpg:
                        nj.thumb_url = f"/media/outputs/{new_tid}.jpg"
                    nj.params = {**(old_j.params or {}), "clip_id": new_cid}
                    nx = copy.deepcopy(old_j.extra or {})
                    nx.update({"clip_id": new_cid, "scene_id": new_sid, "project_id": new_pid})
                    if nx.get("guide_take") in take_map:
                        nx["guide_take"] = take_map[nx["guide_take"]]
                    nj.extra = nx
                    self.jobs.jobs[new_tid] = nj
                    self.db.save_job(nj.to_db())

                nc = copy.deepcopy(c)
                nc.update({"id": new_cid, "scene_id": new_sid, "pendingTakes": 0, "waitingFor": None,
                           "clonedFrom": c["id"]})
                if nc.get("anchor") in clip_map:
                    nc["anchor"] = clip_map[nc["anchor"]]
                for g in nc.get("guides") or []:
                    if g.get("clip_id") in clip_map:
                        g["clip_id"] = clip_map[g["clip_id"]]
                if nc.get("selectedTake") in take_map:
                    nc["selectedTake"] = take_map[nc["selectedTake"]]
                else:
                    nc["selectedTake"] = None
                self.store.save_clip(nc)

            nsc = copy.deepcopy(sc)
            nsc.update({"id": new_sid, "project_id": new_pid, "clonedFrom": sc["id"],
                        "sequence": [clip_map[cid] for cid in (sc.get("sequence") or []) if cid in clip_map]})
            cuts = copy.deepcopy(sc.get("cuts") or {})
            for res, cut in cuts.items():
                if cut.get("status") == "done" and cut.get("url"):
                    old_name = cut["url"].rsplit("/", 1)[-1]
                    new_name = f"cine_{new_sid}_{res}_1.mp4"
                    if _link_or_copy(config.OUTPUTS_DIR / old_name, config.OUTPUTS_DIR / new_name):
                        cut["url"] = f"/media/outputs/{new_name}"
                        old_jpg = old_name.rsplit(".", 1)[0] + ".jpg"
                        new_jpg = new_name.rsplit(".", 1)[0] + ".jpg"
                        if _link_or_copy(config.OUTPUTS_DIR / old_jpg, config.OUTPUTS_DIR / new_jpg):
                            cut["thumb_url"] = f"/media/outputs/{new_jpg}"
            nsc["cuts"] = cuts
            self.store.save_scene(nsc)

        self.notify(new_pid)
        return {**self.bundle(new_pid), "idMap": {"scenes": scene_map, "clips": clip_map, "takes": take_map}}

    def patch_project(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        p = self.store.project(pid)
        check_version(p, body, "project")
        if body.get("name") is not None:
            p["name"] = str(body["name"]).strip()[:80] or p["name"]
        for key in ("config", "look", "audio"):
            if body.get(key) is not None:
                p[key] = prune_overrides(deep_merge(p.get(key) or {}, body[key]))
        if body.get("look") is not None:
            # A field the user set explicitly no longer needs its auto resolution.
            for f in LOOK_FIELDS:
                if (p["look"].get(f) or "auto") != "auto":
                    (p.get("resolvedLook") or {}).pop(f, None)
        try:
            resolve_config(p)
            for s in self.store.scenes(pid):
                resolve_config(p, s)
        except ConfigError as e:
            raise StudioError(str(e)) from e
        audio = resolve_audio(p)
        if audio["music"] not in ("h3", "none"):
            raise StudioError("audio.music must be h3 or none")
        self.store.save_project(p)
        if body.get("config") is not None:
            for s in self.store.scenes(pid):
                self._refresh_clips(s["id"])
        self.notify(pid)
        return self.bundle(pid)

    async def delete_project(self, pid: str) -> None:
        self.store.project(pid)
        async with self.lock(f"project:{pid}"):
            for scene in self.store.scenes(pid):
                for job in self._delete_scene_takes(scene["id"]):
                    await self.jobs.delete(job)
            self.store.delete_project(pid)

    def _subject_fields(self, s: dict[str, Any], body: dict[str, Any], pid: str) -> None:
        if body.get("handle") is not None:
            h = clean_handle(body["handle"])
            if any(o["handle"] == h and o["id"] != s["id"] for o in self.store.subjects(pid)):
                raise StudioError(f"@{h} already exists in this project.")
            s["handle"] = h
        if body.get("kind") is not None:
            if body["kind"] not in SUBJECT_KINDS:
                raise StudioError(f"kind must be one of {SUBJECT_KINDS}")
            s["kind"] = body["kind"]
        if body.get("descriptor") is not None:
            s["descriptor"] = str(body["descriptor"]).strip()[:240]
        if body.get("details") is not None:
            s["details"] = str(body["details"]).strip()[:1200]
        if body.get("motionMode") is not None:
            if body["motionMode"] not in MOTION_MODES:
                raise StudioError(f"motionMode must be one of {MOTION_MODES}")
            s["motionMode"] = body["motionMode"]
        if body.get("motionWho") is not None:
            s["motionWho"] = str(body["motionWho"]).strip()[:300]
        if body.get("assets") is not None:
            ids = []
            for uid in body["assets"]:
                up = self.db.get_upload(uid)
                if not up:
                    raise StudioError(f"Asset {uid} not found.")
                if up["kind"] not in ("image", "video"):
                    raise StudioError("Subject references are images or short videos; voices go in the voice slot.")
                if uid not in ids:
                    ids.append(uid)
            s["assets"] = ids[:12]
        if "voice" in body:
            v = body["voice"]
            if v:
                up = self.db.get_upload(v)
                if not up or up["kind"] != "audio":
                    raise StudioError("The voice must be an audio asset.")
            s["voice"] = v or None
        if body.get("pinned") is not None:
            s["pinned"] = bool(body["pinned"])
        if body.get("tags") is not None:
            s["tags"] = [str(t).strip()[:40] for t in body["tags"] if str(t).strip()][:20]

    def create_subject(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        self.store.project(pid)
        try:
            handle = clean_handle(body.get("handle") or "")
        except ConfigError as e:
            raise StudioError(str(e)) from e
        kind = body.get("kind") or "character"
        s = new_subject(new_id("s"), pid, handle, kind if kind in SUBJECT_KINDS else "character")
        self._subject_fields(s, {**body, "handle": handle}, pid)
        self.store.save_subject(s)
        self.notify(pid)
        return self.subject_api(s)

    def _refresh_project_clips(self, pid: str) -> None:
        for sc in self.store.scenes(pid):
            if sc.get("shots"):
                self._refresh_clips(sc["id"])

    def patch_subject(self, sid: str, body: dict[str, Any]) -> dict[str, Any]:
        s = self.store.subject(sid)
        check_version(s, body, "subject")
        old_handle = s["handle"]
        try:
            self._subject_fields(s, body, s["project_id"])
        except ConfigError as e:
            raise StudioError(str(e)) from e
        self.store.save_subject(s)
        if s["handle"] != old_handle:
            self._rename_mentions(s["project_id"], old_handle, s["handle"])
        if any(k in body for k in ("descriptor", "details", "assets", "voice", "motionMode", "motionWho", "pinned")):
            self._refresh_project_clips(s["project_id"])
        self.notify(s["project_id"])
        return self.subject_api(s)

    def _rename_mentions(self, pid: str, old: str, new: str) -> None:
        """A renamed handle keeps its scenes: @old becomes @new in prompts and shots."""
        pat = re.compile(HANDLE_MENTION.format(re.escape(old)), re.I)

        def sub(text: Any) -> Any:
            return pat.sub(f"@{new}", text) if isinstance(text, str) else text

        for sc in self.store.scenes(pid):
            before = json.dumps([sc.get("prompt"), sc.get("shots")], sort_keys=True)
            sc["prompt"] = sub(sc.get("prompt") or "")
            for shot in sc.get("shots") or []:
                shot["action"] = sub(shot.get("action"))
                shot["sound"] = sub(shot.get("sound"))
                shot["subjects"] = [new if h == old else h for h in shot.get("subjects") or []]
                for perf in shot.get("performance") or []:
                    if perf.get("subject") == old:
                        perf["subject"] = new
                for d in shot.get("dialogue") or []:
                    if d.get("speaker") == old:
                        d["speaker"] = new
            if json.dumps([sc.get("prompt"), sc.get("shots")], sort_keys=True) != before:
                self.store.save_scene(sc)
                if sc.get("shots"):
                    self._refresh_clips(sc["id"])

    async def describe_subject(self, sid: str) -> dict[str, Any]:
        async with self.lock(f"subject:{sid}"):
            return await self._describe_subject(sid)

    async def _describe_subject(self, sid: str) -> dict[str, Any]:
        from .. import analysis

        s = self.store.subject(sid)
        image_uploads = []
        image_paths = []
        for uid in s.get("assets") or []:
            up = self.db.get_upload(uid)
            if up and up.get("kind") == "image":
                p = config.UPLOADS_DIR / f"{up['id']}.{up['ext']}"
                if p.exists():
                    image_uploads.append(up)
                    image_paths.append(p)
        if not image_paths:
            raise StudioError("Attach at least one reference image first.")
        try:
            out = await analysis.describe_subject(
                s.get("kind") or "character",
                image_paths,
                existing_descriptor=s.get("descriptor") or "",
                existing_details=s.get("details") or "",
            )
        except Exception as e:
            log.warning("describe_subject(%s) failed: %s", sid, e)
            raise StudioError(f"Could not generate description from attached images ({e}).") from e
        s = self.store.subject(sid)  # edits made while the vision model ran are kept
        s["descriptor"] = str(out.get("descriptor") or s.get("descriptor") or "").strip()[:240]
        s["details"] = str(out.get("details") or s.get("details") or "").strip()[:1200]
        if s["descriptor"]:
            s["autoDescriptor"] = s["descriptor"]
            s["autoFor"] = image_uploads[0]["id"]
        self.store.save_subject(s)
        self._refresh_project_clips(s["project_id"])
        self.notify(s["project_id"])
        return self.subject_api(s)

    def delete_subject(self, sid: str) -> None:
        s = self.store.subject(sid)
        self.store.delete_subject(sid)
        self.notify(s["project_id"])

    def forget_upload(self, uid: str) -> None:
        """An asset was deleted: drop it from every subject that used it."""
        for p in self.store.projects():
            for s in self.store.subjects(p["id"]):
                if uid in (s.get("assets") or []) or s.get("voice") == uid:
                    s["assets"] = [a for a in s.get("assets") or [] if a != uid]
                    if s.get("voice") == uid:
                        s["voice"] = None
                    self.store.save_subject(s)
                    self.notify(p["id"])

    def create_scene(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        project = self.store.project(pid)
        idx = len(self.store.scenes(pid))
        scene = new_scene(new_id("sc"), pid, idx, (body.get("title") or f"Scene {idx + 1}").strip()[:80])
        self._scene_fields(scene, body, project)
        self.store.save_scene(scene)
        self.notify(pid, scene["id"])
        return self.scene_api(scene, project)

    def _scene_fields(self, scene: dict[str, Any], body: dict[str, Any], project: dict[str, Any]) -> None:
        if body.get("title") is not None:
            scene["title"] = str(body["title"]).strip()[:80] or scene["title"]
        if body.get("prompt") is not None:
            scene["prompt"] = body["prompt"]
        if body.get("durationS") is not None:
            d = float(body["durationS"])
            if not 2.0 <= d <= 600.0:
                raise StudioError("Scene duration must be 2-600 seconds.")
            scene["durationS"] = round(d, 3)
        if body.get("configOverrides") is not None:
            scene["configOverrides"] = prune_overrides(deep_merge(scene.get("configOverrides") or {},
                                                                  body["configOverrides"]))
            try:
                resolve_config(project, scene)
            except ConfigError as e:
                raise StudioError(str(e)) from e
        if body.get("lookOverrides") is not None:
            scene["lookOverrides"] = prune_overrides(deep_merge(scene.get("lookOverrides") or {},
                                                                body["lookOverrides"]))
        if body.get("typography") is not None:
            plan = dict(scene.get("plan") or {})
            plan["typography"] = str(body["typography"]).strip()
            plan["edited"] = True
            scene["plan"] = plan
        if body.get("shots") is not None:
            scene["shots"] = self._clean_shots(body["shots"], float(scene["durationS"]))
            if scene.get("plan"):
                scene["plan"]["edited"] = True

    def _clean_shots(self, raw: list[dict[str, Any]], duration: float) -> list[dict[str, Any]]:
        lib = looklib.library()
        framings = {o["id"] for o in lib["framing"]}
        movements = {o["id"] for o in lib["movement"]}
        out = []
        for s in sorted((_check_shot(i, s) for i, s in enumerate(raw)), key=lambda s: s["startS"]):
            start = 0.0 if not out else round(round(s["startS"] * FPS) / FPS, 4)
            if out and (start <= out[-1]["startS"] or start >= duration):
                raise StudioError("Shot start times must increase and stay inside the scene.")
            cam = s.get("camera") or None
            out.append({
                "idx": len(out), "startS": start,
                "framing": s.get("framing") if s.get("framing") in framings else "medium",
                "movement": s.get("movement") if s.get("movement") in movements else "static",
                "camera": {k: cam.get(k) for k in ("lens", "aperture", "focalMm") if cam.get(k)} if cam else None,
                "subjects": [str(h).lower().lstrip("@") for h in s.get("subjects") or []],
                "action": str(s.get("action") or "").strip(),
                "performance": [p for p in s.get("performance") or [] if isinstance(p, dict)],
                "dialogue": [d for d in s.get("dialogue") or [] if isinstance(d, dict) and d.get("line")],
                "sound": str(s.get("sound") or "").strip(),
            })
        return out

    def patch_scene(self, sid: str, body: dict[str, Any]) -> dict[str, Any]:
        scene = self.store.scene(sid)
        check_version(scene, body, "scene")
        project = self.store.project(scene["project_id"])
        self._scene_fields(scene, body, project)
        self.store.save_scene(scene)
        if body.get("configOverrides") is not None:
            self._refresh_clips(sid)
        self.notify(project["id"], sid)
        return self.scene_api(self.store.scene(sid), project)

    def _refresh_clips(self, sid: str) -> None:
        """Re-apply render settings (quality, steps, takes, aspect) to compiled clips without re-planning
        their boundaries; clip-size changes still need a Compile. Switching continuity changes which
        joins are anchored, so it recompiles the scene."""
        scene = self.store.scene(sid)
        want = resolve_config(self.store.project(scene["project_id"]), scene)["clip"]["continuity"]
        if scene.get("compiled") and scene.get("shots") and scene["compiled"].get("continuity", "cuts") != want:
            try:
                self._compile(sid, overwrite_custom=False)
                return
            except Conflict:
                scene = self.store.scene(sid)
                scene["warnings"] = ["Clips with hand-edited briefs were kept; compile to apply the new continuity."]
                self.store.save_scene(scene)
            except (StudioError, ConfigError) as e:
                log.warning("could not recompile %s: %s", sid, e)
        for clip in self.store.clips(sid):
            try:
                self._recompile_one(clip["id"])
            except (StudioError, NotFound, ConfigError) as e:
                log.warning("could not refresh clip %s: %s", clip["id"], e)

    def _delete_scene_takes(self, sid: str) -> list[Job]:
        doomed = []
        for clip in self.store.clips(sid):
            doomed += self.takes_of(clip["id"])
        return doomed

    async def delete_scene(self, sid: str) -> None:
        scene = self.store.scene(sid)
        async with self.lock(f"project:{scene['project_id']}"):
            for job in self._delete_scene_takes(sid):
                await self.jobs.delete(job)
            self.store.delete_scene(sid)
            for i, s in enumerate(self.store.scenes(scene["project_id"])):
                s["idx"] = i
                self.store.save_scene(s)
        self.notify(scene["project_id"])

    def reorder_scenes(self, pid: str, ids: list[str]) -> dict[str, Any]:
        scenes = {s["id"]: s for s in self.store.scenes(pid)}
        if set(ids) != set(scenes):
            raise StudioError("Reorder needs every scene id of the project exactly once.")
        for i, sid in enumerate(ids):
            scenes[sid]["idx"] = i
            self.store.save_scene(scenes[sid])
        self.notify(pid)
        return self.bundle(pid)

    # ------------------------------------------------------------ plan

    async def _describe_subjects(self, scene: dict[str, Any], subjects: list[dict[str, Any]]) -> None:
        """Subjects the scene uses that have a picture but no descriptor get one from the vision model
        (saved as autoDescriptor), so their brief line names a look instead of a handle."""
        from .. import analysis
        used = {s["handle"] for s in shotlib.relevant_subjects(scene, subjects)}
        for s in subjects:
            if s["handle"] not in used or s["kind"] not in ("character", "product", "prop", "style") or (s.get("descriptor") or "").strip():
                continue
            hero = next((self.db.get_upload(a) for a in s.get("assets") or []
                         if (self.db.get_upload(a) or {}).get("kind") == "image"), None)
            if not hero or s.get("autoFor") == hero["id"]:
                continue
            text = await analysis.describe_identity(config.UPLOADS_DIR / f"{hero['id']}.{hero['ext']}")
            if text:
                s["autoDescriptor"], s["autoFor"] = text, hero["id"]
                try:
                    fresh = self.store.subject(s["id"])
                except NotFound:
                    continue
                fresh["autoDescriptor"], fresh["autoFor"] = text, hero["id"]
                self.store.save_subject(fresh)

    async def _motion_notes(self, motion: dict[str, Any], subjects: list[dict[str, Any]],
                            uploads: dict[str, dict[str, Any]]) -> str:
        """What each performed motion video shows, timestamped, so the shots describe those moves."""
        analyst = getattr(self.jobs, "analyst", None)
        by_handle = {s["handle"]: s for s in subjects}
        out = []
        for h, m in motion.items():
            video = next((uploads[a] for a in by_handle[h].get("assets") or [] if (uploads.get(a) or {}).get("kind") == "video"), None)
            if not video:
                continue
            text = None
            if analyst is not None:
                try:
                    text = await analyst.ensure(video["id"])
                except Exception as e:  # the plan still works from the prompt alone
                    log.warning("motion breakdown of %s failed: %s", video["id"], e)
            who = ", ".join(f"@{p} takes {f}" for p, f in zip(m["performers"], m["figures"])) or "the characters"
            if m["mode"] == "transfer":
                who = ", ".join(f"@{p} copies {f}" for p, f in zip(m["performers"], m["figures"])) or "the characters"
            out.append(f"@{h} is a {float(video.get('duration_s') or 0):.1f} s motion video; the scene runs on it 1:1 "
                       f"from 0 s. Performers: {who}.\n" + (f"What it shows:\n{text.strip()}" if text else
                                                             "(no breakdown available; describe the moves the prompt names)"))
        return "\n\n".join(out)

    async def plan(self, sid: str, method: str = "llm", force: bool = False) -> dict[str, Any]:
        async with self.lock(sid):
            scene = self.store.scene(sid)
            project = self.store.project(scene["project_id"])
            subjects = self.store.subjects(project["id"])
            warnings = []
            if config.MOCK and method == "llm":
                method = "heuristic"
                warnings.append("Mock mode: shots planned by the built-in heuristic planner, not the LLM.")
            look = shotlib.effective_look(resolve_look(project, scene), project.get("resolvedLook") or {})
            audio = resolve_audio(project)
            continuous = is_continuous(resolve_config(project, scene))
            h = shotlib.plan_hash(scene, look, subjects, audio, method, continuous, settings.confidential())
            if not force and scene.get("plan") and scene["plan"].get("hash") == h and scene.get("shots"):
                return self.scene_api(scene, project)
            prev = [s for s in self.store.scenes(project["id"]) if s["idx"] == scene["idx"] - 1 and s.get("plan")]
            context = prev[0]["plan"].get("summary", "") if prev else ""
            uploads = {uid: up for s in subjects for uid in s.get("assets") or [] if (up := self.db.get_upload(uid))}
            motion = motion_plan(scene, subjects, uploads)
            by_handle = {s["handle"]: s for s in subjects}
            for mh, m in motion.items():
                dur = max((float(uploads[a].get("duration_s") or 0) for a in by_handle[mh].get("assets") or []
                           if uploads.get(a, {}).get("kind") == "video"), default=0.0)
                if dur and float(scene["durationS"]) > dur + 0.5:
                    warnings.append(f"@{mh} is {dur:.1f} s but the scene is {float(scene['durationS']):.1f} s: past "
                                    f"{dur:.1f} s the performers have no recorded moves and later clips reuse the "
                                    f"clip's end. Set the scene to {dur:.1f} s for one continuous performance.")
                if not m["performers"]:
                    warnings.append(f"@{mh} is mentioned but no character is said to perform it; write "
                                    f"\"@name and @name do @{mh}\".")
            planned_from = (scene.get("prompt"), scene.get("durationS"))
            try:
                if method == "llm":
                    await self._describe_subjects(scene, subjects)
                subjects = described(subjects)
                motion_notes = await self._motion_notes(motion, subjects, uploads) if method == "llm" else ""
                cfg_plan = resolve_config(project, scene)
                result = await shotlib.plan_scene(scene, look, subjects, audio, method, context, continuous,
                                                  motion=motion, motion_notes=motion_notes,
                                                  aspect=cfg_plan["output"].get("aspect", ""))
            except (shotlib.PlanError, LLMError) as e:
                raise StudioError(str(e)) from e
            scene = self.store.scene(sid)
            if (scene.get("prompt"), scene.get("durationS")) != planned_from:
                warnings.append("The prompt or duration changed while planning; these shots follow the earlier "
                                "version. Plan again to use the current one.")
            scene["shots"] = result["shots"]
            scene["plan"] = {"hash": h, "method": result["method"], "at": result["at"],
                             "summary": result["summary"], "soundscape": result["soundscape"],
                             "music": result["music"], "typography": result.get("typography", ""),
                             "tempo": result["tempo"],
                             "continuity": "continuous" if continuous else "cuts",
                             **({"confidential": result["confidential"]} if result.get("confidential") else {}),
                             "resolvedLook": result["resolvedLook"], "warnings": warnings + result["warnings"]}
            project = self.store.project(project["id"])
            resolved = dict(project.get("resolvedLook") or {})
            project_look = deep_merge(DEFAULT_LOOK, project.get("look"))
            for f, v in result["resolvedLook"].items():
                if project_look.get(f) == "auto" and f not in shotlib.SCENE_ONLY:
                    resolved[f] = v
            project["resolvedLook"] = resolved
            self.store.save_project(project)
            self.store.save_scene(scene)
            try:
                self._compile(scene["id"], overwrite_custom=False)
            except Conflict:
                scene = self.store.scene(sid)
                scene["plan"]["warnings"].append("Clips with hand-edited briefs were kept; compile to rebuild them.")
                self.store.save_scene(scene)
            self.notify(project["id"], sid)
            return self.scene_api(self.store.scene(sid))

    # ------------------------------------------------------------ compile

    def compile(self, sid: str, overwrite_custom: bool = False) -> dict[str, Any]:
        self._compile(sid, overwrite_custom)
        scene = self.store.scene(sid)
        self.notify(scene["project_id"], sid)
        return self.scene_api(scene)

    def _context(self, scene: dict[str, Any]) -> dict[str, Any]:
        project = self.store.project(scene["project_id"])
        subjects = described(self.store.subjects(project["id"]))
        look = shotlib.effective_look(resolve_look(project, scene), project.get("resolvedLook") or {})
        look = shotlib.effective_look(look, (scene.get("plan") or {}).get("resolvedLook") or {}, own=True)
        uploads = {}
        for s in subjects:
            for uid in list(s.get("assets") or []) + ([s["voice"]] if s.get("voice") else []):
                up = self.db.get_upload(uid)
                if up:
                    uploads[uid] = up
        return {"project": project, "subjects": subjects, "look": look, "audio": resolve_audio(project),
                "uploads": uploads}

    def _compile(self, sid: str, overwrite_custom: bool) -> None:
        scene = self.store.scene(sid)
        if not scene.get("shots"):
            raise StudioError("Plan shots first (or add shots by hand).")
        ctx = self._context(scene)
        project = ctx["project"]
        existing = self.store.clips(sid)
        scene_clips = sorted((c for c in existing if c.get("kind", "scene") == "scene"), key=lambda c: c["idx"])
        extensions = [c for c in existing if c.get("kind") in ("sequel", "prequel")]
        custom = [c["id"] for c in scene_clips if c.get("briefCustom")]
        if custom and not overwrite_custom:
            raise Conflict("Some clips have hand-edited briefs; recompiling replaces them.", custom)

        cfg = resolve_config(project, scene)
        continuous = is_continuous(cfg)
        if continuous:
            # beats are not cuts, so a clip may end anywhere; every later clip carries the overlap
            cfg = deep_merge(cfg, {"clip": {"seams": "allow-in-shot"}})
        duration = float(scene["durationS"])
        cuts = [float(s["startS"]) for s in scene["shots"][1:]]
        plan = cliplib.plan_clips(cuts, duration, cfg)
        overlap = int(cfg["clip"]["overlapFrames"])
        max_frames = cliplib.clip_grid(cfg)[-1]
        # clips set to join="continue" (by position) open on the previous clip's tail at a cut too
        joined = {k for k, old in enumerate(scene_clips)
                  if k > 0 and resolve_config(project, scene, old)["clip"].get("join") == "continue"}
        if any((c["startsInShot"] or (continuous and k > 0) or k in joined)
               and round((c["endS"] - c["startS"]) * FPS) + overlap > max_frames
               for k, c in enumerate(plan)):
            # leave room for the anchored overlap at in-shot seams
            tighter = deep_merge(cfg, {"clip": {"maxS": max(cfg["clip"]["minS"], cfg["clip"]["maxS"] - overlap / FPS),
                                                "targetS": min(cfg["clip"]["targetS"],
                                                               cfg["clip"]["maxS"] - overlap / FPS)}})
            plan = cliplib.plan_clips(cuts, duration, tighter)

        new_docs: list[dict[str, Any]] = []
        previous_refs: list[str] = []
        chain = 0
        for k, span in enumerate(plan):
            old = scene_clips[k] if k < len(scene_clips) else None
            clip = old or {"id": new_id("c"), "scene_id": sid, "kind": "scene", "anchor": None, "prompt": "",
                           "configOverrides": {}, "retention": {}, "selectedTake": None}
            clip.update({"idx": k, "startS": span["startS"], "endS": span["endS"],
                         "startsInShot": span["startsInShot"]})
            ccfg = resolve_config(project, scene, clip)
            warnings: list[str] = []
            lead = 0
            if continuous and k > 0:
                chain += 1
                lead = int(ccfg["clip"]["overlapFrames"])
                if chain == int(ccfg["clip"]["maxChainDepth"]) + 1:
                    warnings.append(f"This continuous take is {chain} clips deep (past clip.maxChainDepth "
                                    f"{ccfg['clip']['maxChainDepth']}); picture quality can drift along long chains.")
            elif (span["startsInShot"] or ccfg["clip"].get("join") == "continue") and k > 0:
                chain += 1
                if chain > int(ccfg["clip"]["maxChainDepth"]):
                    warnings.append(f"In-shot chain reached clip.maxChainDepth ({ccfg['clip']['maxChainDepth']}); "
                                    "this boundary re-anchors on the references instead of the previous take.")
                    chain = 0
                else:
                    lead = int(ccfg["clip"]["overlapFrames"])
            else:
                chain = 0
            local = cliplib.clip_shots(scene["shots"], span["startS"], span["endS"])
            self._fill_clip(clip, scene, ctx, ccfg, local, lead, previous_refs, warnings,
                            guide_source=new_docs[-1]["id"] if lead and new_docs else None, kind="scene")
            previous_refs = [r["upload_id"] for r in clip["refs"]]
            new_docs.append(clip)

        keep = {c["id"] for c in new_docs}
        for c in scene_clips:
            if c["id"] not in keep:
                for job in self.takes_of(c["id"]):
                    if job.status in ACTIVE:
                        asyncio.get_running_loop().create_task(self.jobs.cancel(job))
                self.store.delete_clip(c["id"])
        for c in new_docs:
            self.store.save_clip(c)
        alive = set(keep)
        for ext in sorted(extensions, key=lambda c: c.get("created_at", 0)):
            if ext.get("anchor") not in alive:
                self.store.delete_clip(ext["id"])
                continue
            alive.add(ext["id"])
            anchor = self.store.clip(ext["anchor"])
            ccfg = resolve_config(project, scene, ext)
            self._fill_clip(ext, scene, ctx, ccfg, ext["shots"], int(ext["leadFrames"]), [], [],
                            guide_source=anchor["id"], kind=ext["kind"], refs=anchor.get("refs"))
            self.store.save_clip(ext)
        scene = self.store.scene(sid)
        scene["sequence"] = self._sequence(new_docs, [self.store.clip(e) for e in alive - keep])
        scene["compiled"] = {"at": time.time(), "hash": _sig([c["renderSig"] for c in new_docs]),
                             "continuity": cfg["clip"]["continuity"]}
        scene["warnings"] = []
        self.store.save_scene(scene)

    def _sequence(self, scene_clips: list[dict[str, Any]], extensions: list[dict[str, Any]]) -> list[str]:
        seq = [c["id"] for c in scene_clips]
        pending = sorted(extensions, key=lambda c: c.get("created_at", 0))
        progress = True
        while pending and progress:
            progress = False
            for ext in list(pending):
                if ext["anchor"] in seq:
                    i = seq.index(ext["anchor"])
                    seq.insert(i + 1 if ext["kind"] == "sequel" else i, ext["id"])
                    pending.remove(ext)
                    progress = True
        return seq

    def _fill_clip(self, clip: dict[str, Any], scene: dict[str, Any], ctx: dict[str, Any], ccfg: dict[str, Any],
                   local: list[dict[str, Any]], lead: int, previous_refs: list[str], warnings: list[str], *,
                   guide_source: str | None, kind: str, refs: list[dict[str, Any]] | None = None) -> None:
        aspect, tier = ccfg["output"]["aspect"], ccfg["output"].get("tier", "native")
        width, height = cliplib.canvas(aspect, tier)
        grid = cliplib.clip_grid(ccfg) if kind == "scene" else cliplib.grid_frames(bool(ccfg["clip"]["allowOutsideTrained"]))
        if kind == "scene":
            span_frames = round((clip["endS"] - clip["startS"]) * FPS)
            render = cliplib.snap_frames((span_frames + lead) / FPS, grid)
            if span_frames + lead > render:
                warnings.append("The anchored overlap does not fit; the clip renders without it.")
                lead = 0
                render = cliplib.snap_frames(span_frames / FPS, grid)
            keep_start, keep_end = lead, lead + span_frames
        else:
            render = int(clip["renderFrames"])
            span_frames = render - lead
            keep_start, keep_end = (lead, render) if kind == "sequel" else (0, render - lead)
        motion = motion_plan(scene, ctx["subjects"], ctx["uploads"])
        if refs is None:
            refs, router_log = route(clip_shots=local, scene_shots=scene["shots"], subjects=ctx["subjects"],
                                     uploads=ctx["uploads"], previous=previous_refs,
                                     retention_overrides=clip.get("retention") or {}, make_sheet=self.make_sheet,
                                     motions=list(motion), performers=[h for m in motion.values() for h in m["performers"]])
            for r in refs:
                m = motion.get(r.get("subject") or "")
                if not m or r["kind"] != "video":
                    continue
                r["performers"], r["motionMode"] = m["performers"], m["mode"]
                r["figures"] = m["figures"]
                if m["mode"] == "swap" and tier in cliplib.TIER_PIXELS:
                    warnings.append(f"{tier.capitalize()} tier swap: the moves and outfits carry over, but faces are "
                                    f"small at {tier} size and can stay the original dancers'. Render at the native "
                                    "tier for faces that match the characters.")
                dur = float((ctx["uploads"].get(r["upload_id"]) or {}).get("duration_s") or 0)
                if kind == "scene" and dur:
                    r["trim"], note = motion_slice(dur, clip["startS"] - lead / FPS, render / FPS)
                    router_log.append(f"@{r['subject']}: this clip follows {r['trim'][0]:.2f}-{r['trim'][1]:.2f} s "
                                      "of the motion video.")
                    if note:
                        warnings.append(note)
        else:
            refs = [{k: v for k, v in r.items() if k not in ("thumb_url", "url", "label")} for r in refs]
            for r in refs:
                r["retention"] = (clip.get("retention") or {}).get(r["upload_id"], r["retention"])
            router_log = ["Same references as the clip it extends."]
        refs = [dict(r) for r in refs]
        compiled = brieflib.compile_brief(
            shots=local, render_frames=render, lead_frames=lead if kind != "prequel" else 0, width=width,
            height=height, refs=refs, subjects=ctx["subjects"], look=ctx["look"], audio=ctx["audio"],
            plan=scene.get("plan"), continuation="tail" if (lead and kind != "prequel") else ("head" if kind == "prequel" else ""),
            continuous=is_continuous(ccfg), partial=kind != "scene" or len(local) < len(scene.get("shots") or []))
        steps, turbo, quality = sampling_plan(ccfg, bool(refs), bool(lead))
        if quality == "fast" and not turbo and not ccfg["sampling"].get("steps"):
            warnings.append(f"Fast quality: {steps} steps without the turbo LoRA, which barely applies references "
                            "or anchored frames.")
        ref_video_s = sum((r["trim"][1] - r["trim"][0]) if r.get("trim") else
                          float((ctx["uploads"].get(r["upload_id"]) or {}).get("duration_s") or 0)
                          for r in refs if r["kind"] == "video")
        warnings += cliplib.validate_clip({"startS": 0, "endS": span_frames / FPS, "renderFrames": render}, ccfg,
                                          ref_video_s=ref_video_s, has_refs=bool(refs),
                                          words=cliplib.dialogue_words(local))
        warnings += compiled["warnings"]
        guides = []
        if lead and guide_source:
            guides.append({"kind": "head" if kind == "prequel" else "tail", "clip_id": guide_source,
                           "frame_idx": -lead if kind == "prequel" else 0, "frames": lead})
        brief_text = clip["brief"] if clip.get("briefCustom") else compiled["text"]
        lora = ccfg.get("lora") or {}
        loras = [{"name": lora["name"], "strength": float(lora.get("strength", 1.0))}] if lora.get("name") else []
        sig = _sig(brief_text, compiled["mode"], [r["upload_id"] + (f"@{r['trim']}" if r.get("trim") else "") for r in refs],
                   render, width, height, steps,
                   turbo, guides, *([loras] if loras else []))
        clip.update({
            "kind": kind, "shots": local, "renderFrames": render, "leadFrames": lead, "keepStart": keep_start,
            "keepEnd": keep_end, "mode": compiled["mode"], "width": width, "height": height, "steps": steps,
            "turbo": turbo, "quality": quality, "refs": refs, "routerLog": router_log, "guides": guides, "brief": brief_text,
            "loras": loras,
            "compiledBrief": compiled["text"], "briefHash": hashlib.sha256(brief_text.encode()).hexdigest()[:16],
            "briefCustom": bool(clip.get("briefCustom")), "warnings": warnings, "findings": compiled["findings"],
            "resolvedConfig": ccfg, "renderSig": sig,
            "estimateS": round(cliplib.estimate_seconds(render, width, height, steps,
                                                        cliplib.ref_tokens([{**r, "duration_s": (r["trim"][1] - r["trim"][0]) if r.get("trim") else (ctx["uploads"].get(r["upload_id"]) or {}).get("duration_s")} for r in refs], width, height),
                                                        self._cost_scale())),
        })
        clip.setdefault("pendingTakes", 0)
        clip.setdefault("waitingFor", None)
        clip.setdefault("stale", False)

    def _cost_scale(self) -> float:
        """Median actual/predicted ratio of finished studio takes, so estimates learn from this GPU."""
        ratios = []
        for j in self.jobs.jobs.values():
            x = j.extra or {}
            if j.kind == "clip" and j.status == "done" and j.started_at and j.finished_at and x.get("predictedS"):
                ratios.append((j.finished_at - j.started_at) / max(1.0, float(x["predictedS"])))
        if len(ratios) < 3:
            return 1.0
        ratios.sort()
        return max(0.2, min(5.0, ratios[len(ratios) // 2]))

    # ------------------------------------------------------------ clips

    def patch_clip(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        clip = self.store.clip(cid)
        check_version(clip, body, "clip")
        scene = self.store.scene(clip["scene_id"])
        project = self.store.project(scene["project_id"])
        recompile = False
        if body.get("configOverrides") is not None:
            clip["configOverrides"] = prune_overrides(deep_merge(clip.get("configOverrides") or {},
                                                                 body["configOverrides"]))
            try:
                resolve_config(project, scene, clip)
            except ConfigError as e:
                raise StudioError(str(e)) from e
            recompile = True
        if body.get("retention") is not None:
            allowed = {"fully_preserved", "partially_preserved", "fully_copy", "partially_copy", "reference",
                       "weak_reference"}
            for uid, marker in body["retention"].items():
                if marker not in allowed:
                    raise StudioError(f"Unknown retention marker {marker!r}.")
            clip["retention"] = {**(clip.get("retention") or {}), **body["retention"]}
            recompile = True
        if "brief" in body:
            if body["brief"] is None:
                clip["briefCustom"] = False
                clip["brief"] = clip.get("compiledBrief") or clip.get("brief")
            else:
                text = str(body["brief"]).strip()
                if not text:
                    raise StudioError("A brief cannot be empty.")
                clip["brief"] = text + "\n"
                clip["briefCustom"] = True
            clip["briefHash"] = hashlib.sha256(clip["brief"].encode()).hexdigest()[:16]
            clip["renderSig"] = _sig(clip["brief"], clip["mode"], [r["upload_id"] for r in clip["refs"]],
                                     clip["renderFrames"], clip["width"], clip["height"], clip["steps"],
                                     clip.get("turbo"), clip.get("guides"),
                                     *([clip["loras"]] if clip.get("loras") else []))
        if body.get("selectedTake") is not None:
            self._select_take(clip, body["selectedTake"])
        self.store.save_clip(clip)
        if recompile:
            self._recompile_one(clip["id"])
        self.notify(project["id"], scene["id"])
        return self.scene_api(self.store.scene(scene["id"]))

    def _recompile_one(self, cid: str) -> None:
        clip = self.store.clip(cid)
        scene = self.store.scene(clip["scene_id"])
        ctx = self._context(scene)
        ccfg = resolve_config(ctx["project"], scene, clip)
        if clip.get("kind", "scene") == "scene":
            local = cliplib.clip_shots(scene["shots"], clip["startS"], clip["endS"])
            self._fill_clip(clip, scene, ctx, ccfg, local, int(clip.get("leadFrames") or 0), [], [],
                            guide_source=(clip.get("guides") or [{}])[0].get("clip_id"), kind="scene")
        else:
            anchor = self.store.clip(clip["anchor"])
            self._fill_clip(clip, scene, ctx, ccfg, clip["shots"], int(clip["leadFrames"]), [], [],
                            guide_source=anchor["id"], kind=clip["kind"], refs=anchor.get("refs"))
        self.store.save_clip(clip)

    def _select_take(self, clip: dict[str, Any], take_id: str) -> None:
        job = self.jobs.jobs.get(take_id)
        if not job or job.kind != "clip" or job.extra.get("clip_id") != clip["id"]:
            raise StudioError("That take does not belong to this clip.")
        if job.status != "done":
            raise StudioError("Only finished takes can be selected.")
        clip["selectedTake"] = take_id
        # Clips anchored to this one now continue from a different take.
        for other in self.store.clips(clip["scene_id"]):
            if any(g.get("clip_id") == clip["id"] for g in other.get("guides") or []):
                used = {(t.extra or {}).get("guide_take") for t in self.takes_of(other["id"]) if t.status == "done"}
                if used and take_id not in used:
                    other["stale"] = True
                    self.store.save_clip(other)

    async def delete_clip(self, cid: str) -> dict[str, Any]:
        clip = self.store.clip(cid)
        if clip.get("kind", "scene") == "scene":
            raise StudioError("Scene clips come from the clip planner; change the clip size or shots instead.")
        dependents = [c for c in self.store.clips(clip["scene_id"]) if c.get("anchor") == cid]
        for d in dependents:
            await self.delete_clip(d["id"])
        for job in self.takes_of(cid):
            await self.jobs.delete(job)
        self.store.delete_clip(cid)
        scene = self.store.scene(clip["scene_id"])
        scene["sequence"] = [c for c in scene.get("sequence") or [] if c != cid]
        self.store.save_scene(scene)
        self.notify(scene["project_id"], scene["id"])
        return self.scene_api(scene)

    # ------------------------------------------------------------ render

    def _guide_source(self, clip: dict[str, Any]) -> tuple[dict[str, Any] | None, Job | None]:
        g = (clip.get("guides") or [None])[0]
        if not g:
            return None, None
        try:
            src = self.store.clip(g["clip_id"])
        except NotFound:
            return None, None
        job = self.jobs.jobs.get(src.get("selectedTake") or "")
        return src, (job if job and job.status == "done" else None)

    def _enqueue_takes(self, clip: dict[str, Any], n: int, scene: dict[str, Any],
                       seeds: list[int] | None = None) -> None:
        src_clip, src_take = self._guide_source(clip)
        if clip.get("guides") and src_take is None:
            clip["pendingTakes"] = n
            clip["waitingFor"] = src_clip["id"] if src_clip else None
            self.store.save_clip(clip)
            return
        refs = []
        for r in clip["refs"]:
            up = self.db.get_upload(r["upload_id"])
            if not up:
                raise StudioError(f"Reference {r['upload_id']} is missing; recompile the scene.")
            refs.append({"upload_id": up["id"], "ext": up["ext"], "kind": up["kind"], "name": r.get("subject") or up["id"],
                         **({"trim": r["trim"]} if r.get("trim") else {})})
        guides = []
        if src_take is not None:
            # cut from the take's own frames: it may predate the source clip's latest compile
            keep_start, keep_end, _ = self._take_keep(src_clip, src_take)
        for g in clip.get("guides") or []:
            start = (keep_end - g["frames"]) if g["kind"] == "tail" else keep_start
            guides.append({**g, "take_id": src_take.id, "src_start": max(0, int(start))})
        label = f"S{scene['idx'] + 1} clip {clip['idx'] + 1}" if clip["kind"] == "scene" else f"{clip['kind']} of {clip['anchor']}"
        # Take numbers only grow: counting the takes left after a delete would hand out a number again.
        used = [int((t.extra or {}).get("take") or 0) for t in self.takes_of(clip["id"])]
        first = max([int(clip.get("takeCounter") or 0), *used]) + 1
        clip["takeCounter"] = first + n - 1
        for i in range(n):
            seed = int(seeds[i]) if seeds and i < len(seeds) else random.randint(0, 2 ** 31 - 1)
            job = Job(
                id=new_id("j"), kind="clip", params={"scope": "studio", "clip_id": clip["id"], "prompt": label},
                brief=clip["brief"], seed=seed, width=clip["width"], height=clip["height"],
                frames=clip["renderFrames"], duration_s=round(clip["renderFrames"] / FPS, 4),
                resolution=f"{min(clip['width'], clip['height'])}p",
                extra={"scope": "studio", "priority": 1, "checkpoint": clip["mode"], "clip_id": clip["id"],
                       "scene_id": scene["id"], "project_id": scene["project_id"], "mode": clip["mode"],
                       "brief": clip["brief"], "refs": refs, "guides": guides, "steps": clip["steps"],
                       "turbo": clip.get("turbo", False), "take": first + i, "takes": n,
                       "loras": clip.get("loras") or [],
                       # what this take was rendered for; a later recompile must not change how it is cut
                       "keep_start": int(clip["keepStart"]), "keep_end": int(clip["keepEnd"]),
                       "render_sig": clip["renderSig"], "guide_take": src_take.id if src_take else None,
                       "label": label, "predictedS": clip.get("estimateS")},
            )
            self.jobs.enqueue(job)
        clip["pendingTakes"] = 0
        clip["waitingFor"] = None
        clip["stale"] = False
        self.store.save_clip(clip)

    def render(self, sid: str, clip_ids: list[str] | None = None, takes: int | None = None) -> dict[str, Any]:
        scene = self.store.scene(sid)
        if not scene.get("sequence"):
            raise StudioError("Compile the scene first.")
        project = self.store.project(scene["project_id"])
        chosen = clip_ids or scene["sequence"]
        fresh: set[str] = set()
        for cid in scene["sequence"]:
            if cid not in chosen:
                continue
            clip = self.store.clip(cid)
            if any(t.status in ACTIVE for t in self.takes_of(cid)):
                fresh.add(cid)
                continue
            n = max(1, min(8, int(takes or resolve_config(project, scene, clip)["takes"])))
            src_id = (clip.get("guides") or [{}])[0].get("clip_id")
            if src_id in fresh:
                # Continue from the take being rendered now, not an older selection of that clip.
                src = self.store.clip(src_id)
                src["adoptNext"] = True
                self.store.save_clip(src)
                clip.update({"pendingTakes": n, "waitingFor": src_id, "adoptNext": True})
                self.store.save_clip(clip)
            else:
                self._enqueue_takes(clip, n, scene)
            fresh.add(cid)
        self.notify(project["id"], sid)
        return self.scene_api(self.store.scene(sid))

    def render_clip(self, cid: str, takes: int | None = None, seeds: list[int] | None = None) -> dict[str, Any]:
        clip = self.store.clip(cid)
        if seeds:
            if clip.get("guides"):
                raise StudioError("Fixed seeds are only for clips that do not continue another clip.")
            if any(t.status in ACTIVE for t in self.takes_of(cid)):
                raise StudioError("This clip is already rendering.")
            scene = self.store.scene(clip["scene_id"])
            self._enqueue_takes(clip, len(seeds), scene, seeds=seeds)
            self.notify(scene["project_id"], scene["id"])
            return self.scene_api(self.store.scene(scene["id"]))
        return self.render(clip["scene_id"], [cid], takes)

    def on_job_finished(self, job: Job) -> None:
        x = job.extra or {}
        if x.get("scope") != "studio":
            return
        cid = x.get("clip_id")
        try:
            clip = self.store.clip(cid)
        except NotFound:
            return
        if job.kind == "clip" and job.status == "done":
            if clip.get("adoptNext"):
                clip["adoptNext"] = False
                self._select_take(clip, job.id)
                self.store.save_clip(clip)
            elif not clip.get("selectedTake") or self.jobs.jobs.get(clip["selectedTake"]) is None:
                clip["selectedTake"] = job.id
                self.store.save_clip(clip)
            self._release_dependents(clip)
        scene = self.store.scene(clip["scene_id"])
        self.notify(scene["project_id"], scene["id"])

    def _release_dependents(self, clip: dict[str, Any]) -> None:
        scene = self.store.scene(clip["scene_id"])
        for other in self.store.clips(clip["scene_id"]):
            if other.get("waitingFor") == clip["id"] and other.get("pendingTakes"):
                try:
                    self._enqueue_takes(other, int(other["pendingTakes"]), scene)
                except StudioError as e:
                    log.warning("could not release %s: %s", other["id"], e)

    def resume_waiting(self) -> None:
        for p in self.store.projects():
            for scene in self.store.scenes(p["id"]):
                for clip in self.store.clips(scene["id"]):
                    if clip.get("pendingTakes") and clip.get("waitingFor"):
                        try:
                            src = self.store.clip(clip["waitingFor"])
                        except NotFound:
                            continue
                        job = self.jobs.jobs.get(src.get("selectedTake") or "")
                        if job and job.status == "done":
                            self._release_dependents(src)

    # ------------------------------------------------------------ takes

    def _take(self, tid: str) -> tuple[Job, dict[str, Any]]:
        job = self.jobs.jobs.get(tid)
        if not job or (job.extra or {}).get("scope") != "studio":
            raise NotFound(f"Take {tid} not found")
        clip_id = job.extra.get("clip_id")
        return job, self.store.clip(clip_id)

    @staticmethod
    def _take_keep(clip: dict[str, Any], take: Job) -> tuple[int, int, bool]:
        """(keep_start, keep_end, opens on an anchored tail) for the take as it was rendered. Takes made
        before the clip was recompiled keep their own cut; older takes without a recorded cut get one
        derived from their own length and guides."""
        x = take.extra or {}
        tail = any(g.get("kind") == "tail" for g in x.get("guides") or [])
        frames = int(take.frames or clip["renderFrames"])
        if x.get("keep_end") is not None:
            s, e = int(x["keep_start"]), int(x["keep_end"])
        elif frames == int(clip["renderFrames"]):
            s, e = int(clip["keepStart"]), int(clip["keepEnd"])
        else:
            s = next((int(g["frames"]) for g in x.get("guides") or [] if g.get("kind") == "tail"), 0)
            e = s + int(clip["keepEnd"]) - int(clip["keepStart"])
        e = min(e, frames)
        s = min(s, max(0, e - 1))
        return s, e, tail

    def _chain_depth(self, clip: dict[str, Any]) -> int:
        depth, cur = 0, clip
        while cur.get("kind") in ("sequel", "prequel") or (cur.get("leadFrames") and cur.get("guides")):
            depth += 1
            nxt = cur.get("anchor") or (cur.get("guides") or [{}])[0].get("clip_id")
            if not nxt:
                break
            try:
                cur = self.store.clip(nxt)
            except NotFound:
                break
        return depth

    def extend(self, tid: str, kind: str, prompt: str = "", seconds: float = 8.0) -> dict[str, Any]:
        job, anchor = self._take(tid)
        if job.kind != "clip" or job.status != "done":
            raise StudioError("Only finished takes can be extended.")
        scene = self.store.scene(anchor["scene_id"])
        project = self.store.project(scene["project_id"])
        cfg = resolve_config(project, scene, anchor)
        clips = self.store.clips(scene["id"])
        if anchor.get("kind") == "prequel" and kind == "sequel":
            raise StudioError("A prequel already leads into its clip; add the sequel to a later clip instead.")
        if anchor.get("kind") == "sequel" and kind == "prequel":
            raise StudioError("A sequel continues from its clip; add the prequel to an earlier clip instead.")
        if any(c.get("anchor") == anchor["id"] and c.get("kind") == kind for c in clips):
            raise StudioError(f"This clip already has a {kind}; extend that {kind} instead.")
        if kind == "sequel" and any((c.get("guides") or [{}])[0].get("clip_id") == anchor["id"]
                                    and c.get("kind", "scene") == "scene" for c in clips):
            raise StudioError("The next clip continues this shot in-shot; a sequel here would break that seam.")
        depth = self._chain_depth(anchor) + 1
        if depth > int(cfg["clip"]["maxChainDepth"]):
            raise StudioError(f"This chain is already {depth - 1} link(s) deep (clip.maxChainDepth is "
                              f"{cfg['clip']['maxChainDepth']}); quality drifts along chains, so cut to a new shot "
                              "or raise the limit.")
        seconds = max(2.0, min(15.0, float(seconds or 8.0)))
        lead = int(cfg["clip"]["overlapFrames"])
        grid = cliplib.grid_frames(bool(cfg["clip"]["allowOutsideTrained"]))
        render = cliplib.snap_frames(seconds + lead / FPS, grid)
        if render - lead < FPS:
            raise StudioError("The extension is too short once the anchored overlap is included.")
        self._select_take(anchor, tid)
        self.store.save_clip(anchor)
        base = (anchor.get("shots") or [{}])[-1 if kind == "sequel" else 0]
        text = (prompt or "").strip() or ("The action continues naturally from this moment."
                                          if kind == "sequel" else "The moments leading up to this one unfold.")
        if kind == "prequel":
            # H3 honours the anchored head but cuts to it unless the shot is written to arrive there.
            framing = looklib.framing_phrase(base.get("framing")) or "the same framing"
            arrival = (base.get("action") or "").strip().rstrip(".")
            text = (f"{text.rstrip('.')}. In one continuous take the camera settles into {framing}, ending exactly "
                    f"where the next shot opens" + (f": {arrival[0].lower() + arrival[1:]}." if arrival else "."))
        shot = {"idx": 0, "startS": 0.0, "framing": base.get("framing", "medium"),
                "movement": base.get("movement", "static"), "camera": base.get("camera"),
                "subjects": list(base.get("subjects") or []), "action": text, "performance": [], "dialogue": [],
                "sound": "", "continues": kind == "sequel"}
        span_s = (render - lead) / FPS
        start = anchor["endS"] if kind == "sequel" else anchor["startS"] - span_s
        clip = {"id": new_id("c"), "scene_id": scene["id"], "idx": anchor["idx"], "kind": kind,
                "anchor": anchor["id"], "prompt": prompt, "startS": round(start, 4), "endS": round(start + span_s, 4),
                "startsInShot": True, "renderFrames": render, "leadFrames": lead, "shots": [shot],
                "configOverrides": {}, "retention": dict(anchor.get("retention") or {}), "selectedTake": None}
        ctx = self._context(scene)
        self._fill_clip(clip, scene, ctx, cfg, [shot], lead, [], [], guide_source=anchor["id"], kind=kind,
                        refs=anchor.get("refs"))
        self.store.save_clip(clip)
        scene["sequence"] = list(scene.get("sequence") or [])
        i = scene["sequence"].index(anchor["id"]) if anchor["id"] in scene["sequence"] else len(scene["sequence"])
        scene["sequence"].insert(i + 1 if kind == "sequel" else i, clip["id"])
        self.store.save_scene(scene)
        self._enqueue_takes(clip, int(cfg["takes"]), scene)
        self.notify(project["id"], scene["id"])
        return self.scene_api(self.store.scene(scene["id"]))

    def master(self, tid: str, resolution: str) -> dict[str, Any]:
        job, clip = self._take(tid)
        if job.kind != "clip":
            raise StudioError("Master a take, not an upscale.")
        try:
            self.jobs.create_upscale(job, resolution)
        except ValidationError as e:
            raise StudioError(str(e)) from e
        scene = self.store.scene(clip["scene_id"])
        self.notify(scene["project_id"], scene["id"])
        return self.scene_api(scene)

    async def cancel_take(self, tid: str) -> dict[str, Any]:
        job, clip = self._take(tid)
        if job.status not in ACTIVE:
            raise Finished(f"This take already finished ({job.status}); there is nothing to cancel.")
        await self.jobs.cancel(job)
        self._release_cancelled(clip["id"])
        scene = self.store.scene(clip["scene_id"])
        self.notify(scene["project_id"], scene["id"])
        return self.scene_api(scene)

    def _release_cancelled(self, clip_id: str) -> None:
        """Clips waiting to continue a clip whose takes were all cancelled stop waiting (they would
        otherwise stay 'waiting' forever, since dependents are released only by a finished take)."""
        clip = self.store.clip(clip_id)
        if any(t.status in ACTIVE for t in self.takes_of(clip_id)):
            return
        if clip.get("adoptNext"):
            clip["adoptNext"] = False
            self.store.save_clip(clip)
        for other in self.store.clips(clip["scene_id"]):
            if other.get("waitingFor") == clip_id and other.get("pendingTakes"):
                other.update({"pendingTakes": 0, "waitingFor": None, "adoptNext": False})
                self.store.save_clip(other)
                self._release_cancelled(other["id"])

    async def delete_take(self, tid: str) -> dict[str, Any]:
        job, clip = self._take(tid)
        await self.jobs.delete(job)
        if clip.get("selectedTake") == tid:
            done = [t for t in self.takes_of(clip["id"]) if t.status == "done"]
            clip["selectedTake"] = done[-1].id if done else None
            self.store.save_clip(clip)
        scene = self.store.scene(clip["scene_id"])
        self.notify(scene["project_id"], scene["id"])
        return self.scene_api(scene)

    # ------------------------------------------------------------ estimate

    def estimate(self, sid: str) -> dict[str, Any]:
        scene = self.scene_api(self.store.scene(sid))
        takes = int(scene["effective"]["config"]["takes"])
        rows = []
        for c in scene["clips"]:
            if c["status"] in ("done", "rendering", "queued"):
                continue
            rows.append({"id": c["id"], "seconds": round(c.get("estimateS", 0) * takes)})
        ahead = sum(1 for j in self.jobs.jobs.values() if j.status in ACTIVE)
        return {"totalS": sum(r["seconds"] for r in rows), "clips": rows, "queueAhead": ahead}

    # ------------------------------------------------------------ stitch

    def stitch(self, sid: str, resolution: str = "draft") -> dict[str, Any]:
        from . import stitch_media

        if resolution not in CUT_RESOLUTIONS:
            raise StudioError(f"resolution must be one of {CUT_RESOLUTIONS}")
        scene = self.store.scene(sid)
        clips = [self.store.clip(c) for c in scene.get("sequence") or []]
        if not clips:
            raise StudioError("Compile and render the scene first.")
        segments = []
        prev_kind = None
        for clip in clips:
            take = self.jobs.jobs.get(clip.get("selectedTake") or "")
            if not take or take.status != "done":
                raise StudioError(f"Clip {clip['idx'] + 1} ({clip['kind']}) has no finished selected take yet.")
            path = config.OUTPUTS_DIR / f"{take.id}.mp4"
            if resolution != "draft":
                up = next((c for c in self.jobs.children(take) if c.resolution == resolution and c.status == "done"), None)
                if not up:
                    raise StudioError(f"Master the selected take of clip {clip['idx'] + 1} to {resolution} first.")
                path = config.OUTPUTS_DIR / f"{up.id}.mp4"
            if not path.exists():
                raise StudioError(f"The video for clip {clip['idx'] + 1} is missing on disk.")
            keep_start, keep_end, tail = self._take_keep(clip, take)
            if not segments:
                join = "start"
            elif prev_kind == "prequel":
                join = "prequel"
            elif tail:
                join = "crossfade"
            else:
                join = "cut"
            segments.append({"path": path, "keep_start": keep_start, "keep_end": keep_end, "join": join})
            prev_kind = clip.get("kind")
        taken = [int(m.group(1)) for f in config.OUTPUTS_DIR.glob(f"cine_{sid}_{resolution}_*.mp4")
                 if (m := re.search(r"_(\d+)\.mp4$", f.name))]
        dst = config.OUTPUTS_DIR / f"cine_{sid}_{resolution}_{max(taken, default=0) + 1}.mp4"
        cuts = dict(scene.get("cuts") or {})
        cuts[resolution] = {"status": "running", "resolution": resolution, "url": None, "thumb_url": None,
                            "duration_s": None, "error": None, "made_at": time.time(), "seams": []}
        scene["cuts"] = cuts
        self.store.save_scene(scene)

        async def run() -> None:
            from .. import media

            try:
                result = await stitch_media.stitch(segments, dst)
                thumb = dst.with_suffix(".jpg")
                await media.video_thumb(dst, thumb, at=min(1.0, (result.get("duration_s") or 2) / 2))
                entry = {"status": "done", "url": f"/media/outputs/{dst.name}", "thumb_url": f"/media/outputs/{thumb.name}",
                         "duration_s": result.get("duration_s"), "seams": result.get("seams") or [], "error": None}
            except Exception as e:
                log.exception("stitch of %s failed", sid)
                entry = {"status": "error", "error": str(e)[:500]}
            s = self.store.scene(sid)
            s.setdefault("cuts", {}).setdefault(resolution, {}).update(entry)
            self.store.save_scene(s)
            self.notify(s["project_id"], sid)

        self._stitches[f"{sid}:{resolution}"] = asyncio.get_running_loop().create_task(run())
        self.notify(scene["project_id"], sid)
        return self.scene_api(scene)
