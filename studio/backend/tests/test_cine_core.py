import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from app.cine import brief, clips, models, router, sheets, shots  # noqa: E402

SUBJECTS = [
    {"handle": "maya", "kind": "character", "descriptor": "a young woman", "details": "short black hair, a red coat",
     "assets": ["i1", "i2", "i3", "i4"], "voice": "a1", "pinned": False},
    {"handle": "can", "kind": "product", "descriptor": "a silver can", "details": "brushed aluminium",
     "assets": ["i5", "v1"], "voice": None, "pinned": False},
    {"handle": "roof", "kind": "location", "descriptor": "a rooftop", "details": "", "assets": ["i6"], "voice": None,
     "pinned": True},
]
UPLOADS = {f"i{k}": {"id": f"i{k}", "kind": "image", "name": f"img{k}"} for k in range(1, 7)}
UPLOADS["v1"] = {"id": "v1", "kind": "video", "duration_s": 6.0, "name": "demo"}
UPLOADS["a1"] = {"id": "a1", "kind": "audio", "duration_s": 4.0, "name": "voice"}
SHOTS = [
    {"idx": 0, "startS": 0.0, "framing": "wide", "movement": "push_in", "subjects": ["maya"],
     "action": "@maya walks to the edge.", "performance": [{"subject": "maya", "emotion": "calm", "intensity": 2}],
     "dialogue": [{"speaker": "maya", "line": "We only get one shot.", "delivery": "quietly"}], "sound": "Rain."},
    {"idx": 1, "startS": 3.0, "framing": "macro", "movement": "orbit", "subjects": ["can"],
     "action": "@can glints under neon.", "performance": [], "dialogue": [], "sound": ""},
]


def look():
    return {**models.DEFAULT_LOOK, "lens": "anamorphic", "aperture": "f1_4"}


class RouterTest(unittest.TestCase):
    def test_budget_and_roles(self):
        refs, log = router.route(clip_shots=SHOTS, scene_shots=SHOTS, subjects=SUBJECTS, uploads=UPLOADS)
        kinds = [r["kind"] for r in refs]
        self.assertLessEqual(kinds.count("image"), 9)
        self.assertIn("audio", kinds)  # maya speaks
        self.assertIn("video", kinds)  # can is used in the clip
        roof = [r for r in refs if r["subject"] == "roof"]
        self.assertEqual(roof[0]["retention"], "partially_preserved")
        self.assertEqual(next(r for r in refs if r["subject"] == "maya")["retention"], "fully_preserved")
        self.assertTrue(log)

    def test_tight_budget_builds_sheet(self):
        made = []

        def make(subject, imgs):
            made.append(subject["handle"])
            return {"id": "sheet1", "kind": "image", "name": "sheet"}

        refs, log = router.route(clip_shots=SHOTS, scene_shots=SHOTS, subjects=SUBJECTS, uploads=UPLOADS,
                                 make_sheet=make, budget={"images": 3})
        self.assertEqual(made, ["maya"])
        self.assertTrue(any(r["sheet"] for r in refs))
        self.assertLessEqual(sum(r["kind"] == "image" for r in refs), 3)

    def test_long_voice_skipped(self):
        up = dict(UPLOADS, a1={"id": "a1", "kind": "audio", "duration_s": 40.0})
        refs, log = router.route(clip_shots=SHOTS, scene_shots=SHOTS, subjects=SUBJECTS, uploads=up)
        self.assertNotIn("audio", [r["kind"] for r in refs])
        self.assertTrue(any("2-15 s" in line for line in log))

    def test_sheet_image(self):
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for i in range(3):
                p = Path(td) / f"{i}.png"
                Image.new("RGB", (300, 500), (i * 60, 90, 120)).save(p)
                paths.append(p)
            w, h = sheets.build_sheet(paths, Path(td) / "sheet.png")
            self.assertGreater(w, h)


