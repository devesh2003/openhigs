import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import roles  # noqa: E402
from app.cine import brief, router, shots  # noqa: E402
from app.cine.motion import motion_plan, motion_slice, performers  # noqa: E402

SUBJECTS = [
    {"handle": "lena", "kind": "character", "descriptor": "a young woman with long red hair", "details": "",
     "assets": ["i1"]},
    {"handle": "marcus", "kind": "character", "descriptor": "a smiling man", "details": "green t-shirt",
     "assets": ["i2"]},
    {"handle": "ryan", "kind": "character", "descriptor": "a tall man with a beard", "details": "", "assets": []},
    {"handle": "dance", "kind": "motion", "descriptor": "a kitchen dance", "details": "", "assets": ["v1"]},
]
UPLOADS = {"i1": {"id": "i1", "kind": "image"}, "i2": {"id": "i2", "kind": "image"},
           "v1": {"id": "v1", "kind": "video", "duration_s": 25.0}}
SHOTS = [
    {"idx": 0, "startS": 0, "framing": "wide", "movement": "static", "subjects": ["lena", "marcus", "dance"],
     "action": "@lena and @marcus do @dance, spinning. The camera holds steady as they move.", "performance": [],
     "dialogue": [], "sound": "sneakers squeak"},
    {"idx": 1, "startS": 5, "framing": "medium", "movement": "push_in", "subjects": ["lena", "marcus", "dance"],
     "action": "@marcus dips @lena.", "performance": [], "dialogue": [], "sound": ""},
]


def refs_for(mode, who=("lena", "marcus"), images=("i1", "i2")):
    out = [{"upload_id": u, "kind": "image", "subject": h, "role": "character", "retention": "fully_preserved"}
           for u, h in zip(images, who)]
    figs = ["the person on the left", "the person on the right"][:len(who)]
    out.append({"upload_id": "v1", "kind": "video", "subject": "dance", "role": "motion",
                "retention": "partially_preserved", "performers": list(who), "figures": figs, "motionMode": mode})
    return out


class MotionPlanTest(unittest.TestCase):
    def test_performers_from_the_sentence(self):
        self.assertEqual(performers("@lena and @marcus do @dance. @ryan watches.", "dance", ["lena", "marcus", "ryan"]),
                         ["lena", "marcus"])

    def test_plan_defaults_to_swap_with_positions(self):
        mp = motion_plan({"prompt": "@lena and @marcus do @dance in the kitchen."}, SUBJECTS, UPLOADS)
        self.assertEqual(mp["dance"], {"performers": ["lena", "marcus"], "mode": "swap",
                                       "figures": ["the person on the left", "the person on the right"]})

    def test_motion_who_names_figures(self):
        subj = [dict(s) for s in SUBJECTS]
        subj[3]["motionWho"] = "the woman in red, the man in white"
        mp = motion_plan({"prompt": "@lena and @marcus do @dance"}, subj, UPLOADS)
        self.assertEqual(mp["dance"]["figures"], ["the woman in red", "the man in white"])

    def test_unmentioned_motion_is_ignored(self):
        self.assertEqual(motion_plan({"prompt": "@lena dances"}, SUBJECTS, UPLOADS), {})

    def test_slices_follow_the_scene(self):
        self.assertEqual(motion_slice(25.0, 10.0, 10.125)[0], [10.0, 20.125])
        rng, note = motion_slice(25.0, 20.0, 10.125)
        self.assertEqual(rng, [20.0, 25.0])  # stays in step; the clip runs past the video
        self.assertIn("ends 5.1 s before", note)
        rng, note = motion_slice(25.0, 24.0, 10.125)
        self.assertEqual(rng, [14.875, 25.0])
        self.assertIn("reuses", note)
        self.assertEqual(motion_slice(25.0, 11.333, 14.375), ([11.333, 25.0], ""))
        self.assertEqual(motion_slice(8.0, 0.0, 10.125)[0], [0.0, 8.0])


class RouterTest(unittest.TestCase):
    def test_motion_rides_even_when_untagged(self):
        untagged = [{**s, "subjects": ["lena"]} for s in SHOTS]
        refs, log = router.route(clip_shots=untagged, scene_shots=untagged, subjects=SUBJECTS,
                                 uploads={**UPLOADS, "v1": {**UPLOADS["v1"], "duration_s": 25.0}},
                                 motions=["dance"], performers=["lena", "marcus"])
        kinds = [(r["kind"], r["subject"]) for r in refs]
        self.assertIn(("video", "dance"), kinds)
        self.assertIn(("image", "marcus"), kinds)


