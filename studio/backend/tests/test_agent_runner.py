"""Director runner logic without launching Codex: event compaction, how a turn's result becomes the
run status, approvals granted by answers, recovery after a restart, one active run per project."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

from app import agent_runner, agent_scope, director_profile  # noqa: E402
from app.cine.service import CineService  # noqa: E402
from app.db import Database  # noqa: E402


class Bus:
    def __init__(self):
        self.sent = []

    def publish(self, m):
        self.sent.append(m)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ws = patch.object(director_profile, "WORKSPACES", root / "ws")
        self.ws.start()
        db = Database(root / "t.db")
        jobs = type("J", (), {"jobs": {}, "listeners": []})()
        self.svc = CineService(db, jobs, Bus(), lambda u: u)
        self.pid = self.svc.create_project("P")["project"]["id"]
        self.bus = Bus()
        self.runs = agent_scope.Runs(db)
        self.runner = agent_runner.Runner(self.runs, self.svc, jobs, self.bus)
        self.spawned = []

        async def fake_spawn(run, prompt, resume, said=None):
            self.spawned.append((run["id"], prompt, resume, said))
            run.update(status="running")
            self.runs.save(run)
        self.runner._spawn = fake_spawn

    def tearDown(self):
        self.ws.stop()
        self.tmp.cleanup()

    def test_compact_event_drops_image_data_and_links_run_files(self):
        run, _ = self.runs.create(self.pid, "g")
        frame = agent_scope.run_dir(run) / "frames" / "j_1_sheet8.jpg"
        ev = {"type": "item.completed", "item": {"type": "mcp_tool_call", "tool": "contact_sheet", "status": "completed",
              "arguments": {"take_id": "j_1"}, "result": {"content": [
                  {"type": "image", "data": "A" * 100000, "mimeType": "image/jpeg"},
                  {"type": "text", "text": f"Contact sheet (saved at {frame})"}]}}}
        out = agent_runner.compact_event(ev, run)
        self.assertNotIn("A" * 100, json.dumps(out))
        self.assertEqual(out["images"][0]["url"], f"/api/studio/director/runs/{run['id']}/files/frames/j_1_sheet8.jpg")
        self.assertIsNone(agent_runner.compact_event({"type": "turn.started"}, run))

    def test_finish_maps_result_and_question(self):
        run, _ = self.runs.create(self.pid, "g")
        final = agent_scope.run_dir(run) / "final.json"
        final.write_text(json.dumps({"status": "resolved", "summary": "done", "changes": [], "open_issues": [],
                                     "question": ""}))
        self.runner._finish(run["id"], 0, [])
        self.assertEqual(self.runs.get(run["id"])["status"], "resolved")
        # a question posted through ask_user wins over whatever the final JSON says
        self.runs.update(run["id"], question={"question": "Approve?", "confirm": "master"})
        self.runner._finish(run["id"], 0, [])
        self.assertEqual(self.runs.get(run["id"])["status"], "needs_user")
        final.unlink()
        self.runs.update(run["id"], question=None)
        self.runner._finish(run["id"], 1, ["Error: model refused"])
        r = self.runs.get(run["id"])
        self.assertEqual(r["status"], "error")
        self.assertIn("model refused", r["result"]["summary"])

    def test_answer_grants_or_withholds_the_confirmation(self):
        run, _ = self.runs.create(self.pid, "g")
        self.runs.update(run["id"], status="needs_user", threadId="th",
                         question={"question": "Master it?", "confirm": "master"})
        asyncio.run(self.runner.answer(run["id"], "yes", True))
        self.assertIn("master", self.runs.get(run["id"])["approvals"])
        self.assertIn("approved `master`", self.spawned[-1][1])
        self.assertTrue(self.spawned[-1][2])
        self.assertEqual(self.spawned[-1][3], "yes")
        self.runs.update(run["id"], status="needs_user", question={"question": "Delete?", "confirm": "delete_scene:sc_1"})
        asyncio.run(self.runner.answer(run["id"], "", False))
        self.assertNotIn("delete_scene:sc_1", self.runs.get(run["id"])["approvals"])
        self.assertIn("declined", self.spawned[-1][1])
        self.assertEqual(self.spawned[-1][3], "Declined")

    def test_exit_reason_says_why(self):
        self.assertIn("code 1", agent_runner.exit_reason(1, []))
        self.assertIn("model refused", agent_runner.exit_reason(1, ["noise", "Error: model refused"]))
        self.assertIn("credentials", agent_runner.exit_reason(1, ["ERROR: 401 Unauthorized"]))
        self.assertEqual(agent_runner.exit_reason(1, ["x"], "stream broke"), "stream broke")

    def test_one_active_run_per_project_and_recovery(self):
        with patch.object(director_profile, "install", lambda *a: None):
            asyncio.run(self.runner.start(self.pid, "first goal"))
            with self.assertRaises(HTTPException) as cm:
                asyncio.run(self.runner.start(self.pid, "second goal"))
        self.assertEqual(cm.exception.status_code, 409)
        self.assertTrue((director_profile.WORKSPACES / self.pid / "AGENTS.md").exists())
        self.assertIn("Run:", (director_profile.WORKSPACES / self.pid / "PROJECT.md").read_text())
        self.runner.recover()
        self.assertEqual(self.runs.of_project(self.pid)[0]["status"], "error")


if __name__ == "__main__":
    unittest.main()
