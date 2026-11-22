"""Director model choice: one Codex provider for every model, per-model request clean-up in the
pass-through, the ChatGPT plan upstream and its Azure fallback, tolerant parsing of final answers, and
switching model between turns."""
import asyncio
import json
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


GPT = "gpt-6.1-sol"
AZURE = "https://azure.test/openai/v1"


def sse(*events: tuple[str, dict]) -> bytes:
    return b"".join(f"event: {e}\ndata: {json.dumps(d)}\n\n".encode() for e, d in events)


OK_STREAM = sse(("response.created", {}), ("response.output_item.added", {}), ("response.completed", {}))
LIMIT = {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit", "param": None}}


class PlanTest(unittest.TestCase):
    """The ChatGPT plan route: request rules, reasoning ownership, and failing the turn (no fallback)."""

    def setUp(self):
        import httpx
        from fastapi import FastAPI
        self.sent, self.paused, self.notices, self.replies = [], [], [], {}
        real = httpx.AsyncClient

        def upstream(request):
            self.sent.append(request)
            reply = self.replies[request.url.host]
            status, data = reply(request) if callable(reply) else reply

            async def stream():
                for part in data.split(b"\n\n"):
                    if part:
                        yield part + b"\n\n"
            return httpx.Response(status, content=stream(), headers={"content-type": "text/event-stream"})

        async def token(force_refresh=False):
            self.tokens.append(force_refresh)
            return "TOK2" if force_refresh else "TOK"
        self.tokens = []
        runner = type("R", (), {"plan_failed": lambda s, rid, message: self.notices.append((rid, message))})()
        self.ready = True
        self.patches = [
            patch.object(director_llm, "_local", lambda r: None),
            patch.object(director_llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(upstream), **kw)),
            patch.object(director_llm.config, "AZURE_OPENAI_BASE_URL", AZURE),
            patch.object(director_llm.chatgpt_auth, "access_token", token),
            patch.object(director_llm.chatgpt_auth, "plan_ready", lambda: self.ready and not self.paused),
            patch.object(director_llm.chatgpt_auth, "pause", lambda reason, code="": self.paused.append(code)),
            patch.object(director_llm.chatgpt_auth, "status", lambda: {"paused": {"reason": "limit", "code": "x"},
                                                                       "needsSignIn": None}),
            patch.object(director_llm.agent_runner, "_runner", runner),
            patch.object(director_llm, "PLAN_BACKOFF_S", (0.0, 0.0)),
            patch.object(director_llm, "_save_filter", lambda: None),
            patch.object(director_llm, "_save_plan_reasoning", lambda: None),
            patch.dict(director_llm._PLAN_REASONING, clear=True),
        ]
        for p in self.patches:
            p.start()
        self.app = FastAPI()
        self.app.include_router(director_llm.router)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def post(self, route="chatgpt", model=GPT, **extra):
        from fastapi.testclient import TestClient
        body = {"model": model, "stream": True, "input": [{"role": "user", "content": "hi"}], **extra}
        headers = {"x-director-run": "ar_1", **({"x-director-route": route} if route else {})}
        return TestClient(self.app).post("/api/director-llm/v1/responses", json=body, headers=headers)

    def hosts(self):
        return [r.url.host for r in self.sent]

    def assert_turn_fails(self, r, status, reason):
        self.assertEqual(r.status_code, status)
        message = r.json()["error"]["message"]
        self.assertIn(reason, message)
        self.assertIn("Switch the run's route to Azure", message)
        self.assertEqual(self.notices, [("ar_1", message)])
        self.assertNotIn("azure.test", self.hosts())   # no fallback

    def test_routes(self):
        self.replies = {"azure.test": (200, OK_STREAM), "api.openai.com": (200, OK_STREAM)}
        for route, host in ((None, "azure.test"), ("azure", "azure.test"), ("chatgpt", "api.openai.com")):
            self.sent.clear()
            self.assertIn(b"response.completed", self.post(route=route).content)
            self.assertEqual(self.hosts(), [host], route)
        self.assertEqual(self.post(route="chatgpt", model="Kimi-K3.1-Pro").status_code, 400)
        self.assertEqual(director_llm.prepare({"model": "Kimi-K3.1-Pro"}, "azure")[0], "azure_compat")

    def test_request_rules(self):
        body = {"model": GPT, "stream": False, "store": True, "temperature": 0.3, "max_output_tokens": 900,
                "metadata": {"a": 1}, "previous_response_id": "resp_1", "user": "u", "truncation": "auto",
                "reasoning": {"effort": "medium"}, "instructions": "be brief", "prompt_cache_key": "k",
                "tools": [{"type": "function", "name": "exec_command"}, {"type": "tool_search"}],
                "input": [{"type": "message", "role": "system", "content": "sys"}, *[dict(i) for i in HISTORY]]}
        up, out = director_llm.prepare(body, "chatgpt")
        self.assertEqual(up, "chatgpt")
        self.assertEqual(out["model"], "gpt-6.1-sol")
        self.assertIs(out["store"], False)
        self.assertIs(out["stream"], True)
        for k in ("temperature", "max_output_tokens", "metadata", "previous_response_id", "user", "truncation"):
            self.assertNotIn(k, out)
        self.assertEqual((out["reasoning"], out["instructions"], out["prompt_cache_key"]), ({"effort": "medium"}, "be brief", "k"))
        self.assertEqual(out["tools"], [{"type": "function", "name": "exec_command"}])
        self.assertEqual(out["input"][0]["role"], "developer")
        self.assertEqual(body["input"][0]["role"], "system")   # the original request is left as it was
        self.assertEqual(out["input"][1]["content"][1]["type"], "input_image")
        # rs_1 was written by GPT on Azure: the plan cannot read it
        self.assertFalse([i for i in out["input"] if i["type"] == "reasoning"])

    def test_reasoning_goes_back_to_the_upstream_that_wrote_it(self):
        director_llm._PLAN_REASONING[director_llm._sha("gAAA")] = 1.0
        _, plan = director_llm.prepare({"model": GPT, "input": [dict(i) for i in HISTORY]}, "chatgpt")
        _, azure = director_llm.prepare({"model": GPT, "input": [dict(i) for i in HISTORY]}, "azure")
        self.assertEqual([i["id"] for i in plan["input"] if i["type"] == "reasoning"], ["rs_1"])
        self.assertFalse([i for i in azure["input"] if i["type"] == "reasoning"])

    def test_plan_stream_passes_through_and_its_reasoning_is_remembered(self):
        stream = sse(("response.created", {}), ("response.output_item.added", {"item": {"type": "reasoning"}}),
                     ("response.output_item.done", {"item": {"type": "reasoning", "id": "rs_9", "encrypted_content": "ENC9"}}),
                     ("response.completed", {}))
        self.replies = {"api.openai.com": (200, stream)}
        out = self.post().content
        self.assertIn(b"response.completed", out)
        self.assertIn(b"ENC9", out)
        [sent] = self.sent
        self.assertEqual(str(sent.url), "https://api.openai.com/v1/responses")
        self.assertEqual(sent.headers["authorization"], "Bearer TOK")
        self.assertEqual(json.loads(sent.content)["model"], "gpt-6.1-sol")
        self.assertEqual(director_llm._reasoning_owner("ENC9"), "chatgpt")
        self.assertFalse(self.notices or self.paused)

    def test_usage_limit_fails_the_turn_and_pauses(self):
        self.replies = {"api.openai.com": (429, json.dumps(LIMIT).encode()), "azure.test": (200, OK_STREAM)}
        self.assert_turn_fails(self.post(), 429, "ChatGPT plan usage limit reached")
        self.assertEqual(self.paused, ["subscription_sharing_usage_limit_exceeded"])
        # paused: the plan is not asked again (Codex retries fail at once)
        self.sent.clear()
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.hosts(), [])

    def test_failure_in_the_stream_head_fails_the_turn(self):
        failed = sse(("response.created", {}), ("response.failed", {"response": {"error": LIMIT["error"]}}))
        self.replies = {"api.openai.com": (200, failed), "azure.test": (200, OK_STREAM)}
        self.assert_turn_fails(self.post(), 429, "ChatGPT plan usage limit reached")
        self.assertEqual(self.paused, ["subscription_sharing_usage_limit_exceeded"])

    def test_rejected_token_is_refreshed_once(self):
        calls = []

        def plan(request):
            calls.append(request.headers["authorization"])
            return (401, b'{"detail": "expired"}') if len(calls) == 1 else (200, OK_STREAM)
        self.replies = {"api.openai.com": plan}
        self.assertIn(b"response.completed", self.post().content)
        self.assertEqual(calls, ["Bearer TOK", "Bearer TOK2"])
        self.assertEqual(self.tokens, [False, True])

    def test_unsupported_field_fails_without_pausing(self):
        bad = {"error": {"code": "subscription_sharing_unsupported_capability", "param": "client_metadata"}}
        self.replies = {"api.openai.com": (400, json.dumps(bad).encode()), "azure.test": (200, OK_STREAM)}
        with self.assertLogs("studio.director_llm", "ERROR") as logs:
            r = self.post()
        self.assertIn("client_metadata", logs.output[0])
        self.assert_turn_fails(r, 400, "the ChatGPT plan does not support client_metadata")
        self.assertFalse(self.paused)

    def test_temporary_unavailability_is_retried_then_fails(self):
        busy = {"error": {"code": "subscription_sharing_usage_unavailable"}}
        self.replies = {"api.openai.com": (503, json.dumps(busy).encode()), "azure.test": (200, OK_STREAM)}
        self.assert_turn_fails(self.post(), 503, "subscription_sharing_usage_unavailable")
        self.assertEqual(self.hosts(), ["api.openai.com"] * 3)
        self.assertFalse(self.paused)

    def test_limit_after_output_started_tells_the_run(self):
        cut = sse(("response.created", {}), ("response.output_item.added", {}),
                  ("response.failed", {"response": {"error": LIMIT["error"]}}))
        self.replies = {"api.openai.com": (200, cut)}
        out = self.post().content
        self.assertIn(b"response.failed", out)   # the turn fails as it streamed
        self.assertEqual(self.paused, ["subscription_sharing_usage_limit_exceeded"])
        [(rid, message)] = self.notices
        self.assertIn("ChatGPT plan usage limit reached during a reply", message)

    def test_unusable_plan_fails_without_asking_it(self):
        self.ready = False
        self.replies = {"azure.test": (200, OK_STREAM)}
        self.assert_turn_fails(self.post(), 403, "limit")
        self.assertEqual(self.hosts(), [])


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

        async def fake_spawn(run, prompt, resume, said=None):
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

    SIGNED_OUT = {"signedIn": False, "needsSignIn": None, "planUsage": False, "paused": None}
    READY = {"signedIn": True, "needsSignIn": None, "planUsage": True, "paused": None}

    def test_plan_route_needs_a_usable_plan(self):
        with patch.object(director_profile, "install", lambda *a: None), \
                patch.object(director_profile.chatgpt_auth, "status", lambda: self.SIGNED_OUT):
            with self.assertRaises(HTTPException) as e:
                asyncio.run(self.runner.start(self.pid, "goal", model=GPT, route="chatgpt"))
            self.assertIn("sign in with ChatGPT", e.exception.detail)
            gpt = next(m for m in director_profile.available_models() if m["id"] == GPT)
            self.assertTrue(gpt["available"])
            self.assertEqual([(r["id"], r["available"]) for r in gpt["routes"]], [("azure", True), ("chatgpt", False)])
            with self.assertRaises(HTTPException):
                asyncio.run(self.runner.start(self.pid, "goal", model="Kimi-K3.1-Pro", route="chatgpt"))
        with patch.object(director_profile, "install", lambda *a: None), \
                patch.object(director_profile.chatgpt_auth, "status", lambda: self.READY):
            run = asyncio.run(self.runner.start(self.pid, "goal", model=GPT, route="chatgpt"))
        self.assertEqual((run["model"], run["route"]), (GPT, "chatgpt"))
        cmd = self.runner.command(run, "go", resume=False)
        self.assertIn(f'model_providers.studio_llm.http_headers.x-director-run="{run["id"]}"', cmd)
        self.assertIn('model_providers.studio_llm.http_headers.x-director-route="chatgpt"', cmd)
        self.assertEqual(cmd[cmd.index("-m") + 1], GPT)

    def test_default_route_is_azure(self):
        with patch.object(director_profile, "install", lambda *a: None):
            run = asyncio.run(self.runner.start(self.pid, "goal", model=GPT))
        self.assertEqual(run["route"], "azure")
        self.assertIn('model_providers.studio_llm.http_headers.x-director-route="azure"',
                      self.runner.command(run, "go", resume=False))

    def plan_run(self):
        run, _ = self.runs.create(self.pid, "goal")
        return self.runs.update(run["id"], status="running", threadId="th", model=GPT, route="chatgpt",
                                provider="studio_llm", turns=1)

    def test_switch_route_between_turns(self):
        run = self.plan_run()
        self.runs.update(run["id"], status="error")
        asyncio.run(self.runner.message(run["id"], "go on", route="azure"))
        self.assertEqual(self.runs.get(run["id"])["route"], "azure")
        with patch.object(director_profile.chatgpt_auth, "status", lambda: {**self.READY, "paused": {"reason": "limit"}}):
            self.runs.update(run["id"], status="error")
            with self.assertRaises(HTTPException) as e:
                asyncio.run(self.runner.message(run["id"], "go on", route="chatgpt"))
            self.assertIn("paused", e.exception.detail)
        # a model without the plan route takes its own
        self.runs.update(run["id"], status="error", route="chatgpt")
        asyncio.run(self.runner.message(run["id"], "go on", model="Kimi-K3.1-Pro"))
        self.assertEqual((self.runs.get(run["id"])["model"], self.runs.get(run["id"])["route"]), ("Kimi-K3.1-Pro", "azure"))

    def test_plan_failure_stops_the_run_with_its_message(self):
        run = self.plan_run()
        emitted = []
        self.runner.emit = lambda r, ev: emitted.append(ev)
        message = "The ChatGPT plan stopped this turn: ChatGPT plan usage limit reached. Switch the run's route to Azure..."
        self.runner.plan_failed(run["id"], message)
        self.runner.plan_failed(run["id"], message)
        self.assertEqual([e["kind"] for e in emitted], ["notice"])
        self.runner._finish(run["id"], 1, ["ERROR: unexpected status 429"])
        r = self.runs.get(run["id"])
        self.assertEqual((r["status"], r["result"]["summary"]), ("error", message))
        self.assertEqual((r["model"], r["route"]), (GPT, "chatgpt"))   # strict: nothing switches by itself
        self.assertEqual(self.spawned, [])

    def test_legacy_runs_cannot_switch(self):
        run, _ = self.runs.create(self.pid, "old goal")
        self.runs.update(run["id"], status="resolved", threadId="th", model="gpt-6.1-sol")
        with self.assertRaises(HTTPException):
            asyncio.run(self.runner.message(run["id"], "go on", model="Kimi-K3.1-Pro"))
        asyncio.run(self.runner.message(run["id"], "go on"))  # same model is fine


if __name__ == "__main__":
    unittest.main()
