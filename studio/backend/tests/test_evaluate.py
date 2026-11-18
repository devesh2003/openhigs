"""Evaluation scoring: narration coverage, take and cut scores, and stills from library videos."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config  # noqa: E402
from app.cine import evaluate  # noqa: E402


class ScoreTest(unittest.TestCase):
    def test_line_coverage_is_fuzzy_but_strict_enough(self):
        cov = evaluate.line_coverage(
            ["Every OAVA pouch begins with fruit.", "Mango. Strawberry. Carefully prepared.", "First, the fruit is frozen."],
            ["Every OAVA pouch begins with fruit, mango, strawberry, carefully prepared."])
        self.assertEqual([r["heard"] for r in cov["lines"]], [True, True, False])
        self.assertAlmostEqual(cov["coverage"], 0.667, places=3)
        self.assertIsNone(evaluate.line_coverage([], ["anything"])["coverage"])

    def test_take_score_uses_only_metrics_that_apply(self):
        r = {"rubric": {"adherence": 10, "consistency": 10, "artifacts": 10, "aesthetic": 10, "text_correct": "none_expected"},
             "technical": {"frozen": 0.0, "black": 0.0}, "expectedText": [], "expectedLines": [], "narration": None,
             "audio": {"silent": False}}
        self.assertEqual(evaluate.score_take(r)["overall"], 100.0)
        r["rubric"].update(text_correct="yes", text_seen="none")
        self.assertIsNone(evaluate.score_take(r)["text"])  # nothing expected, nothing seen
        r["rubric"]["text_seen"] = "SALE 50%"
        self.assertEqual(evaluate.score_take(r)["text"], 0.0)  # unexpected lettering
        r["rubric"]["text_correct"] = "no"
        r["expectedText"] = ["Into the cold."]
        s = evaluate.score_take(r)
        self.assertEqual(s["text"], 0.0)
        self.assertLess(s["overall"], 100)
        r.update(expectedLines=[{"line": "x"}], audio={"silent": True}, narration={"coverage": 1.0})
        self.assertLess(evaluate.score_take(r)["overall"], s["overall"])  # a silent clip that should speak

    def test_rubric_missing_text_is_not_a_failure(self):
        r = {"rubric": {}, "technical": {}, "expectedText": ["Hi"], "expectedLines": [], "narration": {"coverage": 0.5},
             "audio": {}}
        s = evaluate.score_take(r)
        self.assertIsNone(s["text"])
        self.assertEqual(s["overall"], 50.0)

    def test_cut_score(self):
        same = {"join": "continues", "pixels": {"histCorr": 0.95, "structure": 0.9, "colorDelta": 2}, "rating": {"continuity": 10}}
        jump = {"join": "cut", "pixels": {"histCorr": -0.1, "structure": 0.0, "colorDelta": 38}, "rating": {"continuity": 2}}
        self.assertGreater(evaluate.score_cut(same), 90)
        self.assertLess(evaluate.score_cut(jump), 25)
        self.assertIsNone(evaluate.score_cut({"join": "cut", "pixels": {}, "rating": {}}))


class AssetStillTest(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.cine import frame_routes
        from app.cine.service import CineService
        from app.db import Database

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.uploads = root / "uploads"
        self.uploads.mkdir()
        subprocess.run([config.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x3060c0:s=320x192:r=24:d=2",
                        "-pix_fmt", "yuv420p", str(self.uploads / "u_vid.mp4")], check=True)
        self.p = [patch.object(config, "UPLOADS_DIR", self.uploads), patch.object(config, "WORK_DIR", root / "work"),
                  patch.object(config, "OUTPUTS_DIR", root / "outputs")]
        for p in self.p:
            p.start()
        db = Database(root / "t.db")
        db.save_upload({"id": "u_vid", "name": "kitchen dance", "ext": "mp4", "kind": "video", "width": 320,
                        "height": 192, "duration_s": 2.0, "size": 1, "created_at": 1.0, "is_asset": 1})
        jobs = type("J", (), {"jobs": {}, "listeners": [], "to_api": lambda s, j: {}})()
        self.svc = CineService(db, jobs, type("B", (), {"publish": lambda s, m: None})(), lambda u: u)
        frame_routes.bind(self.svc)
        self.fr = frame_routes
        app = FastAPI()
        app.include_router(frame_routes.router)
        self.client = TestClient(app)

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()

    def test_still_and_sheet_from_library_video(self):
        async def no_text(path):
            return False, ""
        with patch.object(self.fr, "text_in", no_text):
            r = self.client.post("/api/studio/assets/u_vid/still", json={"position": "last", "name": "kitchen"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIn("kitchen dance", r.json()["asset"]["name"])
            self.assertEqual(self.client.post("/api/studio/assets/u_vid/still", json={"at": 9}).status_code, 400)
        r = self.client.get("/api/studio/frames/assets/u_vid/sheet", params={"n": 4})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["frames"]), 4)


if __name__ == "__main__":
    unittest.main()
