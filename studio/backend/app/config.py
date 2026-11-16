"""Configuration: <repo>/.env (process env overrides) plus static studio constants."""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
STUDIO_DIR = BACKEND_DIR.parent
ENV_FILE = Path(os.environ.get("STUDIO_ENV_FILE", STUDIO_DIR.parent / ".env"))

# `workflows` (the ComfyUI graph builder) lives next to `app`.
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        values[key] = val
    return values


_FILE_ENV = _load_env_file(ENV_FILE)


def env(key: str, default: str = "") -> str:
    return os.environ.get(key, _FILE_ENV.get(key, default))


def env_flag(key: str, default: bool = False) -> bool:
    raw = env(key, "1" if default else "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


LLM_API_KEY = env("LLM_API_KEY")
LLM_MODEL = env("LLM_MODEL")
LLM_BASE_URL = env("LLM_BASE_URL", "http://127.0.0.1:8000/v1").rstrip("/")
LLM_ROOT_URL = LLM_BASE_URL[: -len("/v1")] if LLM_BASE_URL.endswith("/v1") else LLM_BASE_URL
GEMINI_API_KEY = env("GEMINI_API_KEY")
GEMINI_BASE_URL = env("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
AZURE_API_KEY = env("AZURE_API_KEY")
AZURE_OPENAI_BASE_URL = env("AZURE_OPENAI_BASE_URL").rstrip("/")

# OpenAI-compatible endpoints for the hosted models: (base URL, key).
PROVIDERS = {
    "gemini": (f"{GEMINI_BASE_URL}/openai", GEMINI_API_KEY),
    "azure": (AZURE_OPENAI_BASE_URL, AZURE_API_KEY),
}
# Hosted models selectable from the LLM status card ("qwen", the local vLLM model, is always there).
# efforts: reasoning_effort sent for each UI level; "off" is what a call without thinking sends (each
# model accepts a different set, measured against the endpoint). Quirks, also measured:
#   mct: wants max_completion_tokens instead of max_tokens; notemp: only the default temperature;
#   nostop: rejects `stop`; strict: honours json_schema for the planner's schema; video: the studio
#   can send it a reference video (Gemini's native API).
REMOTE_MODELS: tuple[dict, ...] = (
    {"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash", "provider": "gemini", "video": True,
     "efforts": {"off": "low", "low": "low", "medium": "medium", "high": "high"}},
    {"id": "gemini-3.5-flash", "label": "Gemini 3.5 Flash", "provider": "gemini", "video": True,
     "efforts": {"off": "low", "low": "low", "medium": "medium", "high": "high"}},
    {"id": "gpt-6.1-sol", "label": "GPT-6.1 Sol", "provider": "azure", "strict": True,
     "mct": True, "notemp": True, "nostop": True,
     "efforts": {"off": "low", "low": "low", "medium": "medium", "high": "high"}},
    {"id": "Kimi-K3.1-Pro", "label": "Kimi K3.1 Pro", "provider": "azure", "strict": True,
     "efforts": {"off": "none", "low": "low", "medium": "medium", "high": "high"}},
    {"id": "DeepSeek-V4.1-Flash-1017", "label": "DeepSeek V4.1 Flash", "provider": "azure", "strict": True,
     "efforts": {"off": "none", "low": "high", "medium": "high", "high": "max"}},
)
COMFY_URL = env("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
STUDIO_PORT = int(env("STUDIO_PORT", "8001"))
MOCK = env_flag("STUDIO_MOCK")
SLEEP_LLM_DURING_UPSCALE = env_flag("SLEEP_LLM_DURING_UPSCALE")
KEEP_WORK = env_flag("STUDIO_KEEP_WORK")
# Optional base URL of another studio sharing the GPU (e.g. http://127.0.0.1:8001): studio batch
# renders here wait while that studio has queued or running jobs.
YIELD_TO_URL = env("STUDIO_YIELD_TO").rstrip("/")

DATA_DIR = Path(env("STUDIO_DATA_DIR", str(STUDIO_DIR / "data")))
UPLOADS_DIR = DATA_DIR / "uploads"
OUTPUTS_DIR = DATA_DIR / "outputs"
WORK_DIR = DATA_DIR / "work"
DB_PATH = DATA_DIR / "studio.db"
FRONTEND_DIST = STUDIO_DIR / "frontend" / "dist"

FFMPEG = env("FFMPEG", "/usr/bin/ffmpeg")
FFPROBE = env("FFPROBE", "/usr/bin/ffprobe")
FONT_FILE = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

MAX_UPLOAD_BYTES = 500 * 1024 * 1024

FPS = 24
ASPECT_RATIOS = ["auto", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"]
DRAFT_SIZES: dict[str, tuple[int, int]] = {
    "21:9": (1504, 640),
    "16:9": (1344, 768),
    "4:3": (1152, 864),
    "1:1": (992, 992),
    "3:4": (864, 1152),
    "9:16": (768, 1344),
}
LEGAL_FRAMES = [124 + 17 * k for k in range(15)]  # 124 .. 362
DURATION_RANGE = (5, 15)
QUALITIES = [
    {"id": "fast", "label": "Fast", "steps": 8},
    {"id": "standard", "label": "Standard", "steps": 20},
    {"id": "high", "label": "High", "steps": 28},
]
QUALITY_STEPS = {q["id"]: q["steps"] for q in QUALITIES}
CREATIVITY = ["restrained", "balanced", "bold", "extreme"]
MUSIC = ["auto", "none"]
SHOT_MODES = ["auto", "writer"]
STYLES_FILE = BACKEND_DIR / "workflows" / "styles.json"
DEFAULT_STYLE = "commercial"


def styles() -> list[dict[str, str]]:
    """Prompt-enhancer styles (director profiles) without their notes, for the UI."""
    try:
        data = json.loads(STYLES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [{"id": s["id"], "label": s["label"], "description": s.get("description", "")} for s in data]
LIMITS = {"images": 9, "videos": 3, "audios": 3, "total": 12, "prompt_chars": 7000, "takes": 4}
REF_MEDIA_SECONDS = (2.0, 15.0)  # per video/audio reference
REF_MEDIA_TOTAL_SECONDS = 15.0  # per type
UPSCALE_RESOLUTIONS = ["1080p", "2k"]

# Upscale window geometry for the IC upscaler.
UPSCALE_WINDOW = 124
UPSCALE_MIN_FRAMES = 113

# Target sizes used by mock upscales (real upscales report whatever ComfyUI produced).
UPSCALE_SIZES: dict[str, dict[str, tuple[int, int]]] = {
    "1080p": {
        "21:9": (2560, 1080), "16:9": (1920, 1080), "4:3": (1440, 1080),
        "1:1": (1080, 1080), "3:4": (1080, 1440), "9:16": (1080, 1920),
    },
    "2k": {
        "21:9": (3440, 1440), "16:9": (2560, 1440), "4:3": (1920, 1440),
        "1:1": (1440, 1440), "3:4": (1440, 1920), "9:16": (1440, 2560),
    },
}


def ensure_dirs() -> None:
    for d in (UPLOADS_DIR, OUTPUTS_DIR, WORK_DIR):
        d.mkdir(parents=True, exist_ok=True)


def setup_logging() -> None:
    level = env("STUDIO_LOG_LEVEL", "INFO").upper()
    root = logging.getLogger()
    if not any(getattr(h, "_studio", False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        handler._studio = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "websockets", "aiosqlite"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