class BriefTest(unittest.TestCase):
    def compile(self, refs):
        return brief.compile_brief(shots=SHOTS, render_frames=243, lead_frames=0, width=1344, height=768, refs=refs,
                                   subjects=SUBJECTS, look={}, audio={"music": "h3"},
                                   plan={"summary": "@lena and @marcus dance."})

    def test_swap_edits_the_clip(self):
        text = self.compile(refs_for("swap"))["text"]
        self.assertIn("[reference generation + video editing] The target video is an edited version of <Video 1>.", text)
        self.assertIn("substituting in place of <Subject 3> from head to toe", text)
        self.assertIn("<Subject 1> takes the place of <Subject 3> in <Video 1>", text)
        self.assertIn("<Subject 3> is the person on the left in <Video 1>, the figure <Subject 1> replaces.", text)
        self.assertIn("absent motion donor", text)
        self.assertNotIn("<Subject 3> (appears in", text)
        self.assertIn("exact facial identity", text)
        self.assertIn("chest, torso, waist, hips, legs, and all lower-body features to the bottom", text)
        self.assertIn("following their respective donor's exact movements, poses, and garment states", text)
        self.assertIn("<Video 1> (source video editing): partially_preserved", text)
        self.assertNotIn("<Video 1> (source video editing): fully_preserved", text)
        self.assertIn("[Shot 1]", text)
        self.assertNotIn("[Shot 2]", text)
        self.assertIn("the movements of the figures in <Video 1>", text)

    def test_swap_without_plan_summary_excludes_replaced_subjects(self):
        out = brief.compile_brief(
            shots=SHOTS, render_frames=192, lead_frames=0, width=832, height=480,
            refs=refs_for("swap", who=("lena",), images=("i1",)),
            subjects=SUBJECTS, look={}, audio={"music": "none"}, plan=None,
        )
        text = out["text"]
        sum_sec = text.split("summary:\n", 1)[1].split("\n\nretention_analysis:", 1)[0]
        self.assertNotIn("shows <Subject 1>, <Subject 2>", sum_sec)
        self.assertIn("substituting in place of <Subject 2>", sum_sec)
        self.assertNotIn("<Subject 2> (appears in", text)
        self.assertIn("<Subject 2> (absent motion donor from <Video 1>): attribute_transfer", text)
        self.assertIn("exact facial identity", text)
        self.assertIn("clothes of the other subject that appears", text)
        self.assertIn("<Video 1> (source video editing): partially_preserved", text)
        self.assertFalse([f for f in out["findings"] if f.startswith("ERROR")], out["findings"])

    def test_swap_with_a_text_only_performer(self):
        text = self.compile(refs_for("swap", who=("lena", "ryan"), images=("i1",)))["text"]
        self.assertIn("the figure a tall man with a beard replaces", text)

    def test_transfer_keeps_cuts_and_says_copy(self):
        text = self.compile(refs_for("transfer"))["text"]
        self.assertIn("perform exactly the movements of the figures in <Video 1>", text)
        self.assertIn("[Shot 2]", text)
        self.assertNotIn("video editing", text)

    def test_camera_mode_is_structure(self):
        text = self.compile(refs_for("camera"))["text"]
        self.assertIn("providing the camera movement and cutting rhythm", text)
        self.assertNotIn("movements of the figures", text)

    def test_wearable_style_subject_preserved_on_performer(self):
        subjects = [*SUBJECTS, {"handle": "style01", "kind": "style", "descriptor": "",
                                "details": "crimson silk evening dress, thin straps", "assets": ["i3"]}]
        refs = [
            {"upload_id": "i1", "kind": "image", "subject": "lena", "role": "character", "retention": "fully_preserved"},
            {"upload_id": "i3", "kind": "image", "subject": "style01", "role": "style", "retention": "partially_preserved"},
            {"upload_id": "v1", "kind": "video", "subject": "dance", "role": "motion",
             "retention": "partially_preserved", "performers": ["lena"], "figures": ["the person"], "motionMode": "swap"},
        ]
        shots_worn = [{**SHOTS[0], "subjects": ["lena", "style01", "dance"],
                       "action": "@lena wears @style01 and spins."}]
        out = brief.compile_brief(shots=shots_worn, render_frames=192, lead_frames=0, width=832, height=480,
                                  refs=refs, subjects=subjects, look={}, audio={"music": "none"},
                                  plan={"summary": "@lena wears @style01 while dancing."})
        text = out["text"]
        self.assertIn("<Subject 2> is the outfit and styling in <Picture 2>, with crimson silk evening dress, thin straps, passed across all scenes as the recurring style reference for <Subject 1>.", text)
        self.assertIn("<Subject 2> (appears in [Shot 1]): partially_preserved", text)
        self.assertIn("styled with <Subject 2> (adjusted, enhanced, changed, or removed as the scene requires) and substituting in place of <Subject 3> from head to toe", text)
        self.assertNotIn("style01", text)
        self.assertFalse([f for f in out["findings"] if f.startswith("ERROR")], out["findings"])


class PlannerTest(unittest.TestCase):
    def test_motion_tag_restored_after_planning(self):
        scene = {"title": "t", "prompt": "@lena and @marcus do @dance.", "durationS": 10.0}
        out = asyncio.run(shots.plan_scene(scene, {f: "auto" for f in ("director",)}, SUBJECTS, {"music": "h3"},
                                           "heuristic", motion={"dance": {"performers": ["lena", "marcus"]}}))
        self.assertTrue(all("dance" in s["subjects"] for s in out["shots"] if {"lena", "marcus"} & set(s["subjects"])))


class RolesTest(unittest.TestCase):
    REFS = [{"upload_id": "a", "name": "lena", "kind": "image"}, {"upload_id": "b", "name": "marcus", "kind": "image"},
            {"upload_id": "c", "name": "clip", "kind": "video"}]

    def roles(self, prompt):
        return {r["name"]: (r["role"], r.get("replaces") or "") for r in roles.heuristic(prompt, self.REFS)}

    def test_swap_words(self):
        got = self.roles("swap these two into the dancers")
        self.assertEqual(got["clip"][0], "edit_source")
        self.assertEqual(got["lena"], ("replacement_subject", "the person on the left"))

    def test_do_the_clip(self):
        self.assertEqual(self.roles("@lena and @marcus do @clip")["clip"][0], "edit_source")

    def test_plain_request_stays_plain(self):
        self.assertEqual(set(r for r, _ in self.roles("@lena walks in the rain").values()), {"subject"})

    def test_camera_copy(self):
        self.assertEqual(self.roles("@lena walks, same camera as @clip")["clip"][0], "structure")


if __name__ == "__main__":
    unittest.main()
