"""Typed access to the cinematic studio documents in SQLite."""
from __future__ import annotations

import time
from typing import Any

from ..db import Database


class NotFound(KeyError):
    pass


class CineStore:
    def __init__(self, db: Database):
        self.db = db

    # generic
    def _get(self, table: str, doc_id: str, what: str) -> dict[str, Any]:
        doc = self.db.doc_get(table, doc_id)
        if doc is None:
            raise NotFound(f"{what} {doc_id} not found")
        return doc

    def _put(self, table: str, doc: dict[str, Any], parent_key: str | None) -> dict[str, Any]:
        """Saves bump `version`, which PATCHes can pin with `ifVersion` (CineService.check_version)."""
        now = time.time()
        doc.setdefault("created_at", now)
        doc["updated_at"] = now
        doc["version"] = int(doc.get("version") or 0) + 1
        self.db.doc_put(table, doc["id"], doc.get(parent_key) if parent_key else None, doc, now)
        return doc

    # projects
    def project(self, pid: str) -> dict[str, Any]:
        return self._get("cine_projects", pid, "Project")

    def projects(self) -> list[dict[str, Any]]:
        return sorted(self.db.doc_list("cine_projects"), key=lambda p: p.get("updated_at", 0), reverse=True)

    def save_project(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._put("cine_projects", doc, None)

    def delete_project(self, pid: str) -> None:
        for scene in self.scenes(pid):
            self.delete_scene(scene["id"])
        for subj in self.subjects(pid):
            self.db.doc_delete("cine_subjects", subj["id"])
        self.db.doc_delete("cine_projects", pid)

    # subjects
    def subject(self, sid: str) -> dict[str, Any]:
        return self._get("cine_subjects", sid, "Subject")

    def subjects(self, pid: str) -> list[dict[str, Any]]:
        return self.db.doc_list("cine_subjects", pid)

    def save_subject(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._put("cine_subjects", doc, "project_id")

    def delete_subject(self, sid: str) -> None:
        self.db.doc_delete("cine_subjects", sid)

    # scenes
    def scene(self, sid: str) -> dict[str, Any]:
        return self._get("cine_scenes", sid, "Scene")

    def scenes(self, pid: str) -> list[dict[str, Any]]:
        return sorted(self.db.doc_list("cine_scenes", pid), key=lambda s: (s.get("idx", 0), s.get("created_at", 0)))

    def save_scene(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._put("cine_scenes", doc, "project_id")

    def delete_scene(self, sid: str) -> None:
        for clip in self.clips(sid):
            self.db.doc_delete("cine_clips", clip["id"])
        self.db.doc_delete("cine_scenes", sid)

    # clips
    def clip(self, cid: str) -> dict[str, Any]:
        return self._get("cine_clips", cid, "Clip")

    def clips(self, scene_id: str) -> list[dict[str, Any]]:
        return self.db.doc_list("cine_clips", scene_id)

    def save_clip(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._put("cine_clips", doc, "scene_id")

    def delete_clip(self, cid: str) -> None:
        self.db.doc_delete("cine_clips", cid)
