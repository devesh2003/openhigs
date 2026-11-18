"""Narration: @narrates("...") locked voice-over lines, and voice-over the planner lifts verbatim from
the scene description's own quotes (the commercial scene wrote its script under "Narrator:")."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cine import brief, models, router, shots  # noqa: E402

SUBJECTS = [
    {"handle": "maya", "kind": "character", "descriptor": "a young woman", "details": "a red coat",
     "assets": ["i1"], "voice": None, "pinned": False},
    {"handle": "pouch", "kind": "product", "descriptor": "a cream pouch", "details": "matte",
     "assets": ["i2"], "voice": None, "pinned": False},
]
UPLOADS = {"i1": {"id": "i1", "kind": "image", "name": "maya"}, "i2": {"id": "i2", "kind": "image", "name": "pouch"}}
SCRIPT = ('SHOT 1 | 0-5 SECONDS\nA mango in macro.\nNarrator:\n\u201cIt begins with fruit.\u201d\nPause.\n'
          '\u201cBright,   fragrant, full of character.\u201d\n\n'
          'SHOT 2 | 5-10 SECONDS\n@maya slices it. @maya @speaks("Ready.")\n@narrates("Carefully prepared.")')


def shot(start, dialogue, subjects=("pouch",)):
    return {"startS": start, "framing": "macro", "movement": "static", "subjects": list(subjects),
            "action": "@pouch rests.", "performance": [], "dialogue": dialogue, "sound": ""}


def line(text, voiceover=True, speaker="", delivery=""):
    return {"speaker": speaker, "line": text, "delivery": delivery, "voiceover": voiceover}


class NarrationTest(unittest.TestCase):
    scene = {"title": "Ad", "durationS": 10.0, "prompt": SCRIPT}

    def test_locked_lines(self):
        self.assertEqual(models.locked_lines(SCRIPT), [
            {"line": "Ready.", "speaker": "maya"},
            {"line": "Carefully prepared.", "speaker": None, "voiceover": True}])
        self.assertEqual(models.mentions('@maya @narrates("x") @speaks("y")'), ["maya"])

    def test_planner_is_told_about_narration(self):
        user = shots._user_prompt(self.scene, models.DEFAULT_LOOK, SUBJECTS, models.DEFAULT_AUDIO, [], "")
        self.assertIn('- narrator (voice-over): "Carefully prepared."', user)
        self.assertIn("Narrator:\n\u201cIt begins with fruit.\u201d", user)  # quoted narration stays visible
        self.assertNotIn("@narrates", user)
        self.assertIn('Narrator:" heading', shots.SYSTEM)
        item = shots._schema(["maya", "pouch"], [])["properties"]["shots"]["items"]["properties"]["dialogue"]["items"]
        self.assertIn("", item["properties"]["speaker"]["enum"])
        self.assertIn("voiceover", item["required"])

    def test_lifted_narration_kept_verbatim_only(self):
        raw = {"summary": "s", "soundscape": "", "music": "", "look": {}, "shots": [
            shot(0, [line("It begins with fruit."), line("Bright, fragrant, full of character.", delivery="after a pause"),
                     line("Fresh from the orchard.")]),
            shot(5, [line("Ready.", voiceover=False, speaker="maya"), line("Carefully prepared."),
                     line("It begins with fruit.")], subjects=("maya",))]}
        lk = {**models.DEFAULT_LOOK, "tempo": "calm"}
        out = shots.normalize(raw, self.scene, lk, SUBJECTS, [])
        first, second = out["shots"]
        self.assertEqual([(d["line"], d["voiceover"], d["speaker"]) for d in first["dialogue"]],
                         [("It begins with fruit.", True, None), ("Bright, fragrant, full of character.", True, None)])
        self.assertEqual(first["dialogue"][1]["delivery"], "after a pause")
        self.assertEqual([(d["line"], d["voiceover"], d["speaker"]) for d in second["dialogue"]],
                         [("Ready.", False, "maya"), ("Carefully prepared.", True, None)])
        self.assertEqual(first["subjects"], ["pouch"])  # a narrator is not put in frame
        # an invented line and a repeated one are both dropped
        self.assertTrue(any("Dropped 2" in w for w in out["warnings"]))

    def test_locked_narration_the_planner_left_out_is_still_placed(self):
        raw = {"summary": "s", "soundscape": "", "music": "", "look": {}, "shots": [shot(0, []), shot(5, [])]}
        out = shots.normalize(raw, self.scene, {**models.DEFAULT_LOOK, "tempo": "calm"}, SUBJECTS, [])
        placed = [d for s in out["shots"] for d in s["dialogue"]]
        self.assertIn({"speaker": None, "line": "Carefully prepared.", "delivery": "", "voiceover": True}, placed)

    def test_brief_renders_an_off_screen_narrator(self):
        clip = [{**shot(0, [line("It begins with fruit.", speaker=None)]), "idx": 0},
                {**shot(3, [line("Ready.", voiceover=False, speaker="maya")], subjects=("maya",)), "idx": 1}]
        refs, _ = router.route(clip_shots=clip, scene_shots=clip, subjects=SUBJECTS, uploads=UPLOADS)
        out = brief.compile_brief(shots=clip, render_frames=158, lead_frames=0, width=768, height=1344, refs=refs,
                                  subjects=SUBJECTS, look=models.DEFAULT_LOOK, audio=models.DEFAULT_AUDIO,
                                  plan={"summary": "@pouch on a plinth.", "soundscape": "", "music": ""})
        text = out["text"]
        self.assertIn("The narrator (S1) says in an off-screen voiceover: <d>[English] It begins with fruit.</d>", text)
        self.assertIn("(S2) says: <d>[English] Ready.</d>", text)
        self.assertNotIn("@narrates", text)


if __name__ == "__main__":
    unittest.main()
