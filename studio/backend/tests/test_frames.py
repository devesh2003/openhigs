"""Frame tools: exact frames from a take's kept window, contact sheets, cut boundaries, references vs
render, zoom. The test video encodes its frame number in the red channel (red = 10 x frame)."""
import asyncio
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageStat  # noqa: E402

from app import config  # noqa: E402
from app.cine.frames import FrameError, Frames  # noqa: E402
from app.cine.service import CineService  # noqa: E402
from app.db import Database  # noqa: E402
from app.jobs import Job  # noqa: E402


def red(path: Path) -> float:
    with Image.open(path) as im:
        return ImageStat.Stat(im.convert("RGB")).mean[0]


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.outputs = root / "outputs"
        cls.uploads = root / "uploads"
        cls.outputs.mkdir()
        cls.uploads.mkdir()
        for tid in ("j_a", "j_b"):
            subprocess.run([config.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            "color=c=black:s=320x192:r=24:d=1", "-vf", "geq=r='10*N':g=0:b=0",
                            "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p", str(cls.outputs / f"{tid}.mp4")],
                           check=True)
        Image.new("RGB", (64, 64), (0, 200, 0)).save(cls.uploads / "u_ref.png")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.p = [patch.object(config, "OUTPUTS_DIR", self.outputs), patch.object(config, "UPLOADS_DIR", self.uploads)]
        for p in self.p:
            p.start()
        self.db = Database(Path(self.tmp.name) / f"{self.id()}.db")
        jobs = type("J", (), {"jobs": {}, "listeners": [], "to_api": lambda s, j: {}})()
        self.svc = CineService(self.db, jobs, type("B", (), {"publish": lambda s, m: None})(), lambda u: u)
        pid = self.svc.create_project("P")["project"]["id"]
        sc = self.svc.create_scene(pid, {"title": "S", "durationS": 6})
        self.db.save_upload({"id": "u_ref", "name": "tray", "ext": "png", "kind": "image", "width": 64,
                             "height": 64, "size": 1, "created_at": 1.0})
        self.subj = self.svc.create_subject(pid, {"handle": "tray", "kind": "prop", "assets": ["u_ref"]})
        for i, tid in enumerate(("j_a", "j_b")):
            cid = f"c_{i}"
            # clip a keeps frames 2..19 (an anchored lead at the head); clip b keeps 0..23
            self.svc.store.save_clip({"id": cid, "scene_id": sc["id"], "idx": i, "kind": "scene", "startS": i * 1.0,
                                      "renderFrames": 24, "keepStart": 2 if i == 0 else 0, "keepEnd": 20 if i == 0 else 24,
                                      "selectedTake": tid, "refs": [{"upload_id": "u_ref", "subject": "tray"}] if i else []})
            jobs.jobs[tid] = Job(id=tid, kind="clip", status="done", progress=1, stage="", params={}, brief="",
                                 seed=1, width=320, height=192, frames=24, duration_s=1.0, resolution="draft",
                                 extra={"scope": "studio", "clip_id": cid, "scene_id": sc["id"], "project_id": pid,
                                        "take": 1})
        self.f = Frames(self.svc)
        self.out = Path(self.tmp.name) / "frames" / self.id()

    def tearDown(self):
        for p in self.p:
            p.stop()


class FramesTest(Fixture):
    def test_frames_are_exact_and_inside_kept_window(self):
        r = asyncio.run(self.f.at("j_a", [0, 0.5, 99], False, self.out))
        got = [f["frame"] for f in r["frames"]]
        self.assertEqual(got, [2, 14, 19])  # t=0 is the first kept frame; 99 s clamps to the last kept
        for f in r["frames"]:
            self.assertAlmostEqual(red(f["path"]), 10 * f["frame"], delta=6)

    def test_parallel_calls_on_one_take(self):
        async def go():
            return await asyncio.gather(*[self.f.at("j_a", [0, 0.3], False, self.out) for _ in range(5)],
                                        self.f.sheet("j_a", 6, self.out), self.f.boundary("c_0", "c_1", self.out))
        self.assertEqual(len(asyncio.run(go())), 7)

    def test_contact_sheet(self):
        r = asyncio.run(self.f.sheet("j_a", 6, self.out))
        self.assertEqual([f["frame"] for f in r["frames"]], [2, 5, 9, 12, 16, 19])
        self.assertTrue(r["sheet"].exists())
        self.assertEqual(r["tier"], "rough")  # 320x192 is far below native size
        self.assertIn("scene", r["frames"][0]["label"])

    def test_boundary_pairs_last_kept_with_first_kept(self):
        r = asyncio.run(self.f.boundary("c_0", "c_1", self.out))
        self.assertEqual((r["last"]["frame"], r["first"]["frame"]), (19, 0))
        self.assertAlmostEqual(red(r["last"]["path"]), 190, delta=6)
        self.assertTrue(r["pair"].exists())

    def test_reference_vs_render_and_zoom(self):
        r = asyncio.run(self.f.reference("j_b", self.subj["id"], self.out))
        self.assertTrue(r["attachedToClip"])
        self.assertTrue(r["composite"].exists())
        z = Frames.zoom(r["composite"], [0, 0, 0.5, 0.5], self.out)
        with Image.open(z) as im:
            self.assertEqual(max(im.size), 1024)
        with self.assertRaises(FrameError):
            Frames.zoom(r["composite"], [0.5, 0, 0.2, 1], self.out)


