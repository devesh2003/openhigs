"""Director edit operations and project views: span edits that refuse ambiguity instead of guessing,
no whole-field rewrites of long prompts, shot-list ops, compact snapshots."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_mcp import ops, snapshot  # noqa: E402

PROMPT = ("SHOT 1 | 0-5 SECONDS\nA gloved hand slides the tray into the freezer.\n"
          "SHOT 2 | 5-10 SECONDS\nThe tray sits on the rack. Narrator:\n\u201cInto the cold.\u201d\n")


class TextOpsTest(unittest.TestCase):
    def test_span_edits(self):
        out = ops.apply_text_ops(PROMPT, [
            {"op": "replace_span", "find": "the tray into", "with": "the black hexagonal tray into"},
            {"op": "insert", "after": "The tray sits on the rack.", "text": " Frost forms on its rim."},
            {"op": "delete_span", "find": "SHOT 1 | 0-5 SECONDS\n"},
            {"op": "append", "text": "@narrates(\"Then freeze-dried.\")"},
        ])
        self.assertIn("black hexagonal tray into", out)
        self.assertIn("rack. Frost forms on its rim. Narrator", out)
        self.assertFalse(out.startswith("SHOT 1"))
        self.assertTrue(out.endswith('@narrates("Then freeze-dried.")'))

    def test_ambiguous_or_missing_find_is_refused(self):
        with self.assertRaisesRegex(ops.OpError, "occurs 2 times"):
            ops.apply_text_ops(PROMPT, [{"op": "replace_span", "find": "tray", "with": "pan"}])
        with self.assertRaisesRegex(ops.OpError, "not in the text"):
            ops.apply_text_ops(PROMPT, [{"op": "delete_span", "find": "the drawer"}])

    def test_whole_rewrite_only_for_short_fields(self):
        self.assertEqual(ops.apply_text_ops("short", [{"op": "set", "text": "new"}]), "new")
        with self.assertRaisesRegex(ops.OpError, "replace_span"):
            ops.apply_text_ops("x" * 900, [{"op": "set", "text": "rewritten"}])

    def test_batch_is_all_or_nothing(self):
        with self.assertRaises(ops.OpError):
            ops.apply_text_ops(PROMPT, [{"op": "replace_span", "find": "gloved", "with": "bare"},
                                        {"op": "replace_span", "find": "nope", "with": "x"}])


class ShotOpsTest(unittest.TestCase):
    SHOTS = [{"idx": 0, "startS": 0.0, "action": "A hand slides the tray in.", "subjects": ["tray"]},
             {"idx": 1, "startS": 5.0, "action": "The same tray rests.", "subjects": ["tray", "pouch"]}]

    def test_shot_ops(self):
        out = ops.apply_shot_ops(self.SHOTS, [
            {"op": "replace_in_shot", "idx": 1, "find": "The same tray", "with": "The black hexagonal tray"},
            {"op": "set_shot_field", "idx": 1, "field": "subjects", "value": ["tray"]},
            {"op": "add_shot", "shot": {"startS": 2.5, "action": "Frost blooms."}},
        ])
        self.assertEqual([s["startS"] for s in out], [0.0, 2.5, 5.0])
        self.assertEqual([s["idx"] for s in out], [0, 1, 2])
        self.assertEqual(out[2]["action"], "The black hexagonal tray rests.")
        self.assertEqual(out[2]["subjects"], ["tray"])
        self.assertEqual(self.SHOTS[1]["action"], "The same tray rests.")  # input untouched

    def test_bad_ops(self):
        with self.assertRaisesRegex(ops.OpError, "not a shot"):
            ops.apply_shot_ops(self.SHOTS, [{"op": "remove_shot", "idx": 5}])
        with self.assertRaisesRegex(ops.OpError, "field must be"):
            ops.apply_shot_ops(self.SHOTS, [{"op": "set_shot_field", "idx": 0, "field": "idx", "value": 3}])
        with self.assertRaisesRegex(ops.OpError, "at least one shot"):
            ops.apply_shot_ops(self.SHOTS, [{"op": "remove_shot", "idx": 0}, {"op": "remove_shot", "idx": 1}])


class SnapshotTest(unittest.TestCase):
    def test_overview_is_compact(self):
        clip = {"id": "c1", "idx": 0, "kind": "scene", "startS": 0, "endS": 5, "status": "done", "stale": False,
                "selectedTake": "j1", "takes": [{"id": "j1", "take": 1, "status": "done", "width": 768, "height": 1344,
                                                  "upscales": [{"job_id": "j2", "resolution": "1080p", "status": "done"}]}],
                "resolvedConfig": {"output": {"tier": "draft"}}, "quality": "fast", "steps": 12, "width": 768,
                "height": 1344, "renderFrames": 124, "refs": [{"subject": "tray"}], "shots": [{}], "brief": "x" * 5000,
                "routerLog": ["tray: shown in shot 1"]}
        bundle = {"project": {"id": "p", "name": "commercial", "version": 3}, "effective": {},
                  "subjects": [{"id": "s", "handle": "tray", "kind": "prop", "assetInfo": [{"id": "u", "name": "tray"}]}],
                  "scenes": [{"id": "sc", "idx": 0, "title": "S", "prompt": "p" * 9500, "shots": [{}] * 20,
                              "clips": [clip], "plan": {"method": "llm", "hash": "h"}, "cuts": {}}]}
        out = snapshot.overview(bundle)
        text = str(out)
        self.assertLess(len(text), 3000)
        self.assertNotIn("x" * 100, text)  # briefs only via get_clip_brief
        sc = out["scenes"][0]
        self.assertEqual(sc["promptChars"], 9500)
        self.assertEqual(sc["clips"][0]["takes"][0]["masters"][0]["id"], "j2")
        self.assertEqual(sc["clips"][0]["render"]["tier"], "draft")
        self.assertEqual(snapshot.clip_detail(clip)["routerLog"], ["tray: shown in shot 1"])


if __name__ == "__main__":
    unittest.main()
