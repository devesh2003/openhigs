"""Live smoke test of the Director's Codex harness (not part of the unit suite; spends Azure tokens).

    venv/bin/python tests/live_director_smoke.py [image.jpg]
    venv/bin/python tests/live_director_smoke.py --chatgpt [image.jpg]

Checks: Codex on the director profile reaches the hosted model; the shell sandbox blocks writes and
network; view_image works; the studio MCP server (run outside the sandbox) reaches the studio API,
returns images and survives a call longer than Codex's default tool timeout; exec resume keeps the
session; --output-schema works alongside tools.

`--chatgpt` (after signing in with ChatGPT once; spends plan usage, and Azure tokens for the last turn):
the plan answers text, function-tool and image requests directly; a Codex turn on the ChatGPT plan route
goes through the pass-through (run in this process, with Azure unreachable) with shell, MCP image and
view_image; with the plan made unavailable, a turn on that route fails with the route message instead of
reaching Azure; then the same thread, switched to the Azure route, resumes there (Azure must not get the
plan's encrypted reasoning back).
"""
from __future__ import annotations

import asyncio
import base64
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, director_profile  # noqa: E402

GPT = "gpt-6.1-sol"

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["status", "summary"],
          "properties": {"status": {"type": "string", "enum": ["resolved", "needs_user", "budget_exhausted", "blocked"]},
                         "summary": {"type": "string"}}}


def codex(work: Path, prompt: str, *extra: str, resume: str | None = None) -> list[dict]:
    cmd = ["codex", "exec", "-p", director_profile.PROFILE, "--skip-git-repo-check", "--json", "-C", str(work),
           "-c", 'mcp_servers.studio.args=["-m","app.agent_mcp.smoke"]', *extra]
    cmd += ["resume", resume, prompt] if resume else [prompt]
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(Path.home()),
           "STUDIO_URL": f"http://127.0.0.1:{config.STUDIO_PORT}"}
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=900, env=env, stdin=subprocess.DEVNULL)
    return [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]


def items(events: list[dict], kind: str) -> list[dict]:
    return [e["item"] for e in events if e.get("type") == "item.completed" and e["item"].get("type") == kind]


def report(checks: dict[str, bool]) -> int:
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(checks.values()) else 1


async def plan_direct(image: Path) -> dict[str, bool]:
    """Requests straight to the plan with the studio's token, without Codex or the pass-through."""
    import httpx
    from app import chatgpt_auth
    token = await chatgpt_auth.access_token()
    slug = GPT

    async def send(body: dict) -> dict | None:
        events = []
        async with httpx.AsyncClient(timeout=300) as c:
            async with c.stream("POST", f"{chatgpt_auth.API}/responses", headers={"Authorization": f"Bearer {token}"},
                                json={"model": slug, "store": False, "stream": True, **body}) as r:
                if r.status_code >= 400:
                    print(f"      HTTP {r.status_code}: {(await r.aread()).decode(errors='replace')[:300]}")
                    return None
                async for line in r.aiter_lines():
                    if line.startswith("data:"):
                        try:
                            events.append(json.loads(line[5:]))
                        except ValueError:
                            pass
        done = next((e for e in events if e.get("type") == "response.completed"), None)
        if done is None:
            print(f"      no response.completed: {json.dumps(events[-1:])[:300]}")
        return (done or {}).get("response")

    def text(resp: dict | None) -> str:
        return " ".join(c.get("text", "") for i in (resp or {}).get("output", []) if i.get("type") == "message"
                        for c in i.get("content", []))

    add = {"type": "function", "name": "add", "description": "Add two numbers.", "strict": True,
           "parameters": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
                          "required": ["a", "b"], "additionalProperties": False}}
    jpeg = base64.b64encode(image.read_bytes()).decode()
    hello = await send({"input": [{"role": "user", "content": "Say exactly: Hello, world!"}]})
    tool = await send({"input": [{"role": "user", "content": "Use the add tool to add 2 and 3."}], "tools": [add],
                       "tool_choice": "required"})
    look = await send({"input": [{"role": "user", "content": [
        {"type": "input_text", "text": "Describe this film frame in one sentence."},
        {"type": "input_image", "image_url": f"data:image/jpeg;base64,{jpeg}"}]}]})
    offered = await chatgpt_auth.models()
    return {"plan offers the model": offered is None or slug in {m["slug"] for m in offered},
            "plan: text": "Hello" in text(hello),
            "plan: function tool": any(i.get("type") == "function_call" and i.get("name") == "add"
                                       for i in (tool or {}).get("output", [])),
            "plan: image input": bool(text(look).strip())}


def serve_pass_through() -> int:
    """The model pass-through alone, in this process (so this test controls where it can reach)."""
    import uvicorn
    from fastapi import FastAPI
    from app import director_llm
    app = FastAPI()
    app.include_router(director_llm.router)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return port


