"""Each clip renders alone: only the subjects its shots show ride along, the scene's one on-screen text
look is restated wherever text appears, and an action's own leading phrase is not glued to the framing."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cine import brief, models, router, shots  # noqa: E402

SUBJECTS = [
    {"handle": "pouch", "kind": "product", "descriptor": "a cream pouch", "details": "", "assets": ["i1", "i2"],
     "voice": None, "pinned": False},
    {"handle": "tray", "kind": "prop", "descriptor": "an octagonal steel tray", "details": "oval handle",
     "assets": ["i3"], "voice": None, "pinned": False},
    {"handle": "lab", "kind": "location", "descriptor": "a steel prep room", "details": "", "assets": ["i4"],
     "voice": None, "pinned": True},
]
UPLOADS = {f"i{k}": {"id": f"i{k}", "kind": "image", "name": f"img{k}"} for k in range(1, 5)}


def shot(idx, start, subjects, action, framing="close"):
    return {"idx": idx, "startS": start, "framing": framing, "movement": "static", "subjects": subjects,
            "action": action, "performance": [], "dialogue": [], "sound": ""}


CLIP = [shot(0, 0.0, ["tray"], "At a low angle, @tray slides onto a shelf."),
        shot(1, 3.0, ["tray"], 'Frost forms on @tray. "Frozen." fades in.')]
SCENE = CLIP + [shot(2, 8.0, ["pouch"], "@pouch stands on a plinth.")]


class ClipIsolationTest(unittest.TestCase):
    def test_absent_subjects_stay_out_and_pinned_ones_stay_in(self):
        refs, log = router.route(clip_shots=CLIP, scene_shots=SCENE, subjects=SUBJECTS, uploads=UPLOADS)
        self.assertEqual(sorted({r["subject"] for r in refs}), ["lab", "tray"])
        self.assertFalse(any("ride along" in line for line in log))

    def compile(self, plan):
        refs, _ = router.route(clip_shots=CLIP, scene_shots=SCENE, subjects=SUBJECTS, uploads=UPLOADS)
        return brief.compile_brief(shots=CLIP, render_frames=158, lead_frames=0, width=480, height=832, refs=refs,
                                   subjects=SUBJECTS, look=models.DEFAULT_LOOK, audio=models.DEFAULT_AUDIO, plan=plan)

    def test_typography_restated_only_where_text_appears(self):
        text = self.compile({"summary": "@tray freezes.", "soundscape": "", "music": "",
                             "typography": "Oxblood geometric sans-serif, centred in the upper third."})["text"]
        line = "All on-screen text is set in oxblood geometric sans-serif, centred in the upper third."
        self.assertEqual(text.count(line), 1)
        self.assertLess(text.index('"Frozen."'), text.index(line))
        self.assertNotIn("<Subject 3>", text)  # the pouch never enters this clip's brief

    def test_partial_clip_describes_only_its_own_shots(self):
        plan = {"summary": "@tray freezes, then @pouch is revealed on a plinth.",
                "soundscape": "Freezer hum and matte pouch rustles.", "music": ""}
        refs, _ = router.route(clip_shots=CLIP, scene_shots=SCENE, subjects=SUBJECTS, uploads=UPLOADS)
        clip = [dict(CLIP[0], sound="A shelf slide."), CLIP[1]]
        args = dict(shots=clip, render_frames=158, lead_frames=0, width=480, height=832, refs=refs,
                    subjects=SUBJECTS, look=models.DEFAULT_LOOK, audio=models.DEFAULT_AUDIO, plan=plan)
        text = brief.compile_brief(**args, partial=True)["text"]
        self.assertNotIn("pouch", text.lower())
        self.assertIn("summary:\n[reference generation] At a low angle, <Subject", text)
        self.assertIn("overall_soundscape:\nA shelf slide.", text)
        whole = brief.compile_brief(**args)["text"]
        self.assertIn("pouch rustles", whole)  # a clip spanning the scene keeps the scene's own lines

    def test_leading_phrase_is_not_glued_to_the_framing(self):
        text = self.compile({"summary": "s", "soundscape": "", "music": ""})["text"]
        self.assertIn("The shot opens in a close-up. At a low angle,", text)
        self.assertNotIn(", At a low angle", text)

    def test_planner_asks_for_self_contained_shots_and_one_text_look(self):
        self.assertIn('never "the same tray"', shots.SYSTEM)
        self.assertIn("typography", shots._schema(["tray"], [])["required"])
        raw = {"summary": "s", "soundscape": "", "music": "", "typography": " Cream serif. ", "look": {},
               "shots": [shot(0, 0, ["tray"], "@tray rests.")]}
        out = shots.normalize(raw, {"durationS": 5.0, "prompt": "x"}, models.DEFAULT_LOOK, SUBJECTS, [])
        self.assertEqual(out["typography"], "Cream serif.")


if __name__ == "__main__":
    unittest.main()