class BriefTest(unittest.TestCase):
    def compile(self, **kw):
        refs, _ = router.route(clip_shots=SHOTS, scene_shots=SHOTS, subjects=SUBJECTS, uploads=UPLOADS)
        args = dict(shots=SHOTS, render_frames=158, lead_frames=0, width=1344, height=768, refs=refs,
                    subjects=SUBJECTS, look=look(), audio=models.DEFAULT_AUDIO,
                    plan={"summary": "@maya toasts the city with @can.", "soundscape": "Rain on metal.",
                          "music": "A low synth pulse."})
        args.update(kw)
        return brief.compile_brief(**args)

    def test_deterministic(self):
        self.assertEqual(self.compile()["text"], self.compile()["text"])

    def test_sections_and_dialogue(self):
        out = self.compile()
        text = out["text"]
        for section in ("subject_definitions:", "summary:", "retention_analysis:", "detailed_description:",
                        "overall_soundscape:", "non_diegetic_music:"):
            self.assertIn(section, text)
        self.assertIn("<d>[English] We only get one shot.</d>", text)
        self.assertIn("At 00:03.000, the camera cuts to a macro shot", text)
        self.assertIn("anamorphic lens", text)
        self.assertIn("very shallow depth of field", text.lower())
        self.assertNotIn("@", text)
        self.assertEqual(out["mode"], "ref2va")

    def test_text_only_is_fl2va(self):
        out = self.compile(refs=[])
        self.assertEqual(out["mode"], "fl2va")
        self.assertIn("a young woman with short black hair", out["text"])
        self.assertIn("integrated_multimodal_description:", out["text"])

    def test_music_off(self):
        out = self.compile(audio={**models.DEFAULT_AUDIO, "music": "none"})
        self.assertIn("non_diegetic_music:\nN/A", out["text"])

    def test_continuation_shifts_cuts(self):
        out = self.compile(render_frames=192, lead_frames=22, continuation="tail")
        self.assertIn("At 00:03.917", out["text"])
        self.assertIn("continues it seamlessly", out["text"])

    def test_negative_phrasing_warned(self):
        bad = [dict(SHOTS[0], action="@maya walks with no umbrella."), SHOTS[1]]
        self.assertTrue(self.compile(shots=bad)["warnings"])

    def test_continuous_is_one_shot_with_moves(self):
        beats = [dict(SHOTS[0]), dict(SHOTS[1], framing="close", startS=4.0, subjects=["maya"],
                                       action="@maya lifts her glass toward the skyline.")]
        out = self.compile(shots=beats, render_frames=192, lead_frames=22, continuation="tail", continuous=True)
        text = out["text"]
        self.assertIn("[Shot 1]", text)
        self.assertNotIn("[Shot 2]", text)
        self.assertNotIn("cuts to", text)
        self.assertIn("The shot continues, and the camera moves into a wide shot.", text)
        self.assertIn("At 00:04.917, in the same unbroken shot, the camera moves in to a close-up.", text)
        self.assertIn("one continuous, unbroken camera take", text)
        self.assertIn("lifts her glass", text)  # the long merged body is not trimmed
        self.assertIn("<d>[English] We only get one shot.</d>", text)
        self.assertFalse([f for f in out["findings"] if f.startswith("ERROR")])

    def test_continuous_drops_competing_camera_prose(self):
        beats = [dict(SHOTS[0]), dict(SHOTS[1], framing="close", startS=4.0, subjects=["maya"],
                                       action="The camera holds steady as @maya lifts her glass. The camera tracks her.")]
        text = self.compile(shots=beats, refs=[], continuous=True)["text"]
        self.assertIn("close-up. The young woman lifts her glass.", text)
        self.assertNotIn("The camera holds steady", text)
        self.assertNotIn("tracks her", text)

    def test_continuous_first_clip_and_pull_back(self):
        beats = [dict(SHOTS[0], framing="close"), dict(SHOTS[1], framing="wide", startS=4.0)]
        text = self.compile(shots=beats, continuous=True)["text"]
        self.assertIn("in a close-up", text.lower())
        self.assertIn("the camera eases back to a wide shot", text)


