import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cine import clips, models  # noqa: E402

FPS = 24


def cfg(**clip):
    c = models.deep_merge(models.DEFAULT_CONFIG, {"clip": clip})
    return models.validate_config(c)


class GridTest(unittest.TestCase):
    def test_trained_grid(self):
        g = clips.grid_frames()
        self.assertEqual(g[0], 124)
        self.assertEqual(g[-1], 362)
        self.assertTrue(all(f % 17 == 5 for f in g))

    def test_snap_up(self):
        g = clips.grid_frames()
        self.assertEqual(clips.snap_frames(10, g), 243)
        self.assertEqual(clips.snap_frames(10.125, g), 243)
        self.assertEqual(clips.snap_frames(1.0, g), 124)
        self.assertEqual(clips.snap_frames(40, g), 362)

    def test_outside_trained(self):
        g = clips.clip_grid(cfg(allowOutsideTrained=True, minS=2.0, maxS=20.0))
        self.assertLess(g[0], 124)
        self.assertGreater(g[-1], 362)

    def test_canvas_matches_draft_sizes(self):
        from app import config
        for aspect, size in config.DRAFT_SIZES.items():
            self.assertEqual(clips.canvas(aspect), size, aspect)
        w, h = clips.canvas("16:9", "draft")
        self.assertTrue(w % 32 == 0 and h % 32 == 0 and w * h < 0.5e6)
        rw, rh = clips.canvas("16:9", "rough")
        self.assertTrue(rw % 32 == 0 and rh % 32 == 0 and rw * rh < w * h and rw * rh < 0.3e6)

    def test_hyperflow_sampling(self):
        from app.cine.models import DEFAULT_CONFIG, deep_merge, sampling_plan, validate_config
        cfg = validate_config(deep_merge(DEFAULT_CONFIG, {"sampling": {"hyperflow": True}}))
        self.assertEqual(sampling_plan(cfg, has_refs=True, has_guides=False), (8, True, "fast"))
        self.assertFalse(sampling_plan(cfg, has_refs=True, has_guides=True)[1])

    def test_rough_tier_validates(self):
        from app.cine.models import DEFAULT_CONFIG, deep_merge, validate_config
        cfg = validate_config(deep_merge(DEFAULT_CONFIG, {"output": {"tier": "rough"}}))
        self.assertEqual(cfg["output"]["tier"], "rough")
        warnings = clips.validate_clip({"startS": 0, "endS": 10, "renderFrames": 243}, cfg, has_refs=True)
        self.assertTrue(any("Rough tier" in w for w in warnings))


def check_cover(test, plan, duration):
    test.assertAlmostEqual(plan[0]["startS"], 0.0, places=3)
    test.assertAlmostEqual(plan[-1]["endS"], duration, places=3)
    for a, b in zip(plan, plan[1:]):
        test.assertAlmostEqual(a["endS"], b["startS"], places=3)
    for c in plan:
        test.assertGreaterEqual(c["renderFrames"] / FPS + 1e-6, c["endS"] - c["startS"])
        test.assertEqual(c["renderFrames"] % 17, 5)


class PolicyTest(unittest.TestCase):
    cuts = [0, 3.0, 7.5, 9.0, 14.0, 18.5, 22.0]
    duration = 25.0

    def test_auto_cut_only_lands_on_cuts(self):
        plan = clips.plan_clips(self.cuts, self.duration, cfg())
        check_cover(self, plan, self.duration)
        self.assertTrue(2 <= len(plan) <= 3, plan)
        for c in plan:
            self.assertFalse(c["startsInShot"])
            self.assertIn(round(c["startS"], 3), {round(x, 3) for x in self.cuts})

    def test_auto_splits_a_long_shot(self):
        plan = clips.plan_clips([0, 2.0], 40.0, cfg())
        check_cover(self, plan, 40.0)
        self.assertTrue(any(c["startsInShot"] for c in plan))
        self.assertTrue(all(c["renderFrames"] <= 362 for c in plan))

    def test_fixed(self):
        plan = clips.plan_clips(self.cuts, self.duration, cfg(policy="fixed", targetS=8.0))
        check_cover(self, plan, self.duration)
        self.assertEqual(len(plan), 4)
        for c in plan:
            self.assertGreaterEqual(c["endS"] - c["startS"], 5.167 - 1.01)

    def test_max_packs_whole_shots(self):
        plan = clips.plan_clips(self.cuts, self.duration, cfg(policy="max", targetS=10.125))
        check_cover(self, plan, self.duration)
        for c in plan:
            self.assertLessEqual(c["endS"] - c["startS"], 10.125 + 1e-6)
            self.assertFalse(c["startsInShot"])

    def test_auto_prefers_target_over_many_short_clips(self):
        plan = clips.plan_clips([6.25, 12.5, 18.75], 25.0, cfg())
        self.assertEqual(len(plan), 2, plan)

    def test_single_short_scene(self):
        plan = clips.plan_clips([], 6.0, cfg())
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["renderFrames"], 158)

    def test_each_policy_25s(self):
        for policy in ("auto", "fixed", "max"):
            plan = clips.plan_clips(self.cuts, self.duration, cfg(policy=policy))
            check_cover(self, plan, self.duration)
            self.assertTrue(2 <= len(plan) <= 3, (policy, plan))


