"""The Director runner: one Codex CLI agent per project run.

    codex exec -p director --json -C ~/director/<project> --output-schema ... "<goal>"
    codex exec -p director --json ... resume <thread> "<the user's answer>"

It issues the run's scoped token (agent_scope), prepares the workspace (AGENTS.md, PROJECT.md, run
folder), streams Codex's JSONL events to /ws as {type: "agent"} (images replaced by their file
paths), records reviews and questions the agent posts through the MCP server, resumes the session
when the user answers or when the project's renders finish (watch mode), and stops a run (kills the
process, cancels its takes, retires its token).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import agent_scope, chatgpt_auth, config, director_profile

log = logging.getLogger("studio.director")

SCHEMA = director_profile.DIRECTOR_DIR / "output_schema.json"
AGENTS_MD = director_profile.DIRECTOR_DIR / "AGENTS.md"
ACTIVE = ("starting", "running")
EVENT_TAIL = 400
SAVED_AT = re.compile(r"\(saved at ([^)]+)\)")
# Tell the model pass-through (director_llm) which run a request is for and the run's route.
RUN_HEADER = "x-director-run"
ROUTE_HEADER = "x-director-route"


def parse_final(text: str, run: dict[str, Any]) -> dict[str, Any] | None:
    """The turn's final answer: the schema JSON, a JSON object inside the text (models that ignore the
    output schema), or the plain text as the summary (resolved if the last review passed)."""
    text = (text or "").strip()
    if not text:
        return None
    for candidate in (text, *re.findall(r"\{.*\}", text, re.S)):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("status") and "summary" in data:
            return data
    reviews = run.get("reviews") or []
    passed = bool(reviews) and bool(reviews[-1].get("passed"))
    return {"status": "resolved" if passed else "needs_user", "summary": text[:4000], "changes": [],
            "open_issues": [] if passed else ["The model did not return its structured result; read its summary."],
            "question": ""}


def _route(spec: dict[str, Any], route: str | None) -> str:
    """The route a run takes for a model; the ChatGPT plan only while it is usable (it has no fallback)."""
    route = route or director_profile.DEFAULT_ROUTE
    try:
        up = director_profile.upstream(spec, route)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if up == "chatgpt" and (why := director_profile.unavailable(spec, route)):
        raise HTTPException(400, f"{spec['label']} on the ChatGPT plan: {why}")
    return route


def route_label(run: dict[str, Any]) -> str:
    spec = director_profile.model(run.get("model"))
    route = run.get("route") or director_profile.DEFAULT_ROUTE
    return f"{spec['label']} ({director_profile.ROUTES[route]})" if route in spec.get("routes", ()) else spec["label"]


def first_prompt(run: dict[str, Any]) -> str:
    text = (f"Goal from the user for this project: {run['goal']}\n\n"
            "Follow AGENTS.md. Start with `overview`, look at the relevant renders yourself before judging, "
            "and iterate (fix, render drafts, wait, look, record_review) until the goal is met or you need the user.")
    if run.get("approvals"):
        text += (f"\n\nThe user has already approved: {', '.join(run['approvals'])}. Do not ask for these again; "
                 "still draft first and use them where they pay off.")
    if not director_profile.model(run.get("model"))["vision"]:
        text += ("\n\nYou read text only: the frame tools return descriptions of each image from a local vision "
                 "model. Your final message of every turn must be only a JSON object with the keys status, summary, "
                 "changes, open_issues and question (see AGENTS.md, Finishing).")
    return text


class Runner:
    def __init__(self, runs: agent_scope.Runs, service: Any, jobs: Any, bus: Any) -> None:
        self.runs, self.svc, self.jobs, self.bus = runs, service, jobs, bus
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self._watch_pending: set[str] = set()
        self._tokens: dict[str, str] = {}
        self._plan_notices: dict[str, str] = {}
        jobs.listeners.append(self.on_job_finished)

    def recover(self) -> None:
        """Runs that were working when the studio stopped lost their Codex process."""
        for p in self.svc.store.projects():
            for run in self.runs.of_project(p["id"]):
                if run["status"] in ACTIVE:
                    run.update(status="error", result={"status": "error", "summary": "The studio restarted during "
                               "this run; send it a message to resume where it left off."})
                    self.runs.save(run)

    def start_scheduler(self) -> None:
        self._scheduler = asyncio.create_task(self._schedule_loop())

    async def _schedule_loop(self) -> None:
        """Runs with `everyMinutes` resume on that schedule while idle (not stopped or waiting on the user)."""
        while True:
            await asyncio.sleep(60)
            try:
                for p in self.svc.store.projects():
                    for run in self.runs.of_project(p["id"])[:1]:
                        every = float(run.get("everyMinutes") or 0)
                        if (every and run.get("threadId") and run["status"] not in ACTIVE + ("stopped", "needs_user")
                                and time.time() - float(run.get("updated_at") or 0) >= every * 60):
                            await self._spawn(run, "Scheduled review: look at the project's current renders and cuts "
                                                   "against the goal, record a review, and keep iterating if "
                                                   "anything is off.", resume=True)
            except Exception:  # the schedule must outlive one bad run
                log.exception("director schedule")

    async def shutdown(self) -> None:
        if getattr(self, "_scheduler", None):
            self._scheduler.cancel()
        for proc in list(self.procs.values()):
            if proc.returncode is None:
                proc.terminate()

    # ------------------------------------------------------------ workspace

    def workspace(self, pid: str) -> Path:
        ws = director_profile.WORKSPACES / pid
        ws.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(AGENTS_MD, ws / "AGENTS.md")
        return ws

    def write_project_md(self, run: dict[str, Any]) -> None:
        p = self.svc.store.project(run["project_id"])
        (self.workspace(run["project_id"]) / "PROJECT.md").write_text(
            f"# {p['name']}\n\nProject id: {p['id']}\nRun: {run['id']}\nRun folder: runs/{run['id']}/ "
            "(frames you looked at, tool log, reviews)\nStudio code (read-only, for reference): "
            f"{config.STUDIO_DIR}\n\nBudget for this run: {json.dumps(run['budgets'])}\n")

    def env(self, run: dict[str, Any], token: str) -> dict[str, str]:
        keep = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "CODEX_HOME") if k in os.environ}
        return {**keep, "STUDIO_URL": f"http://127.0.0.1:{config.STUDIO_PORT}", "STUDIO_AGENT_TOKEN": token,
                "STUDIO_PROJECT_ID": run["project_id"], "STUDIO_RUN_DIR": str(agent_scope.run_dir(run)),
                "STUDIO_DATA_DIR": str(config.DATA_DIR), "STUDIO_ENV_FILE": str(config.ENV_FILE),
                "STUDIO_DIRECTOR_VISION": "1" if director_profile.model(run.get("model"))["vision"] else "0"}

    def command(self, run: dict[str, Any], prompt: str, resume: bool) -> list[str]:
        cmd = ["codex", "exec", "-p", director_profile.PROFILE, "--json", "--skip-git-repo-check",
               "-C", str(self.workspace(run["project_id"])), "--output-schema", str(SCHEMA),
               "-o", str(agent_scope.run_dir(run) / "final.json")]
        provider = run.get("provider") or "studio_azure"  # runs from before the shared provider stay on theirs
        cmd += director_profile.model_overrides(run.get("model"), provider)
        cmd += ["-c", f'model_providers.studio_llm.base_url="http://127.0.0.1:{config.STUDIO_PORT}/api/director-llm/v1"',
                "-c", f'model_providers.studio_llm.http_headers.{RUN_HEADER}="{run["id"]}"',
                "-c", f'model_providers.studio_llm.http_headers.{ROUTE_HEADER}="{run.get("route") or director_profile.DEFAULT_ROUTE}"']
        return cmd + (["resume", run["threadId"], prompt] if resume else [prompt])

    # ------------------------------------------------------------ lifecycle

    def active(self, pid: str) -> dict[str, Any] | None:
        return next((r for r in self.runs.of_project(pid) if r["status"] in ACTIVE), None)

    async def start(self, pid: str, goal: str, budgets: dict[str, Any] | None = None, watch: bool = False,
                    approvals: list[str] | None = None, model: str | None = None,
                    every_minutes: float | None = None, route: str | None = None) -> dict[str, Any]:
        self.svc.store.project(pid)
        if self.active(pid):
            raise HTTPException(409, "A Director run is already working on this project; stop it or answer it first.")
        try:
            spec = director_profile.model(model)
        except ValueError as e:
            raise HTTPException(400, str(e))
        route = _route(spec, route)
        director_profile.install()
        for old in self.runs.of_project(pid):
            if old["status"] == "needs_user":   # its question would otherwise wait forever
                old.update(status="stopped", question=None)
                self.runs.save(old)
                self.emit(old, {"kind": "result", "status": "stopped",
                                "result": {"summary": "Replaced by a new goal; its question was dropped."}})
        run, token = self.runs.create(pid, goal.strip(), budgets)
        run.update(watch=watch, approvals=list(approvals or []), model=spec["id"], route=route,
                   everyMinutes=every_minutes, provider=director_profile.PROVIDER)
        self.runs.save(run)
        self._tokens[run["id"]] = token
        self.write_project_md(run)
        await self._spawn(run, first_prompt(run), resume=False, said=run["goal"])
        return self.public(self.runs.get(run["id"]))

    async def _spawn(self, run: dict[str, Any], prompt: str, resume: bool, said: str | None = None) -> None:
        """`said` is what the user typed, shown in the panel instead of the prompt built around it."""
        token = self._tokens.get(run["id"])
        if token is None:  # after a restart: issue a fresh token for the same run
            import secrets
            token = secrets.token_urlsafe(32)
            run["tokenHash"] = agent_scope.token_hash(token)
            self._tokens[run["id"]] = token
        run.update(status="running", question=None, turns=int(run.get("turns") or 0) + 1)
        run.pop("resumeOnRenders", None)
        run.pop("planError", None)
        self._plan_notices.pop(run["id"], None)
        self.runs.save(run)
        self.emit(run, {"kind": "turn", "text": prompt, "resume": resume, **({"said": said} if said is not None else {})})
        (agent_scope.run_dir(run) / "final.json").unlink(missing_ok=True)
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command(run, prompt, resume), cwd=str(self.workspace(run["project_id"])),
                env=self.env(run, token), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024)
        except OSError as e:
            self.runs.update(run["id"], status="error", result={"status": "error", "summary": f"codex: {e}"})
            self.emit(run, {"kind": "error", "text": f"could not start codex: {e}"})
            return
        self.procs[run["id"]] = proc
        self.tasks[run["id"]] = asyncio.create_task(self._pump(run["id"], proc))

    async def _pump(self, rid: str, proc: asyncio.subprocess.Process) -> None:
        stderr_tail: list[str] = []
        last_error = ""

        async def read_err() -> None:
            async for line in proc.stderr:  # type: ignore[union-attr]
                stderr_tail.append(line.decode(errors="replace").rstrip())
                del stderr_tail[:-30]

        err_task = asyncio.create_task(read_err())
        async for raw in proc.stdout:  # type: ignore[union-attr]
            line = raw.decode(errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            run = self.runs.get(rid)
            if run is None:
                continue
            if ev.get("type") == "thread.started" and ev.get("thread_id"):
                self.runs.update(rid, threadId=ev["thread_id"])
            compact = compact_event(ev, run)
            if compact:
                if compact["kind"] == "error":
                    last_error = compact["text"]
                self.emit(run, compact)
        code = await proc.wait()
        await err_task
        self.procs.pop(rid, None)
        self._finish(rid, code, stderr_tail, last_error)

    def _finish(self, rid: str, code: int, stderr_tail: list[str], last_error: str = "") -> None:
        run = self.runs.get(rid)
        if run is None or run["status"] == "stopped":
            return
        final = agent_scope.run_dir(run) / "final.json"
        try:
            result = parse_final(final.read_text(), run)
        except OSError:
            result = None
        if result is None:
            msg = exit_reason(code, stderr_tail, last_error)
            if run.get("planError"):
                msg = run["planError"]
            elif re.search(r"rate limit|429|too many requests", msg, re.I):
                msg = (f"{route_label(run)} is rate limited. Pick another model or route and send a message to "
                       f"continue where it left off. ({msg[:300]})")
            self.runs.update(rid, status="error", result={"status": "error", "summary": msg[:1000]})
            self.emit(run, {"kind": "error", "text": msg[:1000]})
            return
        status = result.get("status") or "blocked"
        if run.get("question"):
            status = "needs_user"
        elif status == "needs_user":
            run["question"] = {"question": result.get("question") or result.get("summary"), "options": [],
                               "confirm": None, "wantsUpload": False, "at": time.time()}
        run.update(status=status, result=result)
        if status == "blocked" and any(j and j.status in ("queued", "running")
                                       for j in map(self.jobs.jobs.get, run.get("takes") or [])):
            run["resumeOnRenders"] = True
        self.runs.save(run)
        self.emit(run, {"kind": "result", "status": status, "result": result, "question": run.get("question")})
        if run.get("resumeOnRenders"):
            self.emit(run, {"kind": "note", "text": "Its renders are still in the GPU queue; the Director picks up "
                                                    "again when they finish."})

    def _switch(self, run: dict[str, Any], model: str | None, route: str | None = None) -> None:
        """A later turn may run on another model or route (e.g. when the current one is rate limited or the
        ChatGPT plan is out of usage)."""
        cur_model = run.get("model") or director_profile.DEFAULT_MODEL
        cur_route = run.get("route") or director_profile.DEFAULT_ROUTE
        if (not model or model == cur_model) and (not route or route == cur_route):
            return
        try:
            spec = director_profile.model(model or cur_model)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if (run.get("provider") or "studio_azure") != director_profile.PROVIDER:
            raise HTTPException(400, "This run started before model switching existed; start a new goal to use "
                                     "another model.")
        if not route and cur_route not in spec.get("routes", (director_profile.DEFAULT_ROUTE,)):
            route = director_profile.DEFAULT_ROUTE   # the new model has no such route
        run["model"], run["route"] = spec["id"], _route(spec, route or cur_route)
        self.emit(run, {"kind": "note", "text": f"Switched to {route_label(run)} for the next turns."})

    def plan_failed(self, rid: str, message: str) -> None:
        """The ChatGPT plan failed one of this run's requests (director_llm): the turn fails with this
        message rather than Codex's, and the panel says so right away."""
        run = self.runs.get(rid)
        if run is None:
            return
        run["planError"] = message
        self.runs.save(run)
        if self._plan_notices.get(rid) != message:
            self._plan_notices[rid] = message
            self.emit(run, {"kind": "notice", "text": message})

    async def answer(self, rid: str, answer: str, approve: bool | None, model: str | None = None,
                     route: str | None = None) -> dict[str, Any]:
        run = self._get(rid)
        if run["status"] in ACTIVE:
            raise HTTPException(409, "The run is still working.")
        if not run.get("threadId"):
            raise HTTPException(400, "This run has no Codex session to resume.")
        self._switch(run, model, route)
        q = run.get("question") or {}
        note = ""
        if q.get("confirm") and approve is not None:
            if approve:
                key = str(q["confirm"])
                run["approvals"] = list(dict.fromkeys((run.get("approvals") or []) + [key]))
                if key.startswith("budget:"):
                    # Parse budget:gpuMinutes=90,iterations=10,renders=20 and apply immediately
                    b = dict(run.get("budgets") or {})
                    for pair in key[len("budget:"):].split(","):
                        if "=" in pair:
                            k, v = pair.split("=", 1)
                            k = k.strip()
                            if k in ("gpuMinutes", "renders", "iterations"):
                                try:
                                    val = float(v) if k == "gpuMinutes" else int(float(v))
                                    b[k] = max(b.get(k, 0), val)
                                except ValueError:
                                    pass
                    run["budgets"] = b
                    note = f"\n\nThe user approved `{key}`; budgets are now {json.dumps(b)}. Continue now."
                else:
                    note = f"\n\nThe user approved `{key}`; retry that action now."
            else:
                note = f"\n\nThe user declined `{q['confirm']}`; do not retry it, find another way or finish."
        self.runs.save(run)
        prompt = f"The user answered your question ({q.get('question') or 'last turn'}):\n{answer.strip() or '(no text)'}{note}"
        said = answer.strip() or ({True: "Approved", False: "Declined"}.get(approve) if q.get("confirm") else "") or "(no text)"
        await self._spawn(run, prompt, resume=True, said=said)
        return self.public(self.runs.get(rid))

    async def message(self, rid: str, text: str, model: str | None = None, route: str | None = None) -> dict[str, Any]:
        run = self._get(rid)
        if run["status"] in ACTIVE:
            raise HTTPException(409, "The run is still working; stop it first or wait.")
        if not run.get("threadId"):
            raise HTTPException(400, "This run has no Codex session to resume.")
        self._switch(run, model, route)
        self.runs.save(run)
        await self._spawn(run, f"New instruction from the user: {text.strip()}", resume=True, said=text.strip())
        return self.public(self.runs.get(rid))

    async def stop(self, rid: str) -> dict[str, Any]:
        run = self._get(rid)
        run["status"] = "stopped"
        self.runs.save(run)
        proc = self.procs.pop(rid, None)
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 10)
            except asyncio.TimeoutError:
                proc.kill()
        cancelled = []
        for tid in run.get("takes") or []:
            job = self.jobs.jobs.get(tid)
            if job and job.status in ("queued", "running"):
                await self.jobs.cancel(job)
                cancelled.append(tid)
                try:
                    self.svc._release_cancelled(job.extra["clip_id"])
                except Exception as e:  # the clip may be gone
                    log.warning("release after stop: %s", e)
        self._tokens.pop(rid, None)
        self.emit(run, {"kind": "result", "status": "stopped", "result": {"summary": f"Stopped; cancelled {len(cancelled)} take(s)."}})
        return self.public(self.runs.get(rid))

    def _get(self, rid: str) -> dict[str, Any]:
        run = self.runs.get(rid)
        if run is None:
            raise HTTPException(404, f"Director run {rid} not found")
        return run

    # ------------------------------------------------------------ watch mode

    def on_job_finished(self, job: Any) -> None:
        x = job.extra or {}
        if x.get("scope") != "studio" or job.status not in ("done", "error"):
            return
        pid = x.get("project_id")
        for run in self.runs.of_project(pid)[:1]:
            if not (run.get("watch") or run.get("resumeOnRenders")) or run["status"] in ACTIVE + ("stopped", "needs_user") \
                    or not run.get("threadId"):
                continue
            if any((j.extra or {}).get("project_id") == pid and j.status in ("queued", "running")
                   for j in self.jobs.jobs.values()):
                continue  # wait until the project's renders are all done
            if run["id"] in self._watch_pending:
                continue
            self._watch_pending.add(run["id"])
            asyncio.get_event_loop().call_later(5, lambda r=run["id"]: asyncio.ensure_future(self._watch_resume(r)))

    async def _watch_resume(self, rid: str) -> None:
        self._watch_pending.discard(rid)
        run = self.runs.get(rid)
        if not run or run["status"] in ACTIVE + ("stopped", "needs_user"):
            return
        run.pop("resumeOnRenders", None)
        await self._spawn(run, "Renders in this project just finished. Look at the new takes and the cuts they touch, "
                               "record a review, and keep iterating on the goal if anything is off.", resume=True)

    # ------------------------------------------------------------ events

    def emit(self, run: dict[str, Any], event: dict[str, Any]) -> None:
        event = {"t": round(time.time(), 2), **event}
        try:
            with (agent_scope.run_dir(run) / "events.jsonl").open("a") as f:
                f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        except OSError as e:
            log.warning("director event log: %s", e)
        self.bus.publish({"type": "agent", "project_id": run["project_id"], "run_id": run["id"], "event": event})

    def events(self, run: dict[str, Any], after: int = 0) -> list[dict[str, Any]]:
        path = agent_scope.run_dir(run) / "events.jsonl"
        try:
            lines = path.read_text().splitlines()
        except OSError:
            return []
        out = []
        for i, line in enumerate(lines[after:], start=after):
            try:
                out.append({"i": i, **json.loads(line)})
            except ValueError:
                continue
        return out[-EVENT_TAIL:]

    def public(self, run: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in run.items() if k != "tokenHash"}