class PlannerTest(unittest.TestCase):
    scene = {"title": "t", "durationS": 12.0,
             "prompt": '@maya waits. @maya says @speaks("Ready.") Then @can spins.'}

    def test_invented_lines_dropped_and_locked_kept(self):
        raw = {"summary": "s", "soundscape": "", "music": "", "look": {},
               "shots": [{"startS": 0, "framing": "wide", "movement": "static", "subjects": ["maya"],
                          "action": "@maya waits.", "performance": [],
                          "dialogue": [{"speaker": "maya", "line": "Hello there!", "delivery": ""}], "sound": ""},
                         {"startS": 0.5, "framing": "bogus", "movement": "push_in", "subjects": ["can"],
                          "action": "too short", "performance": [], "dialogue": [], "sound": ""},
                         {"startS": 6.02, "framing": "close", "movement": "orbit", "subjects": ["can"],
                          "action": "@can spins.", "performance": [], "dialogue": [], "sound": ""}]}
        lk = {**models.DEFAULT_LOOK, "tempo": "dynamic"}
        out = shots.normalize(raw, self.scene, lk, SUBJECTS, [])
        self.assertEqual(len(out["shots"]), 2)  # the 0.5 s shot folds into shot 1
        lines = [d["line"] for s in out["shots"] for d in s["dialogue"]]
        self.assertEqual(lines, ["Ready."])
        self.assertTrue(any("Dropped" in w for w in out["warnings"]))
        self.assertAlmostEqual(out["shots"][1]["startS"] * 24, round(out["shots"][1]["startS"] * 24), places=3)

    def test_heuristic_end_to_end(self):
        lk = models.DEFAULT_LOOK
        out = asyncio.run(shots.plan_scene(self.scene, lk, SUBJECTS, models.DEFAULT_AUDIO, "heuristic"))
        self.assertEqual([d["line"] for s in out["shots"] for d in s["dialogue"]], ["Ready."])
        self.assertTrue(all(v for v in out["resolvedLook"].values()))
        plan = clips.plan_clips([s["startS"] for s in out["shots"][1:]], 12.0, models.resolve_config({}))
        self.assertEqual(len(plan), 1)

    def test_continuous_beats_hold_and_hash(self):
        scene = {"title": "t", "durationS": 30.0,
                 "prompt": "@maya enters. @maya crosses the room. @maya sits. @maya looks up. @maya smiles."}
        lk = {**models.DEFAULT_LOOK, "tempo": "chaotic"}
        out = asyncio.run(shots.plan_scene(scene, lk, SUBJECTS, models.DEFAULT_AUDIO, "heuristic", continuous=True))
        starts = [s["startS"] for s in out["shots"]]
        self.assertTrue(all(b - a >= shots.CONTINUOUS_MIN_HOLD - 1e-6 for a, b in zip(starts, starts[1:])))
        self.assertEqual(out["shots"][1]["movement"], "push_in")
        self.assertNotEqual(shots.plan_hash(scene, lk, SUBJECTS, models.DEFAULT_AUDIO, "llm"),
                            shots.plan_hash(scene, lk, SUBJECTS, models.DEFAULT_AUDIO, "llm", True))

    def test_continuous_keeps_beats_under_single_tempo(self):
        raw = {"summary": "s", "soundscape": "", "music": "", "look": {"tempo": "single"},
               "shots": [{"startS": t, "framing": "wide", "movement": "static", "subjects": ["maya"],
                          "action": f"Beat {t}.", "performance": [], "dialogue": [], "sound": ""} for t in (0, 6, 12)]}
        scene = {"title": "t", "durationS": 18.0, "prompt": "@maya walks."}
        out = shots.normalize(raw, scene, models.DEFAULT_LOOK, SUBJECTS, ["tempo"], continuous=True)
        self.assertEqual(len(out["shots"]), 3)
        self.assertEqual(len(shots.normalize(raw, scene, models.DEFAULT_LOOK, SUBJECTS, ["tempo"])["shots"]), 1)

    def test_continuity_validated(self):
        with self.assertRaises(models.ConfigError):
            models.resolve_config({"config": {"clip": {"continuity": "oner"}}})


