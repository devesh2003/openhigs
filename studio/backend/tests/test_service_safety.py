"""Shared-writer safety in CineService: versioned PATCHes, handle renames carried into scenes,
cancelled sources releasing waiting clips, and describe_subject keeping concurrent edits."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cine.service import CineService, Finished, Stale, StudioError  # noqa: E402
from app.db import Database  # noqa: E402
from app.jobs import Job  # noqa: E402


class DummyJobs:
    def __init__(self):
        self.jobs = {}
        self.listeners = []

    def to_api(self, job):
        return {"id": job.id, "status": job.status}

    async def cancel(self, job):
        job.status = "cancelled"
        return job


class DummyBus:
    def __init__(self):
        self.sent = []

    def publish(self, msg):
        self.sent.append(msg)


SHOT = {"idx": 0, "startS": 0.0, "framing": "medium", "movement": "static", "subjects": ["maya"],
        "action": "@maya opens the freezer.", "performance": [{"subject": "maya", "emotion": "calm", "intensity": 1}],
        "dialogue": [{"speaker": "maya", "line": "Cold.", "delivery": "", "voiceover": False}], "sound": ""}


class SafetyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.svc = CineService(self.db, DummyJobs(), DummyBus(), lambda u: u)
        self.pid = self.svc.create_project("P")["project"]["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_versioned_patch_rejects_stale_writes(self):
        sc = self.svc.create_scene(self.pid, {"title": "S", "prompt": "a", "durationS": 6})
        v = sc["version"]
        sc = self.svc.patch_scene(sc["id"], {"prompt": "b", "ifVersion": v})
        self.assertEqual(sc["version"], v + 1)
        with self.assertRaises(Stale) as cm:
            self.svc.patch_scene(sc["id"], {"prompt": "c", "ifVersion": v})
        self.assertEqual(cm.exception.version, v + 1)
        self.assertEqual(self.svc.store.scene(sc["id"])["prompt"], "b")
        self.svc.patch_scene(sc["id"], {"prompt": "d"})  # unpinned writes still work
        p = self.svc.store.project(self.pid)
        with self.assertRaises(Stale):
            self.svc.patch_project(self.pid, {"name": "Q", "ifVersion": p["version"] - 1})

    def test_handle_rename_rewrites_prompts_and_shots(self):
        s = self.svc.create_subject(self.pid, {"handle": "maya", "kind": "character"})
        self.svc.create_subject(self.pid, {"handle": "maya-2", "kind": "character"})
        sc = self.svc.create_scene(self.pid, {"title": "S", "durationS": 6, "shots": [SHOT],
                                              "prompt": "@maya meets @maya-2. @Maya smiles; email@maya stays."})
        self.svc.patch_subject(s["id"], {"handle": "lena"})
        scene = self.svc.store.scene(sc["id"])
        self.assertEqual(scene["prompt"], "@lena meets @maya-2. @lena smiles; email@maya stays.")
        shot = scene["shots"][0]
        self.assertEqual(shot["action"], "@lena opens the freezer.")
        self.assertEqual(shot["subjects"], ["lena"])
        self.assertEqual(shot["performance"][0]["subject"], "lena")
        self.assertEqual(shot["dialogue"][0]["speaker"], "lena")

    def test_cancelled_source_releases_waiting_clip(self):
        sc = self.svc.create_scene(self.pid, {"title": "S", "durationS": 6})
        a = {"id": "c_a", "scene_id": sc["id"], "idx": 0, "adoptNext": True}
        b = {"id": "c_b", "scene_id": sc["id"], "idx": 1, "pendingTakes": 2, "waitingFor": "c_a", "adoptNext": True}
        self.svc.store.save_clip(a)
        self.svc.store.save_clip(b)
        job = Job(id="j_1", kind="clip", status="running", progress=0.1, stage="", params={}, brief="", seed=1,
                  width=8, height=8, frames=124, duration_s=5.1, resolution="draft",
                  extra={"scope": "studio", "clip_id": "c_a", "scene_id": sc["id"], "project_id": self.pid})
        self.svc.jobs.jobs["j_1"] = job
        with patch.object(CineService, "scene_api", lambda self, s, p=None: s):
            asyncio.run(self.svc.cancel_take("j_1"))
        b = self.svc.store.clip("c_b")
        self.assertEqual((b["pendingTakes"], b["waitingFor"], b["adoptNext"]), (0, None, False))
        self.assertFalse(self.svc.store.clip("c_a")["adoptNext"])

    def test_malformed_shots_are_400s(self):
        sc = self.svc.create_scene(self.pid, {"title": "S", "durationS": 6})
        for bad in ({"camera": "50mm handheld"}, {"startS": "abc"}, {"dialogue": "hi"},
                    {"performance": "calm"}, {"action": 3}, "a shot"):
            shot = {**SHOT, **bad} if isinstance(bad, dict) else bad
            with self.subTest(bad=bad), self.assertRaises(StudioError):
                self.svc.patch_scene(sc["id"], {"shots": [shot]})
        self.svc.patch_scene(sc["id"], {"shots": [{**SHOT, "subjects": "@Maya"}]})
        self.assertEqual(self.svc.store.scene(sc["id"])["shots"][0]["subjects"], ["maya"])

    def test_cancel_of_finished_take_is_refused(self):
        sc = self.svc.create_scene(self.pid, {"title": "S", "durationS": 6})
        self.svc.store.save_clip({"id": "c_a", "scene_id": sc["id"], "idx": 0})
        self.svc.jobs.jobs["j_2"] = Job(
            id="j_2", kind="clip", status="done", progress=1, stage="", params={}, brief="", seed=1, width=8,
            height=8, frames=124, duration_s=5.1, resolution="draft",
            extra={"scope": "studio", "clip_id": "c_a", "scene_id": sc["id"], "project_id": self.pid})
        with self.assertRaises(Finished):
            asyncio.run(self.svc.cancel_take("j_2"))

    def test_describe_subject_keeps_edits_made_while_it_ran(self):
        from app import analysis, config

        uploads = Path(self.tmp.name) / "uploads"
        uploads.mkdir()
        from PIL import Image
        Image.new("RGB", (64, 64)).save(uploads / "u_1.png")
        self.db.save_upload({"id": "u_1", "name": "r", "ext": "png", "kind": "image", "width": 64, "height": 64,
                             "size": 1, "created_at": 1.0})
        s = self.svc.create_subject(self.pid, {"handle": "tray", "kind": "prop", "assets": ["u_1"]})

        async def slow_describe(*a, **k):
            self.svc.patch_subject(s["id"], {"pinned": True, "motionWho": "edited meanwhile"})
            return {"descriptor": "a black tray", "details": "matte"}

        with patch.object(config, "UPLOADS_DIR", uploads), patch.object(analysis, "describe_subject", slow_describe):
            out = asyncio.run(self.svc.describe_subject(s["id"]))
        self.assertEqual(out["descriptor"], "a black tray")
        self.assertTrue(out["pinned"])
        self.assertEqual(out["motionWho"], "edited meanwhile")


if __name__ == "__main__":
    unittest.main()