def exit_reason(code: int, stderr_tail: list[str], last_error: str = "") -> str:
    """Why a Codex turn ended without a result, in words the user can act on."""
    errors = [ln for ln in stderr_tail if re.search(r"\berror\b|failed|denied|unauthori[sz]ed|refused", ln, re.I)]
    detail = last_error or " | ".join((errors or stderr_tail)[-3:])
    hint = ""
    if re.search(r"401|unauthori[sz]ed|api key|login", detail, re.I):
        hint = "The model provider refused the credentials; check the LLM settings. "
    elif re.search(r"config|toml|profile", detail, re.I):
        hint = "Codex could not load its Director configuration. "
    elif re.search(r"connect|unreachable|timed? ?out|stream disconnected", detail, re.I):
        hint = "The model endpoint could not be reached; send a message to retry. "
    if not detail:
        return f"The Director stopped unexpectedly (codex exited with code {code}); send a message to retry."
    return f"{hint}{detail}"


def _file_url(run: dict[str, Any], path: str) -> str | None:
    try:
        rel = Path(path).resolve().relative_to(agent_scope.run_dir(run).resolve())
    except ValueError:
        return None
    return f"/api/studio/director/runs/{run['id']}/files/{rel.as_posix()}"


def compact_event(ev: dict[str, Any], run: dict[str, Any]) -> dict[str, Any] | None:
    """A Codex JSONL event without image payloads, for the panel."""
    t = ev.get("type")
    if t in ("turn.completed",):
        return {"kind": "usage", "usage": ev.get("usage")}
    if t in ("turn.failed", "error"):
        return {"kind": "error", "text": str((ev.get("error") or {}).get("message") or ev.get("message") or ev)[:1000]}
    if not t or not t.startswith("item."):
        return None
    item = ev.get("item") or {}
    it, done = item.get("type"), t == "item.completed"
    if it == "agent_message" and done:
        return {"kind": "message", "text": item.get("text") or ""}
    if it == "reasoning" and done:
        return {"kind": "thinking", "text": (item.get("text") or "")[:2000]}
    if it == "command_execution":
        return {"kind": "shell", "status": item.get("status"), "command": item.get("command"),
                "output": (item.get("aggregated_output") or "")[-1500:] if done else ""}
    if it == "mcp_tool_call":
        out: dict[str, Any] = {"kind": "tool", "tool": item.get("tool"), "status": item.get("status"),
                               "args": item.get("arguments")}
        if done:
            texts, images = [], []
            for c in ((item.get("result") or {}).get("content") or []):
                if c.get("type") == "text":
                    text = c.get("text") or ""
                    for p in SAVED_AT.findall(text):
                        url = _file_url(run, p)
                        images.append({"path": p, "url": url or ""})
                    texts.append(text[:3000])
            out["result"] = "\n".join(texts)[:4000]
            out["images"] = images
            if item.get("error"):
                out["error"] = str(item["error"])[:1000]
        return out
    if it == "todo_list":
        return {"kind": "plan", "items": item.get("items")}
    return None