class SubjectAutoDescribeTest(unittest.TestCase):
    def test_describe_subject_endpoint_and_clip_refresh(self):
        from unittest.mock import patch
        from app import analysis, config
        from app.cine.service import CineService, StudioError
        from app.db import Database

        class DummyJobs:
            def __init__(self):
                self.jobs = {}
                self.listeners = []

            def to_api(self, job):
                return {"id": job.id, "status": job.status, "video_url": job.video_url, "thumb_url": job.thumb_url}

        class DummyBus:
            def publish(self, msg):
                pass

        with tempfile.TemporaryDirectory() as td:
            tpath = Path(td)
            db = Database(tpath / "test.db")
            uploads_dir = tpath / "uploads"
            uploads_dir.mkdir()
            img_path = uploads_dir / "u_img1.png"
            Image.new("RGB", (256, 384), (180, 140, 120)).save(img_path)
            db.save_upload({
                "id": "u_img1", "name": "ref.png", "ext": "png", "kind": "image",
                "width": 256, "height": 384, "size": img_path.stat().st_size, "created_at": 1.0,
            })

            svc = CineService(db, DummyJobs(), DummyBus(), lambda u: {**u, "url": f"/u/{u['id']}", "thumb_url": f"/u/{u['id']}"})
            pid = svc.create_project("Test")["project"]["id"]
            sub = svc.create_subject(pid, {"handle": "hero", "kind": "character"})

            # Without attached images, describe_subject raises a StudioError
            with self.assertRaises(StudioError):
                asyncio.run(svc.describe_subject(sub["id"]))

            svc.patch_subject(sub["id"], {"assets": ["u_img1"]})
            sc = svc.create_scene(pid, {
                "title": "S1",
                "prompt": "@hero stands on the balcony.",
                "durationS": 6.0,
                "shots": [{
                    "idx": 0, "startS": 0.0, "framing": "medium", "movement": "static",
                    "subjects": ["hero"], "action": "@hero looks across the balcony.",
                    "performance": [], "dialogue": [], "sound": "",
                }],
            })
            svc.compile(sc["id"])

            with patch.object(config, "UPLOADS_DIR", uploads_dir), patch.object(config, "MOCK", True):
                enriched = asyncio.run(svc.describe_subject(sub["id"]))

            self.assertIn("slender young adult", enriched["descriptor"])
            self.assertIn("chest and upper torso", enriched["details"])
            self.assertIn("hips and toned legs down to the ankles and feet", enriched["details"])
            # Compiled clip brief refreshes automatically with the new head-to-toe details
            updated_scene = svc.bundle(pid)["scenes"][0]
            self.assertIn("chest and upper torso", updated_scene["clips"][0]["brief"])

            # Test clone_project copies subjects, scenes, clips, and finished takes cleanly
            outputs_dir = tpath / "outputs"
            outputs_dir.mkdir()
            orig_cid = updated_scene["clips"][0]["id"]
            from app.jobs import Job
            done_job = Job(
                id="j_orig1", kind="clip", status="done", progress=1.0, stage="Done",
                params={"scope": "studio", "clip_id": orig_cid, "prompt": "S1 clip 1"},
                brief=updated_scene["clips"][0]["brief"], seed=42, width=832, height=480,
                frames=158, duration_s=6.5833, resolution="480p",
                video_url="/media/outputs/j_orig1.mp4", thumb_url="/media/outputs/j_orig1.jpg",
                extra={"scope": "studio", "clip_id": orig_cid, "scene_id": sc["id"], "project_id": pid, "take": 1},
            )
            (outputs_dir / "j_orig1.mp4").write_bytes(b"mp4data")
            (outputs_dir / "j_orig1.jpg").write_bytes(b"jpgdata")
            svc.jobs.jobs["j_orig1"] = done_job
            db.save_job(done_job.to_db())
            svc.patch_clip(orig_cid, {"selectedTake": "j_orig1"})

            with patch.object(config, "OUTPUTS_DIR", outputs_dir):
                cloned = svc.clone_project(pid, "main-1-qa")

            self.assertEqual(cloned["project"]["name"], "main-1-qa")
            self.assertEqual(len(cloned["subjects"]), 1)
            self.assertEqual(len(cloned["scenes"]), 1)
            cloned_clip = cloned["scenes"][0]["clips"][0]
            new_tid = cloned["idMap"]["takes"]["j_orig1"]
            self.assertEqual(cloned_clip["selectedTake"], new_tid)
            self.assertEqual(len(cloned_clip["takes"]), 1)
            self.assertTrue((outputs_dir / f"{new_tid}.mp4").exists())

        cleaned = analysis._clean_subject_text("“dark hair”, toned torso — without any blemishes.", 500)
        self.assertNotIn("without", cleaned)
        self.assertNotIn("“", cleaned)
        self.assertNotIn("—", cleaned)


if __name__ == "__main__":
    unittest.main()
