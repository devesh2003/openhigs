"""Project-scoped access for the Director agent.

Every request the Director's MCP server makes carries `X-Agent-Token`, issued per run and bound to
one project. The middleware lets such a request through only when
  - its route is on the allowlist (no project delete or clone, settings, generator, inpaint, purge),
  - every id in the path belongs to the run's project,
  - renders fit the run's policy (draft tier, fast quality, one take unless the user approved more)
    and its GPU budget,
  - destructive or costly actions carry a confirmation the user granted (428 otherwise),
and writes one audit line per non-GET request. Requests without the header (the UI) are untouched.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from fastapi import Request
from fastapi.responses import JSONResponse

from . import config
from .cine.models import resolve_config

log = logging.getLogger("studio.agent_scope")

TABLE = "agent_runs"
HEADER = "x-agent-token"
TERMINAL = ("resolved", "budget_exhausted", "blocked", "stopped", "error")
DEFAULT_BUDGETS = {"gpuMinutes": 80.0, "renders": 20, "iterations": 10}
DRAFT_TIERS = ("draft", "rough")
AUDIT_LOG = config.DATA_DIR / "agent_audit.log"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- runs

class Runs:
    """Director runs as documents in the studio database (parent = project)."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def create(self, pid: str, goal: str, budgets: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
        token = secrets.token_urlsafe(32)
        now = time.time()
        run = {
            "id": f"ar_{secrets.token_hex(5)}", "project_id": pid, "goal": goal, "status": "starting",
            "tokenHash": token_hash(token), "budgets": {**DEFAULT_BUDGETS, **(budgets or {})},
            "used": {"gpuS": 0.0, "renders": 0, "iterations": 0}, "approvals": [], "takes": [],
            "question": None, "reviews": [], "threadId": None, "result": None, "created_at": now, "updated_at": now,
        }
        self.save(run)
        return run, token

    def get(self, rid: str) -> dict[str, Any] | None:
        return self.db.doc_get(TABLE, rid)

    def save(self, run: dict[str, Any]) -> dict[str, Any]:
        run["updated_at"] = time.time()
        self.db.doc_put(TABLE, run["id"], run["project_id"], run, run["updated_at"])
        return run

    def update(self, rid: str, **fields: Any) -> dict[str, Any]:
        run = self.get(rid)
        if run is None:
            raise KeyError(rid)
        run.update(fields)
        return self.save(run)

    def by_token(self, token: str) -> dict[str, Any] | None:
        h = token_hash(token)
        for run in self.db.doc_list(TABLE):
            if secrets.compare_digest(run.get("tokenHash") or "", h):
                return run
        return None

    def of_project(self, pid: str) -> list[dict[str, Any]]:
        return sorted(self.db.doc_list(TABLE, pid), key=lambda r: r.get("created_at", 0), reverse=True)


# ---------------------------------------------------------------- allowlist

@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern
    kinds: tuple[str, ...]  # what each path group is: project, subject, scene, clip, take
    action: str = ""        # render | extend | master | stitch | destructive | compile


def _r(method: str, path: str, kinds: tuple[str, ...] = (), action: str = "") -> Route:
    return Route(method, re.compile("^" + path + "$"), kinds, action)


ID = r"([A-Za-z0-9_-]+)"
S = "/api/studio"
ROUTES: tuple[Route, ...] = (
    _r("GET", f"{S}/options"),
    _r("GET", f"{S}/projects/{ID}", ("project",)),
    _r("PATCH", f"{S}/projects/{ID}", ("project",)),
    _r("POST", f"{S}/projects/{ID}/subjects", ("project",)),
    _r("PATCH", f"{S}/subjects/{ID}", ("subject",)),
    _r("POST", f"{S}/subjects/{ID}/describe", ("subject",)),
    _r("DELETE", f"{S}/subjects/{ID}", ("subject",), "destructive"),
    _r("POST", f"{S}/projects/{ID}/scenes", ("project",)),
    _r("POST", f"{S}/projects/{ID}/scenes/reorder", ("project",)),
    _r("PATCH", f"{S}/scenes/{ID}", ("scene",)),
    _r("DELETE", f"{S}/scenes/{ID}", ("scene",), "destructive"),
    _r("POST", f"{S}/scenes/{ID}/plan", ("scene",)),
    _r("POST", f"{S}/scenes/{ID}/compile", ("scene",), "compile"),
    _r("GET", f"{S}/scenes/{ID}/estimate", ("scene",)),
    _r("POST", f"{S}/scenes/{ID}/render", ("scene",), "render"),
    _r("POST", f"{S}/scenes/{ID}/stitch", ("scene",), "stitch"),
    _r("PATCH", f"{S}/clips/{ID}", ("clip",)),
    _r("POST", f"{S}/clips/{ID}/render", ("clip",), "render"),
    _r("DELETE", f"{S}/clips/{ID}", ("clip",), "destructive"),
    _r("POST", f"{S}/takes/{ID}/(?:sequel|prequel)", ("take",), "extend"),
    _r("POST", f"{S}/takes/{ID}/master", ("take",), "master"),
    _r("POST", f"{S}/takes/{ID}/cancel", ("take",)),
    _r("DELETE", f"{S}/takes/{ID}", ("take",), "destructive"),
    _r("POST", f"{S}/takes/{ID}/still", ("take",)),
    _r("POST", f"{S}/takes/{ID}/review-video", ("take",)),
    _r("GET", f"{S}/frames/takes/{ID}/(?:sheet|at)", ("take",)),
    _r("GET", f"{S}/frames/boundary/{ID}/{ID}", ("clip", "clip")),
    _r("GET", f"{S}/frames/takes/{ID}/reference/{ID}", ("take", "subject")),
    _r("GET", f"{S}/frames/assets/{ID}/(?:sheet|shots)"),
    _r("POST", f"{S}/assets/{ID}/still"),
    _r("POST", f"{S}/assets/{ID}/review-video"),
    _r("GET", f"{S}/assets/{ID}/transcript"),
    _r("POST", f"{S}/takes/{ID}/evaluate", ("take",)),
    _r("GET", f"{S}/takes/{ID}/transcript", ("take",)),
    _r("POST", f"{S}/scenes/{ID}/evaluate", ("scene",)),
    _r("POST", f"{S}/frames/zoom"),
    _r("POST", f"{S}/frames/describe"),
    _r("GET", f"{S}/director/run"),
    _r("POST", f"{S}/director/run/(?:review|question|log)"),
    _r("GET", r"/api/jobs/" + ID, ("take",)),
    _r("GET", "/api/queue"),
    _r("GET", "/api/health"),
    _r("GET", "/api/assets"),
    _r("POST", "/api/clip"),
)


