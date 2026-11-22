"""Director isolation at the API: a run token reaches only its own project, only allowlisted routes,
renders only within policy and budget, destructive actions only with the user's confirmation."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import agent_scope  # noqa: E402
from app.cine import routes as cine_routes  # noqa: E402
from app.cine.service import CineService  # noqa: E402
from app.db import Database  # noqa: E402

SHOT = {"idx": 0, "startS": 0.0, "framing": "medium", "movement": "static", "subjects": [],
        "action": "A tray rests in the freezer.", "performance": [], "dialogue": [], "sound": ""}


class FakeJobs:
    def __init__(self):
        self.jobs = {}
        self.listeners = []

    def to_api(self, job):
        return {"id": job.id, "status": job.status}

    def enqueue(self, job):
        self.jobs[job.id] = job

    def queue_position(self, job):
        return 0


def make_app(tmp: Path):
    db = Database(tmp / "t.db")
    jobs = FakeJobs()
    svc = CineService(db, jobs, type("Bus", (), {"publish": lambda self, m: None})(), lambda u: u)
    cine_routes.bind(svc)
    runs = agent_scope.Runs(db)
    agent_scope.bind(runs, svc, jobs)
    app = FastAPI()
    app.include_router(cine_routes.router)
    app.middleware("http")(agent_scope.middleware)

    @app.post("/api/generate")
    async def generate():
        return {"ok": True}
    return app, svc, runs, jobs


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.audit = patch.object(agent_scope, "AUDIT_LOG", tmp / "audit.log")
        self.audit.start()
        self.app, self.svc, self.runs, self.jobs = make_app(tmp)
        self.client = TestClient(self.app)
        self.pid = self.svc.create_project("Mine")["project"]["id"]
        self.other = self.svc.create_project("Other")["project"]["id"]
        sc = self.svc.create_scene(self.pid, {"title": "S", "durationS": 6, "shots": [SHOT]})
        self.sid = sc["id"]
        self.other_sid = self.svc.create_scene(self.other, {"title": "O", "durationS": 6})["id"]
        self.svc.compile(self.sid)
        self.run, token = self.runs.create(self.pid, "fix it")
        self.runs.update(self.run["id"], status="running")
        self.h = {"X-Agent-Token": token}

    def tearDown(self):
        self.audit.stop()
        self.tmp.cleanup()

    def test_own_project_only(self):
        self.assertEqual(self.client.get(f"/api/studio/projects/{self.pid}", headers=self.h).status_code, 200)
        self.assertEqual(self.client.get(f"/api/studio/projects/{self.other}", headers=self.h).status_code, 403)
        r = self.client.patch(f"/api/studio/scenes/{self.other_sid}", json={"title": "x"}, headers=self.h)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.svc.store.scene(self.other_sid)["title"], "O")

    def test_routes_outside_allowlist_refused(self):
        for method, path in (("DELETE", f"/api/studio/projects/{self.pid}"), ("POST", f"/api/studio/projects/{self.pid}/clone"),
                             ("POST", "/api/generate"), ("PATCH", "/api/settings"), ("POST", "/api/studio/projects")):
            self.assertEqual(self.client.request(method, path, json={}, headers=self.h).status_code, 403, path)
        # without a token the UI is untouched
        self.assertEqual(self.client.post("/api/generate").status_code, 200)

    def test_reference_study_routes_allowed(self):
        for method, path in (("GET", "/api/studio/frames/assets/u_1/shots"), ("GET", "/api/studio/assets/u_1/transcript"),
                             ("POST", "/api/studio/assets/u_1/review-video")):
            self.assertIsNotNone(agent_scope.match(method, path), path)
        self.assertIsNone(agent_scope.match("DELETE", "/api/studio/assets/u_1/transcript"))

    def test_body_reaches_route_after_gate(self):
        r = self.client.patch(f"/api/studio/scenes/{self.sid}", json={"title": "Renamed"}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.svc.store.scene(self.sid)["title"], "Renamed")
        self.assertIn("Renamed", (Path(self.tmp.name) / "audit.log").read_text())

    def test_render_policy_and_confirmation(self):
        r = self.client.post(f"/api/studio/scenes/{self.sid}/render", json={}, headers=self.h)
        self.assertEqual(r.status_code, 428)
        self.assertIn(r.json()["detail"]["confirm"], ("takes:2", "full_quality"))
        self.client.patch(f"/api/studio/scenes/{self.sid}", headers=self.h, json={
            "configOverrides": {"takes": 1, "output": {"tier": "draft"}, "sampling": {"quality": "fast"}}})
        r = self.client.post(f"/api/studio/scenes/{self.sid}/render", json={}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.text)
        run = self.runs.get(self.run["id"])
        self.assertEqual(run["used"]["renders"], 1)
        self.assertTrue(run["takes"])
        r = self.client.post(f"/api/studio/scenes/{self.sid}/render", json={"takes": 3}, headers=self.h)
        self.assertEqual(r.json()["detail"]["confirm"], "takes:3")

    def test_budget_exhausted(self):
        self.runs.update(self.run["id"], used={"gpuS": 0, "renders": self.run["budgets"]["renders"], "iterations": 0})
        self.client.patch(f"/api/studio/scenes/{self.sid}", headers=self.h, json={
            "configOverrides": {"takes": 1, "output": {"tier": "draft"}, "sampling": {"quality": "fast"}}})
        r = self.client.post(f"/api/studio/scenes/{self.sid}/render", json={}, headers=self.h)
        self.assertEqual(r.status_code, 429)

    def test_destructive_needs_confirmation(self):
        r = self.client.delete(f"/api/studio/scenes/{self.sid}", headers=self.h)
        self.assertEqual(r.status_code, 428)
        self.assertEqual(r.json()["detail"]["confirm"], f"delete_scene:{self.sid}")
        self.runs.update(self.run["id"], approvals=[f"delete_scene:{self.sid}"])
        self.assertEqual(self.client.delete(f"/api/studio/scenes/{self.sid}", headers=self.h).status_code, 200)

    def test_inactive_run_refused(self):
        self.runs.update(self.run["id"], status="stopped")
        self.assertEqual(self.client.get(f"/api/studio/projects/{self.pid}", headers=self.h).status_code, 401)
        self.assertEqual(self.client.get(f"/api/studio/projects/{self.pid}",
                                         headers={"X-Agent-Token": "nope"}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