# ---------------------------------------------------------------- routes

router = APIRouter(prefix="/api/studio")
_runner: Runner | None = None


def bind(runner: Runner) -> None:
    global _runner
    _runner = runner


def runner() -> Runner:
    if _runner is None:
        raise HTTPException(503, "Studio is starting")
    return _runner


def local_only(request: Request) -> None:
    """Runner controls are for the studio UI on this machine, never for a Director run itself."""
    if request.headers.get(agent_scope.HEADER):
        raise HTTPException(403, "not available to the Director")


class BudgetBody(BaseModel):
    gpuMinutes: float | None = Field(default=None, gt=0, le=600)
    renders: int | None = Field(default=None, gt=0, le=200)
    iterations: int | None = Field(default=None, gt=0, le=50)


class StartBody(BaseModel):
    goal: str = Field(min_length=3, max_length=8000)
    budgets: BudgetBody | None = None
    watch: bool = False
    approvals: list[str] = []
    model: str | None = None
    route: str | None = None   # director_profile.ROUTES, for models with routes
    everyMinutes: float | None = Field(default=None, ge=5, le=1440)


class AnswerBody(BaseModel):
    answer: str = ""
    approve: bool | None = None
    model: str | None = None
    route: str | None = None


class MessageBody(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    model: str | None = None
    route: str | None = None


class ApproveBody(BaseModel):
    keys: list[str]


@router.get("/director/models")
async def director_models(request: Request):
    local_only(request)
    await chatgpt_auth.models()   # the signed-in account's catalog decides which models the plan route offers
    return {"models": director_profile.available_models()}


@router.get("/projects/{pid}/director/runs")
async def list_runs(pid: str, request: Request):
    local_only(request)
    return {"runs": [runner().public(r) for r in runner().runs.of_project(pid)]}


@router.post("/projects/{pid}/director/runs")
async def start_run(pid: str, body: StartBody, request: Request):
    local_only(request)
    try:
        budgets = body.budgets.model_dump(exclude_none=True) if body.budgets else None
        return await runner().start(pid, body.goal, budgets, body.watch, body.approvals, body.model,
                                    body.everyMinutes, body.route)
    except KeyError:
        raise HTTPException(404, f"Project {pid} not found")


@router.get("/director/runs/{rid}")
async def get_run(rid: str, request: Request, after: int = 0):
    local_only(request)
    r = runner()._get(rid)
    return {"run": r and runner().public(r), "events": runner().events(r, after)}


@router.post("/director/runs/{rid}/answer")
async def answer_run(rid: str, body: AnswerBody, request: Request):
    local_only(request)
    return await runner().answer(rid, body.answer, body.approve, body.model, body.route)


@router.post("/director/runs/{rid}/message")
async def message_run(rid: str, body: MessageBody, request: Request):
    local_only(request)
    return await runner().message(rid, body.text, body.model, body.route)


@router.post("/director/runs/{rid}/stop")
async def stop_run(rid: str, request: Request):
    local_only(request)
    return await runner().stop(rid)


@router.post("/director/runs/{rid}/budgets")
async def set_budgets(rid: str, body: BudgetBody, request: Request):
    local_only(request)
    r = runner()._get(rid)
    r["budgets"] = {**r["budgets"], **body.model_dump(exclude_none=True)}
    return runner().public(runner().runs.save(r))


@router.post("/director/runs/{rid}/approve")
async def approve(rid: str, body: ApproveBody, request: Request):
    local_only(request)
    r = runner()._get(rid)
    r["approvals"] = list(dict.fromkeys((r.get("approvals") or []) + body.keys))
    return runner().public(runner().runs.save(r))


@router.get("/director/runs/{rid}/files/{path:path}")
async def run_file(rid: str, path: str, request: Request):
    local_only(request)
    r = runner()._get(rid)
    base = agent_scope.run_dir(r).resolve()
    f = (base / path).resolve()
    if base not in f.parents or not f.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(f)


@router.post("/projects/{pid}/agent-token")
async def terminal_token(pid: str, body: StartBody, request: Request):
    """A run token for driving the Director from a terminal: returns the env and command to run."""
    local_only(request)
    if request.headers.get("x-forwarded-for") or (request.client and request.client.host not in ("127.0.0.1", "::1")):
        raise HTTPException(403, "agent tokens are issued to local requests only")
    rn = runner()
    rn.svc.store.project(pid)
    spec = director_profile.model(body.model)
    route = _route(spec, body.route)
    director_profile.install()
    run, token = rn.runs.create(pid, body.goal, body.budgets)
    run.update(status="running", approvals=list(body.approvals), provider=director_profile.PROVIDER,
               model=spec["id"], route=route)
    rn.runs.save(run)
    rn.write_project_md(run)
    env = rn.env(run, token)
    cmd = rn.command(run, first_prompt(run), resume=False)
    return {"run": rn.public(run), "env": {k: v for k, v in env.items() if k.startswith("STUDIO_")},
            "command": " ".join(f"{k}={json.dumps(v)}" for k, v in env.items() if k.startswith("STUDIO_")) + " "
                       + " ".join(json.dumps(c) if " " in c or "\n" in c else c for c in cmd)}


# ---------------------------------------------------------------- what the MCP server calls (token-bound)

def token_run(request: Request) -> dict[str, Any]:
    run = agent_scope.run_of(request)
    if run is None:
        raise HTTPException(401, "a Director run token is required")
    return runner().runs.get(run["id"]) or run


@router.get("/director/run")
async def my_run(request: Request):
    r = token_run(request)
    return {k: r.get(k) for k in ("id", "project_id", "status", "budgets", "used", "approvals", "takes", "goal")}


class ReviewBody(BaseModel):
    summary: str
    checks: list[dict[str, Any]]
    nextActions: list[str] = []


@router.post("/director/run/review")
async def post_review(body: ReviewBody, request: Request):
    r = token_run(request)
    used = r.setdefault("used", {})
    if int(used.get("iterations") or 0) >= int(r["budgets"]["iterations"]):
        raise HTTPException(429, {"message": f"Iteration budget used up ({r['budgets']['iterations']} reviews)."})
    used["iterations"] = int(used.get("iterations") or 0) + 1
    checks = [{"name": str(c.get("name") or "")[:200], "passed": bool(c.get("passed")),
               "evidence": str(c.get("evidence") or "")[:2000],
               "frames": [{"path": p, "url": _file_url(r, p) or ""} for p in (c.get("frames") or [])][:12]}
              for c in body.checks][:30]
    review = {"iteration": used["iterations"], "at": time.time(), "summary": body.summary[:4000], "checks": checks,
              "nextActions": [a[:400] for a in body.nextActions][:20],
              "passed": bool(checks) and all(c["passed"] for c in checks)}
    r.setdefault("reviews", []).append(review)
    runner().runs.save(r)
    runner().emit(r, {"kind": "review", "review": review})
    left = int(r["budgets"]["iterations"]) - used["iterations"]
    return {"recorded": review["iteration"], "allPassed": review["passed"], "iterationsLeft": left}


class QuestionBody(BaseModel):
    question: str
    options: list[str] = []
    confirm: str | None = None
    wantsUpload: bool = False


@router.post("/director/run/question")
async def post_question(body: QuestionBody, request: Request):
    r = token_run(request)
    r["question"] = {"question": body.question[:4000], "options": [o[:200] for o in body.options][:8],
                     "confirm": body.confirm, "wantsUpload": body.wantsUpload, "at": time.time()}
    runner().runs.save(r)
    runner().emit(r, {"kind": "question", "question": r["question"]})
    return {"recorded": True}


class LogBody(BaseModel):
    text: str


@router.post("/director/run/log")
async def post_log(body: LogBody, request: Request):
    r = token_run(request)
    runner().emit(r, {"kind": "note", "text": body.text[:4000]})
    return {"ok": True}
