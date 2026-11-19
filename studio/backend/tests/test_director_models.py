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

    def test_content_filter_rejection_withholds_new_images(self):
        import httpx
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        ok = (b"event: response.created\ndata: {}\n\nevent: response.output_item.added\ndata: {}\n\n"
              b"event: response.completed\ndata: {}\n\n")
        bad = (b"event: response.created\ndata: {}\n\nevent: response.failed\ndata: {\"error\": null}\n\n"
               b"event: error\ndata: {\"message\": \"Image processing blocked due to content policy violation.\"}\n\n")
        sent = []

        def upstream(request):
            sent.append(request.content)
            data = bad if b"BAD" in request.content else ok

            async def stream():
                for part in data.split(b"\n\n"):
                    yield part + b"\n\n"
            return httpx.Response(200, content=stream(), headers={"content-type": "text/event-stream"})

        real = httpx.AsyncClient
        app = FastAPI()
        app.include_router(director_llm.router)

        async def describe(url):
            return "[withheld: a goat]"

        def turn(images):
            content = [{"type": "input_text", "text": "look"}] + [
                {"type": "input_image", "image_url": f"data:image/jpeg;base64,{i}"} for i in images]
            body = {"model": "gpt-6.1-sol", "stream": True, "input": [{"role": "user", "content": content}]}
            return TestClient(app).post("/api/director-llm/v1/responses", json=body).content

        with patch.object(director_llm, "_local", lambda r: None), patch.object(director_llm, "_describe", describe), \
                patch.object(director_llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(upstream), **kw)), \
                patch.dict(director_llm._WITHHELD, clear=True), patch.object(director_llm, "_PASSED", set()), \
                patch.object(director_llm, "_save_filter", lambda: None):
            self.assertIn(b"response.completed", turn(["GOOD"]))
            # rejected every time: resent as is RESENDS times, then sent without BAD
            self.assertIn(b"response.completed", turn(["GOOD", "BAD"]))
            n = 2 + director_llm.RESENDS + 1
            self.assertEqual(len(sent), n)
            self.assertIn(b"GOOD", sent[-1])
            self.assertNotIn(b"BAD", sent[-1])
            self.assertIn(b"withheld: a goat", sent[-1])
            self.assertIn(b"response.completed", turn(["GOOD", "BAD", "NEW"]))  # later turns skip BAD up front
            self.assertEqual(len(sent), n + 1)
            self.assertNotIn(b"BAD", sent[-1])
            director_llm._PASSED.clear()   # after a restart without memory: only the newest images are withheld
            director_llm._WITHHELD.clear()
            self.assertIn(b"response.completed", turn(["OLD1", "OLD2"]))
            director_llm._PASSED.clear()
            body = {"role": "user", "content": [{"type": "input_image", "image_url": "data:image/jpeg;base64,BAD"}]}
            self.assertEqual(director_llm._suspects([{"x": [{"type": "input_image", "image_url": "data:,OLD1"}]}, body], False),
                             ["data:image/jpeg;base64,BAD"])

    def test_rate_limit_is_waited_out(self):
        import httpx
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        calls, waits = [], []

        def upstream(request):
            calls.append(1)
            data = (b'event: response.created\ndata: {"content_filters": null}\n\nevent: response.failed\ndata: {}\n\n'
                    b'event: error\ndata: {"message": "exceeded token rate limit. Please retry after 7 seconds."}\n\n'
                    if len(calls) < 3 else b"event: response.output_item.added\ndata: {}\n\nevent: response.completed\ndata: {}\n\n")

            async def stream():
                for part in data.split(b"\n\n"):
                    yield part + b"\n\n"
            return httpx.Response(200, content=stream(), headers={"content-type": "text/event-stream"})

        async def sleep(s):
            waits.append(s)
        real = httpx.AsyncClient
        app = FastAPI()
        app.include_router(director_llm.router)
        with patch.object(director_llm, "_local", lambda r: None), patch.object(director_llm.asyncio, "sleep", sleep), \
                patch.object(director_llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(upstream), **kw)), \
                patch.object(director_llm, "_save_filter", lambda: None):
            out = TestClient(app).post("/api/director-llm/v1/responses", json={
                "model": "gpt-6.1-sol", "stream": True, "input": [{"role": "user", "content": "hi"}]}).content
        self.assertIn(b"response.completed", out)
        self.assertEqual(waits, [7.0, 7.0])

    def test_only_filter_failures_count_as_filtered(self):
        created = b'event: response.created\ndata: {"response": {"content_filters": null, "error": null}}\n\n'
        failed = b'event: response.failed\ndata: {}\n\nevent: error\ndata: {"message": "%s"}\n\n'
        self.assertTrue(director_llm._filtered(created + failed % b"Image processing blocked due to content policy violation."))
        self.assertFalse(director_llm._filtered(created + failed % b"Exceeded maximum number of images (50) allowed in the request."))
        self.assertFalse(director_llm._filtered(created + failed % b"exceeded token rate limit"))

    def test_old_images_dropped_in_steps_under_the_limit(self):
        def thread(n):
            return [{"type": "function_call_output", "call_id": f"c{i}",
                     "output": [{"type": "input_image", "image_url": f"data:image/jpeg;base64,{i}"}]} for i in range(n)]
        self.assertEqual(director_llm._cap_images(thread(45)), thread(45))
        for n, kept in ((46, 26), (60, 40), (65, 25)):
            urls = director_llm._image_urls(director_llm._cap_images(thread(n)))
            self.assertEqual(len(urls), kept, n)
            self.assertEqual(urls[-1], f"data:image/jpeg;base64,{n - 1}")
        # between steps the omitted prefix does not change
        a, b = director_llm._cap_images(thread(50)), director_llm._cap_images(thread(55))
        self.assertEqual(a, b[:50])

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
