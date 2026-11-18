"""clip.join = "continue": a clip opens on the previous clip's last frames even at a camera cut."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cine import models  # noqa: E402
from app.cine.service import CineService, StudioError  # noqa: E402
from app.db import Database  # noqa: E402


def shot(start, action):
    return {"startS": start, "framing": "medium", "movement": "static", "subjects": [], "action": action,
            "performance": [], "dialogue": [], "sound": ""}


class JoinTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        jobs = type("J", (), {"jobs": {}, "listeners": [], "to_api": lambda s, j: {}})()
        self.svc = CineService(Database(Path(self.tmp.name) / "t.db"), jobs,
                               type("B", (), {"publish": lambda s, m: None})(), lambda u: u)
        pid = self.svc.create_project("P")["project"]["id"]
        sc = self.svc.create_scene(pid, {"title": "S", "durationS": 16,
                                         "shots": [shot(0, "A tray slides in."), shot(8, "The tray rests.")]})
        self.sid = sc["id"]
        self.svc.compile(self.sid)

    def tearDown(self):
        self.tmp.cleanup()

    def clips(self):
        return sorted(self.svc.store.clips(self.sid), key=lambda c: c["idx"])

    def test_cut_clips_are_independent_until_joined(self):
        a, b = self.clips()
        self.assertFalse(b.get("guides"))
        self.assertEqual(int(b.get("leadFrames") or 0), 0)
        self.svc.patch_clip(b["id"], {"configOverrides": {"clip": {"join": "continue"}}})
        self.svc.compile(self.sid)
        a, b = self.clips()
        self.assertEqual(b["leadFrames"], 22)
        self.assertEqual(b["guides"][0]["clip_id"], a["id"])
        self.assertEqual(b["keepStart"], 22)  # the anchored overlap is dropped at stitch

    def test_join_validated(self):
        with self.assertRaises(models.ConfigError):
            models.resolve_config({"config": {"clip": {"join": "always"}}})
        b = self.clips()[1]
        with self.assertRaises(StudioError):
            self.svc.patch_clip(b["id"], {"configOverrides": {"clip": {"join": "glue"}}})


if __name__ == "__main__":
    unittest.main()
