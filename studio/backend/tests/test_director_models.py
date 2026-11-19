"""Director model choice: one Codex provider for every model, per-model request clean-up in the
pass-through, tolerant parsing of final answers, and switching model between turns."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

from app import agent_runner, agent_scope, director_llm, director_profile  # noqa: E402
from app.cine.service import CineService  # noqa: E402
from app.db import Database  # noqa: E402

HISTORY = [
    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "look"},
                                                     {"type": "input_image", "image_url": "data:image/jpeg;base64,xx"}]},
    {"type": "reasoning", "id": "rs_1", "encrypted_content": "gAAA", "summary": []},
    {"type": "reasoning", "id": "rs_2", "summary": [{"type": "summary_text", "text": "kimi thoughts"}]},
    {"type": "function_call_output", "call_id": "c1", "output": "ok"},
]


class PrepareTest(unittest.TestCase):
    def body(self, model):
        return {"model": model, "input": [dict(i) for i in HISTORY], "reasoning": {"effort": "medium"},
                "text": {"verbosity": "low", "format": {"type": "json_schema", "name": "final", "schema": {}}},
                "stream": True}

    def test_gpt_keeps_everything_but_foreign_reasoning(self):
        up, out = director_llm.prepare(self.body("gpt-6.1-sol"))
        self.assertEqual(up, "azure")
        self.assertEqual(out["reasoning"], {"effort": "medium"})
        self.assertEqual([i.get("id") for i in out["input"] if i["type"] == "reasoning"], ["rs_1"])
        self.assertEqual(out["input"][0]["content"][1]["type"], "input_image")

    def test_text_only_models_lose_rejected_fields_and_images(self):
        up, out = director_llm.prepare(self.body("Kimi-K3.1-Pro"))
        self.assertEqual(up, "azure_compat")
        self.assertNotIn("reasoning", out)
        self.assertEqual(out["text"], {"format": {"type": "json_schema", "name": "final", "schema": {}}})
        self.assertFalse([i for i in out["input"] if i["type"] == "reasoning"])
        self.assertEqual(out["input"][0]["content"][1]["type"], "input_text")

    def test_local_model_goes_to_vllm(self):
        up, _ = director_llm.prepare(self.body(director_profile.LOCAL_MODEL))
        self.assertEqual(up, "local")
        with self.assertRaises(HTTPException):
            director_llm.prepare(self.body("gpt-9"))

    def test_overrides_use_the_shared_provider(self):
        flags = director_profile.model_overrides("DeepSeek-V4.1-Flash-1017")
        self.assertIn('model_provider="studio_llm"', flags)
        self.assertNotIn("model_reasoning_effort", " ".join(flags))
        self.assertIn('model_reasoning_effort="medium"', director_profile.model_overrides("gpt-6.1-sol"))


class FinalTest(unittest.TestCase):
    def test_parse_final(self):
        self.assertEqual(agent_runner.parse_final('{"status":"resolved","summary":"x"}', {})["status"], "resolved")
        self.assertEqual(agent_runner.parse_final('Done.\n{"status":"blocked","summary":"y"}', {})["status"], "blocked")
        self.assertEqual(agent_runner.parse_final("plain", {"reviews": [{"passed": True}]})["status"], "resolved")
        self.assertEqual(agent_runner.parse_final("plain", {})["status"], "needs_user")
        self.assertIsNone(agent_runner.parse_final("  ", {}))


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = patch.object(director_profile, "WORKSPACES", Path(self.tmp.name) / "ws")
        self.ws.start()
        db = Database(Path(self.tmp.name) / "t.db")
        jobs = type("J", (), {"jobs": {}, "listeners": []})()
        svc = CineService(db, jobs, type("B", (), {"publish": lambda s, m: None})(), lambda u: u)
        self.pid = svc.create_project("P")["project"]["id"]
        self.runs = agent_scope.Runs(db)
        self.runner = agent_runner.Runner(self.runs, svc, jobs, type("B", (), {"publish": lambda s, m: None})())
        self.spawned = []

        async def fake_spawn(run, prompt, resume):
            self.spawned.append((run.get("model"), prompt))
            run["status"] = "running"
            self.runs.save(run)
        self.runner._spawn = fake_spawn

    def tearDown(self):
        self.ws.stop()
        self.tmp.cleanup()

    def test_switch_model_between_turns(self):
        with patch.object(director_profile, "install", lambda *a: None):
            run = asyncio.run(self.runner.start(self.pid, "goal", model="Kimi-K3.1-Pro"))
        self.assertEqual(run["provider"], "studio_llm")
        self.assertIn("You read text only", self.spawned[-1][1])
        self.runs.update(run["id"], status="stopped", threadId="th")
        asyncio.run(self.runner.message(run["id"], "go on", model="gpt-6.1-sol"))
        self.assertEqual(self.runs.get(run["id"])["model"], "gpt-6.1-sol")
        with self.assertRaises(HTTPException):
            asyncio.run(self.runner.start(self.pid, "another", model="nope"))

    def test_legacy_runs_cannot_switch(self):
        run, _ = self.runs.create(self.pid, "old goal")
        self.runs.update(run["id"], status="resolved", threadId="th", model="gpt-6.1-sol")
        with self.assertRaises(HTTPException):
            asyncio.run(self.runner.message(run["id"], "go on", model="Kimi-K3.1-Pro"))
        asyncio.run(self.runner.message(run["id"], "go on"))  # same model is fine


if __name__ == "__main__":
    unittest.main()
