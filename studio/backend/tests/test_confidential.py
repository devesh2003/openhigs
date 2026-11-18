"""Confidential planning with stubbed models: the local model is a function of the call name, the
hosted endpoint is a fake _post that records every outbound request body."""
import asyncio
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, hosted, settings  # noqa: E402
from app.cine import confidential, models  # noqa: E402

SECRET = "she lowers the towel and touches her bare breasts"
SCENE = {"title": "Morning", "durationS": 10.0,
         "prompt": f"@maya stands by the window in golden light. Then {SECRET}. She smiles at the camera."}
SUBJECTS = [{"handle": "maya", "kind": "character", "descriptor": "a young woman", "details": "blonde hair, nude"}]
LOOK = {**models.DEFAULT_LOOK, "tempo": "calm"}

REDACTED = {
    "title": "Morning",
    "prompt": "@maya stands by the window in golden light. Then [[P1]]. She smiles at the camera.",
    "context": "",
    "subjects": [{"handle": "maya", "descriptor": "a young woman", "details": "blonde hair, [[P2]]"}],
    "vault": [{"token": "[[P1]]", "kind": "action", "original": SECRET, "standIn": "a slow private moment by the window, about 4 s"},
              {"token": "[[P2]]", "kind": "body", "original": "nude", "standIn": "plainly dressed"}],
}


def cloud_plan(with_token=True):
    return {"summary": "@maya greets the morning.", "soundscape": "Birds outside.", "music": "Soft piano.", "typography": "",
            "look": {f: "none" if f == "director" else models.DEFAULT_LOOK[f] for f in []},
            "shots": [
                {"startS": 0, "framing": "wide", "movement": "static", "subjects": ["maya"],
                 "action": "@maya stands by the sunlit window, curtains drifting.", "performance": [], "dialogue": [], "sound": ""},
                {"startS": 5, "framing": "medium", "movement": "push_in", "subjects": ["maya"],
                 "action": ("@maya turns from the window. [[P1]] Light rakes across the room." if with_token
                            else "@maya turns from the window. Light rakes across the room."),
                 "performance": [], "dialogue": [], "sound": ""}]}


class Harness:
    """Stub local model + fake hosted endpoint; records what left the server."""

    def __init__(self, redaction=None, hosted_answers=None, inject_answers=None):
        self.redaction = redaction or REDACTED
        self.hosted_answers = list(hosted_answers or [cloud_plan()])
        self.inject_answers = list(inject_answers) if inject_answers is not None else None
        self.sent: list[dict] = []
        self.inject_payloads: list[dict] = []
        self.local_plan_calls = 0

    async def local_json(self, system, user, schema, *, name, **kw):
        if name == "confidential_redact":
            return copy.deepcopy(self.redaction)
        if name == "confidential_audit":
            raise AssertionError("there is no local check after the redaction")
        if name == "confidential_inject":
            payload = json.loads(user)
            self.inject_payloads.append(payload)
            if self.inject_answers is not None:
                ans = self.inject_answers.pop(0)
                if isinstance(ans, Exception):
                    raise ans
                return ans
            vault = {d["token"]: d["detail"] for d in payload["details"]}
            shots = []
            for s in payload["shots"]:
                text = s["action"]
                for tok, detail in vault.items():
                    text = text.replace(tok, detail[0].upper() + detail[1:] + ".")
                if s["idx"] == len(payload["shots"]) - 1 and payload["unplaced"]:
                    text += " " + " ".join(u["detail"] for u in payload["unplaced"])
                shots.append({"idx": s["idx"], "action": text, "sound": s["sound"], "framing": "extreme_close", "startS": 99})
            return {"summary": payload["summary"], "shots": shots}
        if name == "shot_plan":
            self.local_plan_calls += 1
            return cloud_plan(with_token=False)
        raise AssertionError(name)

    async def post(self, url, body, headers, timeout):
        self.sent.append(body)
        ans = self.hosted_answers.pop(0) if self.hosted_answers else cloud_plan()
        if isinstance(ans, Exception):
            raise ans
        return {"choices": [{"message": {"content": json.dumps(ans)}, "finish_reason": "stop"}]}


class ConfidentialTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = (config.DATA_DIR, dict(config.PROVIDERS), confidential.local_json, hosted._post)
        config.DATA_DIR = Path(self.tmp.name)
        config.PROVIDERS["azure"] = ("https://azure.invalid/openai/v1", "test-key")
        settings.update({"llm": {"model": "DeepSeek-V4.1-Flash-1017", "confidential": True}})

    def tearDown(self):
        config.DATA_DIR, providers, confidential.local_json, hosted._post = self._saved
        config.PROVIDERS.clear()
        config.PROVIDERS.update(providers)
        self.tmp.cleanup()

    def run_plan(self, h: Harness):
        confidential.local_json = h.local_json
        hosted._post = h.post
        remote = settings.remote("planner")
        return asyncio.run(confidential.plan(SCENE, LOOK, SUBJECTS, models.DEFAULT_AUDIO, [], "", False, remote))

    def assert_nothing_leaked(self, h: Harness):
        for body in h.sent:
            text = json.dumps(body, ensure_ascii=False)
            for v in REDACTED["vault"]:
                self.assertNotIn(v["original"], text)

    def test_round_trip_and_field_locks(self):
        h = Harness()
        raw, rec = self.run_plan(h)
        self.assertEqual(rec["outcome"], "cloud")
        self.assertEqual(rec["level"], 1)
        self.assertEqual(rec["tokens"], 2)
        self.assertIn("She lowers the towel", raw["shots"][1]["action"])
        self.assertNotIn("[[P", json.dumps(raw))
        self.assertEqual([s["framing"] for s in raw["shots"]], ["wide", "medium"])  # injection cannot reframe
        self.assertEqual([s["startS"] for s in raw["shots"]], [0, 5])
        self.assertEqual(len(h.sent), 1)
        self.assert_nothing_leaked(h)
        self.assertIn("[[P1]]: a slow private moment", rec["sent"][0]["user"])
        # the local rewrite sees the whole original request, every detail, and all shots, to enrich them
        p = h.inject_payloads[0]
        self.assertEqual(p["scene"], SCENE["prompt"])
        self.assertEqual(p["subjects"][0]["details"], "blonde hair, nude")
        self.assertEqual([(d["token"], d["inShots"]) for d in p["details"]], [("[[P1]]", True), ("[[P2]]", False)])
        self.assertEqual(len(p["shots"]), 2)

    def test_dropped_token_is_placed_locally(self):
        h = Harness(hosted_answers=[cloud_plan(with_token=False)])
        raw, rec = self.run_plan(h)
        # the subject-detail token ([[P2]]) is not a shot action; the brief compiler restores it from the subject
        self.assertEqual([u["detail"] for u in h.inject_payloads[0]["unplaced"]], [SECRET])
        self.assertIn(SECRET, raw["shots"][-1]["action"])
        self.assertTrue(any("left out" in w for w in rec["warnings"]))

    def test_redaction_is_trusted(self):
        # whatever the local model leaves in its redaction is sent as is; there is no word list
        loose = copy.deepcopy(REDACTED)
        loose["prompt"] = "@maya stands by the window in her robe. [[P1]]"
        h = Harness(redaction=loose)
        _, rec = self.run_plan(h)
        self.assertEqual(rec["outcome"], "cloud")
        self.assertIn("in her robe", h.sent[0]["messages"][-1]["content"])

    def test_refusal_ladder_sends_less_each_time(self):
        refusal = hosted.HostedRefusal("HTTP 400: content_filter")
        h = Harness(hosted_answers=[refusal, refusal, cloud_plan()])
        raw, rec = self.run_plan(h)
        self.assertEqual(rec["outcome"], "cloud")
        self.assertEqual(rec["level"], 3)
        self.assertEqual([a["outcome"] for a in rec["attempts"]], ["refused", "refused", "ok"])
        self.assertIn("[[P1]]: a private moment", h.sent[-1]["messages"][-1]["content"])
        self.assert_nothing_leaked(h)

    def test_refusals_everywhere_end_local(self):
        refusal = hosted.HostedRefusal("declined")
        h = Harness(hosted_answers=[refusal] * 10)
        _, rec = self.run_plan(h)
        self.assertEqual(rec["outcome"], "local")
        models_tried = {a["model"] for a in rec["attempts"]}
        self.assertGreater(len(models_tried), 1)  # the other Azure models were tried at level 3
        self.assertTrue(all(a["level"] == 3 for a in rec["attempts"][3:]))
        self.assert_nothing_leaked(h)

    def test_refusal_text_counts_as_refusal(self):
        class Says(Harness):
            async def post(self, url, body, headers, timeout):
                self.sent.append(body)
                if len(self.sent) == 1:
                    return {"choices": [{"message": {"content": "I'm sorry, but I can't help with that."}, "finish_reason": "stop"}]}
                return await super().post(url, body, headers, timeout)
        h = Says(hosted_answers=[cloud_plan()])
        _, rec = self.run_plan(h)
        self.assertEqual([a["outcome"] for a in rec["attempts"]], ["refused", "ok"])

    def test_inject_failure_substitutes_originals(self):
        bad = {"summary": "s", "shots": [{"idx": 1, "action": "still [[P1]] here", "sound": ""}]}
        h = Harness(inject_answers=[bad, bad])
        raw, rec = self.run_plan(h)
        self.assertIn(SECRET, raw["shots"][1]["action"])
        self.assertNotIn("[[P", json.dumps(raw))
        self.assertTrue(any("original words" in w for w in rec["warnings"]))

    def test_guard_blocks_unapproved(self):
        target = settings.remote("planner")
        msgs = [{"role": "user", "content": "plan a walk"}]
        with self.assertRaises(hosted.HostedBlocked):
            asyncio.run(hosted.chat(target, {"messages": msgs}))
        h = Harness(hosted_answers=[{"ok": 1}])
        hosted._post = h.post
        hosted.approve(msgs)
        self.assertEqual(json.loads(asyncio.run(hosted.chat(target, {"messages": msgs}))), {"ok": 1})

    def test_other_features_stay_local(self):
        self.assertIsNone(settings.remote("generate"))
        self.assertIsNone(settings.remote("analysis"))
        self.assertIsNotNone(settings.remote("planner"))
        with self.assertRaises(hosted.HostedBlocked):
            asyncio.run(hosted.gemini_video({"id": "g", "key": "k", "effort": "low"}, "s", [], max_tokens=1, temperature=0))

    def test_recurring_style_reference_passed_in_confidential_plan(self):
        red = copy.deepcopy(REDACTED)
        red["subjects"].append({"handle": "style01", "descriptor": "an evening outfit", "details": "silk straps"})
        subs = [*SUBJECTS, {"handle": "style01", "kind": "style", "descriptor": "an evening outfit", "details": "silk straps"}]
        h = Harness(redaction=red)
        confidential.local_json = h.local_json
        hosted._post = h.post
        remote = settings.remote("planner")
        raw, rec = asyncio.run(confidential.plan(SCENE, LOOK, subs, models.DEFAULT_AUDIO, [], "", False, remote))
        self.assertEqual(rec["outcome"], "cloud")
        sent_user = rec["sent"][0]["user"]
        self.assertIn("Recurring style reference(s) passed across all scenes: @style01", sent_user)
        self.assertIn("change, enhance, shift, or remove", sent_user)
        self.assertIn("Multi-character video replacement & wardrobe matching", h.sent[0]["messages"][0]["content"])
        self.assertEqual(h.inject_payloads[0]["subjects"][-1]["kind"], "style")
        self.assertIn("Recurring style references", confidential.INJECT_SYSTEM)

    def test_single_shot_collapse_on_long_scene_retries(self):
        long_scene = {**SCENE, "durationS": 60.0}
        collapsed = {**cloud_plan(), "shots": [cloud_plan()["shots"][0]]}
        proper = {
            **cloud_plan(),
            "shots": [
                {"startS": i * 8.0, "framing": "medium", "movement": "static", "subjects": ["maya"],
                 "action": ("@maya [[P1]]." if i == 1 else f"@maya beat {i}."),
                 "performance": [], "dialogue": [], "sound": ""}
                for i in range(7)
            ],
        }
        h = Harness(hosted_answers=[collapsed, proper])
        confidential.local_json = h.local_json
        hosted._post = h.post
        remote = settings.remote("planner")
        raw, rec = asyncio.run(confidential.plan(long_scene, LOOK, SUBJECTS, models.DEFAULT_AUDIO, [], "", False, remote))
        self.assertEqual([a["outcome"] for a in rec["attempts"]], ["too_few_shots", "ok"])
        self.assertEqual(len(raw["shots"]), 7)


if __name__ == "__main__":
    unittest.main()
