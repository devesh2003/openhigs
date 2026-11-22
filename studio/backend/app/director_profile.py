"""The Codex CLI profile the Director agent runs under (`codex exec -p director`).

    python -m app.director_profile install     # writes ~/.codex/director.config.toml

The profile pins the agent to the hosted model, a read-only shell sandbox (search and read, no
writes, no network), the studio MCP server as its only way to change anything, and turns off
every Codex feature that reaches outside the studio. Per-run values (the scoped agent token, the
project, the run folder) reach the MCP server through `env_vars`, set by the runner.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from . import chatgpt_auth, config

PROFILE = "director"
DIRECTOR_DIR = config.BACKEND_DIR / "director"
WORKSPACES = Path(config.env("DIRECTOR_HOME", str(Path.home() / "director")))
DEFAULT_MODEL = config.env("DIRECTOR_MODEL", "gpt-6.1-sol")
LOCAL_MODEL = config.LLM_MODEL or "qwen3.8-27b-abliterated"
MCP_ENV = ("STUDIO_URL", "STUDIO_AGENT_TOKEN", "STUDIO_PROJECT_ID", "STUDIO_RUN_DIR", "STUDIO_DATA_DIR", "STUDIO_ENV_FILE",
           "STUDIO_DIRECTOR_VISION")


# The models a run can use (all speak the Responses API with tools). Every model goes through one Codex
# provider, the studio's pass-through (app/director_llm.py), because Codex will not change a thread's
# provider on resume: so a run can switch model between turns. `upstream` is where the pass-through sends
# it. Text-only models get frames as local vision-model descriptions (STUDIO_DIRECTOR_VISION=0).
# `routes`: where else the run may send the model, chosen per run and changeable between turns; the
# `chatgpt` route is the signed-in ChatGPT plan (app/chatgpt_auth.py), with no fallback to Azure.
PROVIDER = "studio_llm"
ROUTES = {"azure": "Azure", "chatgpt": "ChatGPT plan"}
DEFAULT_ROUTE = "azure"
MODELS: tuple[dict, ...] = (
    {"id": "gpt-6.1-sol", "label": "GPT-6.1 Sol", "upstream": "azure", "routes": ("azure", "chatgpt"), "vision": True,
     "context": 272000, "compact": 150000, "effort": "medium", "note": "Azure or your ChatGPT plan; sees frames"},
    {"id": "Kimi-K3.1-Pro", "label": "Kimi K3.1 Pro", "upstream": "azure_compat", "vision": False,
     "context": 200000, "compact": 160000, "effort": None, "note": "Azure; frames described by local Qwen VL"},
    {"id": "DeepSeek-V4.1-Flash-1017", "label": "DeepSeek V4.1 Flash", "upstream": "azure_compat", "vision": False,
     "context": 128000, "compact": 100000, "effort": None, "note": "Azure; frames described by local Qwen VL"},
    {"id": LOCAL_MODEL, "label": "Qwen 3.8 27B (local)", "upstream": "local", "vision": True,
     "context": 65536, "compact": 52000, "effort": None, "note": "This GPU; no rate limits, slower, 64k context"},
)


def model(model_id: str | None) -> dict:
    spec = next((m for m in MODELS if m["id"] == (model_id or DEFAULT_MODEL)), None)
    if spec is None:
        raise ValueError(f"unknown Director model {model_id!r}")
    return spec


def model_overrides(model_id: str | None, provider: str = PROVIDER) -> list[str]:
    """`codex exec` flags that point one run at a model (the profile's own model is the default)."""
    m = model(model_id)
    out = ["-m", m["id"], "-c", f'model_provider="{provider}"', "-c", f"model_context_window={m['context']}",
           "-c", f"model_auto_compact_token_limit={m['compact']}"]
    if m["effort"]:
        out += ["-c", f'model_reasoning_effort="{m["effort"]}"']
    return out


def upstream(m: dict, route: str | None) -> str:
    """Where the pass-through sends the model on this route (ValueError when the model has no such route)."""
    routes = m.get("routes", ())
    if not route or (route == DEFAULT_ROUTE and route not in routes):
        return m["upstream"]   # models without routes go where they always go
    if route not in routes:
        raise ValueError(f"{m['label']} has no {ROUTES.get(route, route)} route")
    return route


def unavailable(m: dict, route: str | None = None) -> str | None:
    """Why a model (on a route) cannot take a run now, or None."""
    up = upstream(m, route)
    if up.startswith("azure"):
        return None if config.AZURE_OPENAI_BASE_URL and config.AZURE_API_KEY else "no Azure key in .env"
    if up == "local":
        return None if config.LLM_BASE_URL else "no local LLM configured"
    s = chatgpt_auth.status()
    if not s["signedIn"]:
        return s["needsSignIn"] or "sign in with ChatGPT first (LLM settings)"
    if not s["planUsage"]:
        return "ChatGPT plan usage was not granted at sign-in"
    if s["paused"]:
        return f"ChatGPT plan paused: {s['paused']['reason']} (resume it in LLM settings)"
    slugs = chatgpt_auth.cached_slugs()
    if slugs is not None and m["id"] not in slugs:
        return f"{m['id']} is not offered to this ChatGPT account"
    return None


def available_models() -> list[dict]:
    out = []
    for m in MODELS:
        why = unavailable(m)
        routes = [{"id": r, "label": ROUTES[r], "reason": (w := unavailable(m, r)), "available": w is None}
                  for r in m.get("routes", ())]
        out.append({**{k: m[k] for k in ("id", "label", "vision", "note")}, "available": why is None,
                    "reason": why, "routes": routes, "default": m["id"] == DEFAULT_MODEL})
    return out


def codex_home() -> Path:
    return Path(config.env("CODEX_HOME", str(Path.home() / ".codex")))


def _q(s: str) -> str:
    return json.dumps(str(s))


def render(model: str = DEFAULT_MODEL) -> str:
    home = codex_home()
    python = Path(sys.executable)
    local = model == LOCAL_MODEL
    provider = PROVIDER
    return f"""# Codex profile for the studio Director agent. Generated by app/director_profile.py; edits are overwritten.
model = {_q(model)}
model_provider = {_q(provider)}
model_catalog_json = {_q(home / "director-models.json")}
model_context_window = {65536 if local else 272000}
model_auto_compact_token_limit = {52000 if local else 150000}
sandbox_mode = "read-only"
approval_policy = "never"
web_search = "disabled"

[model_providers.studio_azure]
name = "Azure OpenAI (Director)"
base_url = {_q(config.AZURE_OPENAI_BASE_URL)}
wire_api = "responses"
supports_websockets = false

[model_providers.studio_azure.auth]
command = "/bin/bash"
args = ["-c", {_q(f'source {config.ENV_FILE} && printf "%s" "$AZURE_API_KEY"')}]
refresh_interval_ms = 0

[model_providers.studio_llm]
name = "Director models via the studio (Azure GPT, Kimi, DeepSeek; GPT on the ChatGPT plan; local Qwen)"
base_url = "http://127.0.0.1:{config.STUDIO_PORT}/api/director-llm/v1"
wire_api = "responses"
supports_websockets = false

[model_providers.studio_llm.capabilities]
remote_compaction = "unsupported"

[model_providers.studio_llm.auth]
command = "/bin/bash"
args = ["-c", "printf local"]
refresh_interval_ms = 0

[model_providers.studio_local]
name = "Local Qwen vLLM (Director fallback)"
base_url = {_q(config.LLM_BASE_URL)}
wire_api = "responses"
supports_websockets = false

[model_providers.studio_local.capabilities]
remote_compaction = "unsupported"

[model_providers.studio_local.auth]
command = "/bin/bash"
args = ["-c", {_q(f'source {config.ENV_FILE} && printf "%s" "$LLM_API_KEY"')}]
refresh_interval_ms = 0

[features]
view_image = true
image_generation = false
browser_use = false
browser_use_external = false
computer_use = false
apps = false
memories = false

[shell_environment_policy]
inherit = "core"
exclude = ["*KEY*", "*TOKEN*", "*SECRET*", "*PASSWORD*"]

[mcp_servers.studio]
command = {_q(python)}
args = ["-m", "app.agent_mcp.server"]
cwd = {_q(config.BACKEND_DIR)}
startup_timeout_sec = 30
tool_timeout_sec = 1800
default_tools_approval_mode = "approve"
env_vars = {json.dumps(list(MCP_ENV))}
"""


def install(model: str = DEFAULT_MODEL) -> Path:
    home = codex_home()
    home.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(DIRECTOR_DIR / "models.json", home / "director-models.json")
    path = home / f"{PROFILE}.config.toml"
    path.write_text(render(model))
    path.chmod(0o600)
    return path


if __name__ == "__main__":
    if sys.argv[1:2] == ["install"]:
        print(install(*(sys.argv[2:3] or [])))
    else:
        print(render())