class ShotsAndChecksTest(unittest.TestCase):
    def test_clip_shots_retimed(self):
        shots = [{"idx": 0, "startS": 0}, {"idx": 1, "startS": 4.0}, {"idx": 2, "startS": 9.0}]
        local = clips.clip_shots(shots, 4.0, 12.0)
        self.assertEqual([s["sceneIdx"] for s in local], [1, 2])
        self.assertEqual(local[0]["startS"], 0)
        self.assertEqual(local[1]["startS"], 5.0)
        mid = clips.clip_shots(shots, 6.0, 8.0)
        self.assertTrue(mid[0]["continues"])

    def test_validators(self):
        c = {"startS": 0, "endS": 4.0, "renderFrames": 124}
        w = clips.validate_clip(c, cfg(), ref_video_s=16, words=30)
        self.assertEqual(len(w), 2)
        self.assertEqual(clips.negative_phrasing("She walks with no umbrella"), ["no"])

    def test_cost(self):
        short = clips.estimate_seconds(124, 1344, 768, 20)
        long = clips.estimate_seconds(362, 1344, 768, 20)
        self.assertGreater(long, short * 4)
        self.assertEqual(clips.cost_table()[0]["relCost"], 1.0)

    def test_locked_lines(self):
        lines = models.locked_lines('@maya looks up: @speaks("We only get one shot.") then @can rolls.')
        self.assertEqual(lines, [{"line": "We only get one shot.", "speaker": "maya"}])
        self.assertEqual(models.mentions('@Maya and @can, @speaks("x")'), ["maya", "can"])

    def test_quality_plan(self):
        base = models.resolve_config({})
        self.assertEqual(models.sampling_plan(base, False, False), (20, False, "standard"))
        self.assertEqual(models.sampling_plan(base, True, False), (25, False, "standard"))
        fast = models.resolve_config({"config": {"sampling": {"quality": "fast"}}})
        self.assertEqual(models.sampling_plan(fast, False, False), (8, True, "fast"))
        self.assertEqual(models.sampling_plan(fast, True, False), (12, False, "fast"))
        self.assertEqual(models.sampling_plan(fast, False, True), (12, False, "fast"))
        high = models.resolve_config({"config": {"sampling": {"quality": "high", "steps": 40}}})
        self.assertEqual(models.sampling_plan(high, True, False), (40, False, "high"))
        legacy = models.resolve_config({"config": {"sampling": {"turbo": True}}})
        self.assertEqual(models.sampling_plan(legacy, False, False), (8, True, "fast"))
        with self.assertRaises(models.ConfigError):
            models.resolve_config({"config": {"sampling": {"quality": "ultra"}}})

    def test_config_resolution(self):
        project = {"config": {"clip": {"targetS": 8.0}}}
        scene = {"configOverrides": {"clip": {"policy": "max"}}}
        r = models.resolve_config(project, scene)
        self.assertEqual((r["clip"]["targetS"], r["clip"]["policy"]), (8.0, "max"))
        with self.assertRaises(models.ConfigError):
            models.resolve_config({"config": {"clip": {"overlapFrames": 20}}})


if __name__ == "__main__":
    unittest.main()
