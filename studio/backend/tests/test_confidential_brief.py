"""Confidential Generate briefs with stubbed models: the local model is a function of the call name,
the hosted endpoint is a fake _post that records every outbound request body."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, confidential_brief, hosted, settings  # noqa: E402

SECRET = "she slips the dress off her shoulders"
LINE = "Take it all off"
SYSTEM = "You write a six-section H3 brief."
ASK = (f"Request: <Subject 1> walks into the bedroom and {SECRET}, then turns to the mirror.\n\n"
       f"Facts you must honour:\n<Subject 1> is a woman in <Picture 1>, with long dark hair.\n\n"
       f'Dialogue:\n- "{LINE}" (English), spoken by <Subject 1>\n')
SPANS = [{"original": SECRET, "kind": "wardrobe", "standIn": "a slow private moment by the bed, about 3 s"},
         {"original": LINE, "kind": "dialogue", "standIn": "a private line is spoken"}]


def brief(with_token=True):
    return ("[Shot 1] <Subject 1> enters the warm bedroom. "
            + ("[[P1]] " if with_token else "")
            + 'She says "[[P2]]" and turns to the mirror.')


class Harness:
    def __init__(self, spans=None, hosted_answers=None, inject_answer=None):
        self.spans = [dict(s) for s in (spans if spans is not None else SPANS)]
        self.hosted_answers = list(hosted_answers or [brief()])
        self.inject_answer = inject_answer
        self.sent: list[dict] = []
        self.span_calls = 0
        self.inject_payloads: list[dict] = []

    async def local_json(self, system, user, schema, *, name, **kw):
        if name == "confidential_brief_spans":
            self.span_calls += 1
            return {"spans": self.spans}
        if name == "confidential_brief_inject":
            payload = json.loads(user)
            self.inject_payloads.append(payload)
            if self.inject_answer is not None:
                return {"brief": self.inject_answer}
            text = payload["brief"]
            for d in payload["details"]:
                text = text.replace(d["token"], d["detail"][0].upper() + d["detail"][1:] + ".")
            for u in payload["unplaced"]:
                text += " " + u["detail"]
            return {"brief": text}
        raise AssertionError(name)

    async def post(self, url, body, headers, timeout):
        self.sent.append(body)
        ans = self.hosted_answers.pop(0) if self.hosted_answers else brief()
        if isinstance(ans, Exception):
            raise ans
        return {"choices": [{"message": {"content": ans}, "finish_reason": "stop"}]}


class ConfidentialBriefTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = (config.DATA_DIR, dict(config.PROVIDERS), confidential_brief.local_json, hosted._post)
        config.DATA_DIR = Path(self.tmp.name)
        config.PROVIDERS["azure"] = ("https://azure.invalid/openai/v1", "test-key")
        settings.update({"llm": {"model": "DeepSeek-V4.1-Flash-1017", "confidential": True}})

    def tearDown(self):
        config.DATA_DIR, providers, confidential_brief.local_json, hosted._post = self._saved
        config.PROVIDERS.clear()
        config.PROVIDERS.update(providers)
        self.tmp.cleanup()

    def run_compose(self, h: Harness):
        confidential_brief.local_json = h.local_json
        hosted._post = h.post
        return asyncio.run(confidential_brief.compose(SYSTEM, ASK))

    def assert_nothing_leaked(self, h: Harness):
        for body in h.sent:
            text = json.dumps(body, ensure_ascii=False)
            self.assertNotIn(SECRET, text)
            self.assertNotIn(LINE, text)

    def test_round_trip(self):
        h = Harness()
        out = self.run_compose(h)
        rec = out["record"]
        self.assertEqual((rec["outcome"], rec["level"], rec["tokens"]), ("cloud", 1, 2))
        self.assertEqual(len(h.sent), 1)
        self.assert_nothing_leaked(h)
        system, user = h.sent[0]["messages"]
        self.assertEqual(system["content"], SYSTEM)  # OpenH3-IR's own compose prompt goes as is
        self.assertIn("walks into the bedroom and [[P1]], then turns", user["content"])
        self.assertIn("<Subject 1> is a woman in <Picture 1>", user["content"])
        self.assertIn("- [[P1]]: a slow private moment", user["content"])
        # the locked line comes back word for word by code; the action is rewritten locally
        self.assertIn(f'"{LINE}"', out["text"])
        self.assertIn("She slips the dress off her shoulders.", out["text"])
        self.assertNotIn("[[P", out["text"])
        self.assertEqual([d["token"] for d in h.inject_payloads[0]["details"]], ["[[P1]]"])
        self.assertEqual(h.inject_payloads[0]["request"], ASK)

    def test_dropped_token_is_placed_locally(self):
        h = Harness(hosted_answers=[brief(with_token=False)])
        out = self.run_compose(h)
        self.assertEqual([u["detail"] for u in h.inject_payloads[0]["unplaced"]], [SECRET])
        self.assertIn(SECRET, out["text"])
        self.assertTrue(any("left out" in w for w in out["record"]["warnings"]))

    def test_leftover_tokens_fall_back_to_the_original_words(self):
        h = Harness(inject_answer="[Shot 1] [[P1]] still here.")
        out = self.run_compose(h)
        self.assertIn(SECRET, out["text"])
        self.assertNotIn("[[P", out["text"])

    def test_span_not_in_the_request_escalates_then_stays_local(self):
        h = Harness(spans=[{"original": "she slips her dress off", "kind": "wardrobe", "standIn": "x"}])
        out = self.run_compose(h)
        self.assertIsNone(out["text"])
        self.assertEqual(h.sent, [])
        self.assertEqual([a["outcome"] for a in out["record"]["attempts"]], ["redact_incomplete", "redact_incomplete"])

    def test_nested_spans_take_the_longer_one(self):
        red = asyncio.run(self._mark([{"original": SECRET, "kind": "wardrobe", "standIn": "a"},
                                      {"original": "the dress", "kind": "wardrobe", "standIn": "b"}]))
        self.assertIn("bedroom and [[P1]], then", red["ask"])
        self.assertEqual([v["original"] for v in red["vault"]], [SECRET])

    async def _mark(self, spans):
        confidential_brief.local_json = Harness(spans=spans).local_json
        return await confidential_brief.mark(ASK, 1)

    def test_refusals_send_less_then_compose_locally(self):
        refusal = hosted.HostedRefusal("content_filter")
        h = Harness(hosted_answers=[refusal] * 20)
        out = self.run_compose(h)
        self.assertIsNone(out["text"])
        self.assert_nothing_leaked(h)
        levels = [(a["level"], a["outcome"]) for a in out["record"]["attempts"]]
        self.assertEqual(levels[:3], [(1, "refused"), (2, "refused"), (3, "refused")])
        self.assertEqual(h.span_calls, 2)  # level 3 reuses level 2's spans with bare stand-ins
        self.assertIn("a private moment", h.sent[2]["messages"][1]["content"])

    def test_off_without_confidential_mode_or_a_hosted_model(self):
        settings.update({"llm": {"confidential": False}})
        self.assertIsNone(confidential_brief.target())
        settings.update({"llm": {"model": "qwen", "confidential": True}})
        h = Harness()
        out = self.run_compose(h)
        self.assertIsNone(out["text"])
        self.assertEqual((h.sent, h.span_calls), ([], 0))


if __name__ == "__main__":
    unittest.main()