class StillTest(Fixture):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.cine import frame_routes
        self.fr = frame_routes
        frame_routes.bind(self.svc)
        app = FastAPI()
        app.include_router(frame_routes.router)
        self.client = TestClient(app)
        self.work = patch.object(config, "WORK_DIR", Path(self.tmp.name) / "work")
        self.work.start()

    def tearDown(self):
        self.work.stop()
        super().tearDown()

    def test_still_inside_kept_window_text_free_and_attached(self):
        async def no_text(path):
            return False, ""
        with patch.object(self.fr, "text_in", no_text):
            r = self.client.post("/api/studio/takes/j_a/still", json={"at": 1.5})  # past the 0.75 s kept window
            self.assertEqual(r.status_code, 400)
            self.assertIn("outside the kept window", r.json()["detail"])
            r = self.client.post("/api/studio/takes/j_a/still", json={
                "at": 0.25, "box": [0.25, 0.25, 0.75, 0.75], "name": "tray", "subjectId": self.subj["id"]})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertEqual(out["frame"], 8)
        self.assertIn("take j_a", out["asset"]["name"])
        self.assertEqual((out["asset"]["width"], out["asset"]["height"]), (160, 96))
        self.assertTrue(any("soft" in w for w in out["warnings"]))
        self.assertIn(out["asset"]["id"], self.svc.store.subject(self.subj["id"])["assets"])
        self.assertAlmostEqual(red(self.uploads / f"{out['asset']['id']}.jpg"), 80, delta=6)

    def test_still_with_text_is_refused(self):
        async def has_text(path):
            return True, "Into the cold."
        with patch.object(self.fr, "text_in", has_text):
            r = self.client.post("/api/studio/takes/j_b/still", json={})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Into the cold.", r.json()["detail"])
        r = self.client.post("/api/studio/takes/j_b/still", json={"textCheckedByAgent": True})
        self.assertEqual(r.status_code, 200, r.text)


class ShotList(unittest.TestCase):
    """Shot lists of reference videos (shots_in_asset): cuts from ffmpeg's scene score, short flashes merged."""

    def test_spans_merge_short_shots(self):
        from app.cine.frame_routes import shot_spans
        self.assertEqual(shot_spans([1.0, 1.1, 2.5, 3.95], 4.0, 0.4), [(0.0, 1.0), (1.0, 2.5), (2.5, 4.0)])
        self.assertEqual(shot_spans([], 3.0, 0.4), [(0.0, 3.0)])

    def test_cuts_of_three_colour_shots(self):
        from app.cine.frame_routes import scene_cuts, shot_spans
        with tempfile.TemporaryDirectory() as d:
            video = Path(d) / "three.mp4"
            src = [a for c, t in (("red", 1.0), ("blue", 1.5), ("green", 1.0))
                   for a in ("-f", "lavfi", "-i", f"color=c={c}:s=160x96:r=24:d={t}")]
            subprocess.run([config.FFMPEG, "-v", "error", "-y", *src, "-filter_complex", "concat=n=3:v=1:a=0",
                            "-pix_fmt", "yuv420p", str(video)], check=True)
            cuts = asyncio.run(scene_cuts(video, 0.3))
        spans = shot_spans(cuts, 3.5, 0.4)
        self.assertEqual(len(spans), 3, cuts)
        self.assertAlmostEqual(spans[1][0], 1.0, delta=0.05)
        self.assertAlmostEqual(spans[2][0], 2.5, delta=0.05)


if __name__ == "__main__":
    unittest.main()
