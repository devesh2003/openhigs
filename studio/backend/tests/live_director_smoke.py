"""Live smoke test of the Director's Codex harness (not part of the unit suite; spends Azure tokens).

    venv/bin/python tests/live_director_smoke.py [image.jpg]

Checks: Codex on the director profile reaches the hosted model; the shell sandbox blocks writes and
network; view_image works; the studio MCP server (run outside the sandbox) reaches the studio API,
returns images and survives a call longer than Codex's default tool timeout; exec resume keeps the
session; --output-schema works alongside tools.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, director_profile  # noqa: E402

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


def main() -> int:
    director_profile.install()
    image = Path(sys.argv[1]) if len(sys.argv) > 1 else max(config.OUTPUTS_DIR.glob("j_*.jpg"), key=lambda p: p.stat().st_mtime)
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
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