def match(method: str, path: str) -> tuple[Route, tuple[str, ...]] | None:
    for r in ROUTES:
        if r.method == method:
            m = r.pattern.match(path)
            if m:
                return r, m.groups()
    return None


# ---------------------------------------------------------------- the gate

class Denied(Exception):
    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


class Scope:
    def __init__(self, runs: Runs, service: Any, jobs: Any) -> None:
        self.runs, self.svc, self.jobs = runs, service, jobs

    # ownership
    def project_of(self, kind: str, oid: str) -> str | None:
        st = self.svc.store
        try:
            if kind == "project":
                return st.project(oid)["id"]
            if kind == "subject":
                return st.subject(oid)["project_id"]
            if kind == "scene":
                return st.scene(oid)["project_id"]
            if kind == "clip":
                return st.scene(st.clip(oid)["scene_id"])["project_id"]
            if kind == "take":
                job = self.jobs.jobs.get(oid)
                if job is not None and job.parent_id and not (job.extra or {}).get("project_id"):
                    job = self.jobs.jobs.get(job.parent_id)
                return ((job.extra or {}).get("project_id") if job else None)
        except KeyError:
            return None
        return None

    def project_takes(self, pid: str) -> dict[str, Any]:
        return {j.id: j for j in self.jobs.jobs.values()
                if (j.extra or {}).get("scope") == "studio" and j.extra.get("project_id") == pid}

    # policy
    def _need(self, run: dict[str, Any], key: str, message: str) -> None:
        if key not in (run.get("approvals") or []):
            raise Denied(428, message, confirm=key)

    def _render_targets(self, route: Route, ids: tuple[str, ...], body: dict[str, Any]) -> tuple[list[dict], int | None]:
        st = self.svc.store
        if route.action == "render" and route.kinds == ("scene",):
            scene = st.scene(ids[0])
            chosen = body.get("clipIds") or scene.get("sequence") or []
            return [st.clip(c) for c in chosen], body.get("takes")
        if route.action == "render":
            seeds = body.get("seeds") or []
            return [st.clip(ids[0])], (len(seeds) or body.get("takes"))
        job = self.jobs.jobs[ids[0]]
        return [st.clip(job.extra["clip_id"])], None

    def check_render(self, run: dict[str, Any], route: Route, ids: tuple[str, ...], body: dict[str, Any]) -> float:
        """Raises Denied unless the render fits the run's policy and budget; returns its estimate (s)."""
        st = self.svc.store
        clips, takes = self._render_targets(route, ids, body)
        estimate = 0.0
        approvals = run.get("approvals") or []
        for clip in clips:
            scene = st.scene(clip["scene_id"])
            project = st.project(scene["project_id"])
            cfg = resolve_config(project, scene, clip)
            n = int(takes or cfg["takes"])
            if n > 1 and f"takes:{n}" not in approvals and "takes:any" not in approvals:
                raise Denied(428, f"Rendering {n} takes per clip needs the user's approval (the default is 1).",
                             confirm=f"takes:{n}")
            if "full_quality" not in approvals:
                if cfg["output"].get("tier", "native") not in DRAFT_TIERS:
                    raise Denied(428, "Native-tier renders need the user's approval; set output.tier to draft "
                                      "on the clip or scene, or ask the user.", confirm="full_quality")
                if (cfg["sampling"].get("quality") or "standard") != "fast" and not cfg["sampling"].get("hyperflow"):
                    raise Denied(428, "Standard or high quality needs the user's approval; set sampling.quality to "
                                      "fast, or ask the user.", confirm="full_quality")
            estimate += float(clip.get("estimateS") or 0) * n
        budgets, used = run["budgets"], run["used"]
        if int(used.get("renders") or 0) >= int(budgets["renders"]):
            raise Denied(429, f"Render budget used up ({budgets['renders']} render calls this run).",
                         budget="renders")
        if (float(used.get("gpuS") or 0) + estimate) / 60 > float(budgets["gpuMinutes"]):
            raise Denied(429, f"This render (~{estimate / 60:.1f} GPU min) would pass the run's budget of "
                              f"{budgets['gpuMinutes']} GPU minutes ({float(used.get('gpuS') or 0) / 60:.1f} used).",
                         budget="gpuMinutes")
        return estimate

    def check_action(self, run: dict[str, Any], route: Route, ids: tuple[str, ...], method: str,
                     body: dict[str, Any]) -> None:
        if route.action == "master":
            self._need(run, "master", "Mastering to 1080p/2K needs the user's approval.")
        elif route.action == "stitch" and (body.get("resolution") or "draft") != "draft":
            self._need(run, "master", "A 1080p/2K stitch needs mastered takes and the user's approval.")
        elif route.action == "compile" and body.get("overwriteCustom"):
            self._need(run, f"compile_overwrite:{ids[0]}", "Compiling over hand-edited briefs needs the user's approval.")
        elif route.action == "destructive":
            kind = route.kinds[0]
            self._need(run, f"delete_{kind}:{ids[0]}", f"Deleting this {kind} needs the user's approval.")

    def audit(self, run: dict[str, Any], method: str, path: str, status: int, body: bytes) -> None:
        if method == "GET":
            return
        line = {"t": round(time.time(), 3), "run": run["id"], "project": run["project_id"], "method": method,
                "path": path, "status": status, "body": body[:2000].decode("utf-8", "replace")}
        try:
            AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
            with AUDIT_LOG.open("a") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError as e:
            log.warning("agent audit log: %s", e)