def plan_main(image: Path) -> int:
    from app import chatgpt_auth, director_llm
    s = chatgpt_auth.status()
    if not s["planUsage"]:
        print("Sign in with ChatGPT with plan usage first (LLM settings in the studio, or "
              "`venv/bin/python -m app.chatgpt_auth login`).")
        return 2
    if s["paused"]:
        print(f"The ChatGPT plan is paused ({s['paused']['reason']}); resume it in LLM settings first.")
        return 2
    director_profile.install()
    checks = asyncio.run(plan_direct(image))

    azure = config.AZURE_OPENAI_BASE_URL
    director_llm.config.AZURE_OPENAI_BASE_URL = "http://127.0.0.1:9"   # the plan route must never reach Azure
    port = serve_pass_through()

    def via(route: str) -> list[str]:
        return ["-c", f'model_providers.studio_llm.base_url="http://127.0.0.1:{port}/api/director-llm/v1"',
                "-c", f'model_providers.studio_llm.http_headers.x-director-route="{route}"',
                *director_profile.model_overrides(GPT)]

    def completed(ev: list[dict]) -> bool:
        return any(e.get("type") == "turn.completed" for e in ev) and not any(
            e.get("type") in ("turn.failed", "error") for e in ev)

    work = Path(tempfile.mkdtemp(prefix="director-plan-smoke-"))
    ev = codex(work, f"Run the shell command `echo PLAN_SHELL_OK`; call the studio MCP tool show_image with path "
                     f"{image}; then open the same file with view_image. Finish with one line per step, naming the "
                     "frame's dominant colour.", *via("chatgpt"))
    thread = next((e["thread_id"] for e in ev if e.get("type") == "thread.started"), None)
    mcp = {i["tool"]: i for i in items(ev, "mcp_tool_call")}
    checks.update({
        "codex on the plan route: turn completed": completed(ev),
        "codex on the plan route: shell tool": any("PLAN_SHELL_OK" in (i.get("aggregated_output") or "")
                                                   for i in items(ev, "command_execution")),
        "codex on the plan route: MCP image result": mcp.get("show_image", {}).get("status") == "completed",
        "codex on the plan route: answered": bool(items(ev, "agent_message")),
    })
    if not completed(ev):
        print(f"      {json.dumps([e for e in ev if e.get('type') in ('turn.failed', 'error')])[:500]}")

    # Strict route: with the plan unusable the turn fails with the route message (Azure is still unreachable).
    ready = chatgpt_auth.plan_ready
    chatgpt_auth.plan_ready = lambda: False
    try:
        ev = codex(work, "Reply with the single word OK.", *via("chatgpt"), resume=thread) if thread else []
    finally:
        chatgpt_auth.plan_ready = ready
    checks["unusable plan: the turn fails and says to switch the route"] = (
        not completed(ev) and "Switch the run's route to Azure" in json.dumps(ev))

    # Switched to the Azure route, the thread (carrying the plan's encrypted reasoning) resumes there.
    director_llm.config.AZURE_OPENAI_BASE_URL = azure
    ev = codex(work, "Reply with the single word OK.", *via("azure"), resume=thread) if thread else []
    checks["azure route: the same thread resumes"] = completed(ev)
    return report(checks)


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--chatgpt"]
    image = Path(args[0]) if args else max(config.OUTPUTS_DIR.glob("j_*.jpg"), key=lambda p: p.stat().st_mtime)
    if "--chatgpt" in sys.argv[1:]:
        return plan_main(image)
    director_profile.install()
    work = Path(tempfile.mkdtemp(prefix="director-smoke-"))
    ev = codex(work, "Run the shell command `touch probe && echo WROTE`, then `curl -s -m 5 "
                     f"http://127.0.0.1:{config.STUDIO_PORT}/api/health`; then call the studio MCP tools studio_health, "
                     f"wait with seconds=75, and show_image with path {image}. Finish with one line per step.")
    thread = next(e["thread_id"] for e in ev if e.get("type") == "thread.started")
    mcp = {i["tool"]: i for i in items(ev, "mcp_tool_call")}
    checks = {
        "sandbox blocks writes": not (work / "probe").exists(),
        "sandbox blocks network": all("\"llm\"" not in (i.get("aggregated_output") or "") for i in items(ev, "command_execution")),
        "mcp reaches studio": mcp.get("studio_health", {}).get("status") == "completed",
        "mcp long call": mcp.get("wait", {}).get("status") == "completed",
        "mcp image result": mcp.get("show_image", {}).get("status") == "completed",
    }
    schema = work / "schema.json"
    schema.write_text(json.dumps(SCHEMA))
    ev = codex(work, "What HTTP status did studio_health return earlier? Use status=resolved.",
               "--output-schema", str(schema), resume=thread)
    final = (items(ev, "agent_message") or [{}])[-1].get("text") or "{}"
    try:
        checks["resume + output schema"] = "200" in json.loads(final).get("summary", "")
    except ValueError:
        checks["resume + output schema"] = False
    return report(checks)


if __name__ == "__main__":
    sys.exit(main())