_scope: Scope | None = None


def bind(runs: Runs, service: Any, jobs: Any) -> Scope:
    global _scope
    _scope = Scope(runs, service, jobs)
    return _scope


def _deny(e: Denied) -> JSONResponse:
    return JSONResponse({"detail": {"message": e.message, **e.extra}}, status_code=e.status)


async def middleware(request: Request, call_next: Callable):
    token = request.headers.get(HEADER)
    if not token:
        return await call_next(request)
    scope = _scope
    if scope is None:
        return JSONResponse({"detail": "Director access is starting"}, status_code=503)
    run = scope.runs.by_token(token)
    if run is None or run["status"] in TERMINAL:
        return JSONResponse({"detail": "This Director run is not active."}, status_code=401)
    method, path = request.method, request.url.path
    hit = match(method, path)
    if hit is None:
        scope.audit(run, method, path, 403, b"")
        return JSONResponse({"detail": f"{method} {path} is not available to the Director."}, status_code=403)
    route, ids = hit
    for kind, oid in zip(route.kinds, ids):
        if scope.project_of(kind, oid) != run["project_id"]:
            scope.audit(run, method, path, 403, b"")
            return JSONResponse({"detail": f"{kind} {oid} is not part of this project."}, status_code=403)
    raw = await request.body()
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    estimate = 0.0
    try:
        scope.check_action(run, route, ids, method, body)
        if route.action in ("render", "extend"):
            estimate = scope.check_render(run, route, ids, body)
    except Denied as e:
        scope.audit(run, method, path, e.status, raw)
        return _deny(e)
    except KeyError as e:
        return JSONResponse({"detail": f"not found: {e}"}, status_code=404)
    request.state.agent_run = run
    before = set(scope.project_takes(run["project_id"])) if route.action in ("render", "extend", "master") else set()
    response = await call_next(request)
    scope.audit(run, method, path, response.status_code, raw)
    if route.action in ("render", "extend", "master") and response.status_code < 300:
        fresh = scope.runs.get(run["id"]) or run
        new = [j for tid, j in scope.project_takes(run["project_id"]).items() if tid not in before]
        fresh["takes"] = list(dict.fromkeys((fresh.get("takes") or []) + [j.id for j in new]))
        if route.action != "master":
            # clips waiting on another clip's take enqueue later, so the estimate covers them too
            added = max(sum(float((j.extra or {}).get("predictedS") or 0) for j in new), estimate)
            fresh["used"]["renders"] = int(fresh["used"].get("renders") or 0) + 1
            fresh["used"]["gpuS"] = round(float(fresh["used"].get("gpuS") or 0) + added, 1)
        scope.runs.save(fresh)
    return response


def run_of(request: Request) -> dict[str, Any] | None:
    """The Director run a request was made under (set by the middleware), or None for the UI."""
    return getattr(request.state, "agent_run", None)


def run_dir(run: dict[str, Any]) -> Path:
    from .director_profile import WORKSPACES
    d = WORKSPACES / run["project_id"] / "runs" / run["id"]
    d.mkdir(parents=True, exist_ok=True)
    return d
