"""Document shapes (cinematic-studios.md section 4) as plain dicts, with defaults and override resolution."""
from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

FPS = 24
TRAINED_MIN_FRAMES = 124
TRAINED_MAX_FRAMES = 362

# The aspects the draft canvas table and the IC upscaler both know.
ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
POLICIES = ("auto", "fixed", "max")
SEAMS = ("cut-only", "allow-in-shot")
# cuts: shots are camera cuts and clips split at them. continuous: the scene is one unbroken take whose
# shots are beats joined by camera moves, and every clip opens on the previous take's last frames.
CONTINUITY = ("cuts", "continuous")
# per clip: "continue" opens the clip on the previous clip's last frames even at a camera cut
JOINS = ("auto", "continue")
TIERS = ("native", "draft", "rough")
MASTER_TARGETS = ("none", "1080p", "2k")
SUBJECT_KINDS = ("character", "product", "location", "prop", "style", "motion")
MUSIC_MODES = ("h3", "none")
QUALITIES = ("fast", "standard", "high")
# (text-only clip, clip with references or anchored frames). Fast on a text-only clip uses the
# turbo LoRA at 8 steps; with references it stays off the LoRA, which barely applies them.
QUALITY_STEPS = {"fast": (8, 12), "standard": (20, 25), "high": (30, 35)}
# sampling.hyperflow: the HyperFlow 8-step LoRA on every clip without guides, references included
# (opt-in while it is being measured on swaps).
HYPERFLOW_STEPS = 8


def is_continuous(cfg: dict[str, Any]) -> bool:
    return cfg["clip"].get("continuity") == "continuous"


def sampling_plan(cfg: dict[str, Any], has_refs: bool, has_guides: bool) -> tuple[int, bool, str]:
    """(steps, turbo, quality) for a clip under a resolved config."""
    s = cfg["sampling"]
    quality = s.get("quality") or "standard"
    if s.get("hyperflow") and not has_guides:
        return (int(s["steps"]) if s.get("steps") else HYPERFLOW_STEPS), True, "fast"
    if s.get("turbo") and quality == "standard":
        quality = "fast"
    turbo = quality == "fast" and not has_refs and not has_guides
    plain, conditioned = QUALITY_STEPS[quality]
    steps = int(s["steps"]) if s.get("steps") else (plain if not (has_refs or has_guides) else conditioned)
    return steps, turbo and not s.get("steps"), quality
DIALOGUE_LANGUAGES = ("English", "Chinese", "Japanese", "Korean", "Spanish", "French", "German",
                      "Portuguese", "Italian", "Russian", "Arabic", "Hindi")

DEFAULT_CONFIG: dict[str, Any] = {
    "clip": {
        "policy": "auto",
        "targetS": 10.125,
        "minS": 5.167,
        "maxS": 15.083,
        "allowOutsideTrained": False,
        "seams": "cut-only",
        "continuity": "cuts",
        "join": "auto",
        "overlapFrames": 22,
        "maxChainDepth": 3,
    },
    "output": {"aspect": "16:9", "tier": "native"},
    # quality picks the steps unless `steps` is set (see QUALITY_STEPS); `turbo` is the legacy spelling of fast.
    "sampling": {"quality": "standard", "steps": None, "turbo": False},
    "takes": 2,
    "master": {"target": "none"},
    # a style LoRA from ComfyUI's models/loras (see app/loras.py); name None = none
    "lora": {"name": None, "strength": 1.0},
}

LOOK_FIELDS = ("director", "genre", "era", "tempo", "cameraBody", "lens", "aperture", "lighting", "palette")
DEFAULT_LOOK: dict[str, Any] = {**{f: "auto" for f in LOOK_FIELDS}, "focalMm": None, "paletteHex": []}

DEFAULT_AUDIO: dict[str, Any] = {
    "soundscape": "auto",      # "auto" or the user's own 1-4 sentences
    "music": "h3",             # h3 = H3 scores the clip; none = non_diegetic_music: N/A
    "musicNote": "",           # optional direction for the score
    "language": "English",     # language of locked dialogue lines
}

HANDLE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MENTION_RE = re.compile(r"@([A-Za-z0-9][A-Za-z0-9_-]{0,31})")


def deep_merge(base: dict[str, Any], over: dict[str, Any] | None) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def prune_overrides(over: dict[str, Any] | None) -> dict[str, Any]:
    """Drop None leaves and empty dicts, so 'reset to project' is a null in a PATCH."""
    out: dict[str, Any] = {}
    for k, v in (over or {}).items():
        if isinstance(v, dict):
            v = prune_overrides(v)
            if v:
                out[k] = v
        elif v is not None:
            out[k] = v
    return out


def resolve_config(project: dict[str, Any], scene: dict[str, Any] | None = None,
                   clip: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = deep_merge(DEFAULT_CONFIG, project.get("config"))
    if scene:
        cfg = deep_merge(cfg, scene.get("configOverrides"))
    if clip:
        cfg = deep_merge(cfg, clip.get("configOverrides"))
    return validate_config(cfg)


def resolve_look(project: dict[str, Any], scene: dict[str, Any] | None = None) -> dict[str, Any]:
    look = deep_merge(DEFAULT_LOOK, project.get("look"))
    if scene:
        look = deep_merge(look, prune_overrides(scene.get("lookOverrides")))
    return look


def resolve_audio(project: dict[str, Any]) -> dict[str, Any]:
    return deep_merge(DEFAULT_AUDIO, project.get("audio"))


class ConfigError(ValueError):
    pass


def validate_config(cfg: dict[str, Any]) -> dict[str, Any]:
    c, o, s = cfg["clip"], cfg["output"], cfg["sampling"]
    if c["policy"] not in POLICIES:
        raise ConfigError(f"clip.policy must be one of {POLICIES}")
    if c["seams"] not in SEAMS:
        raise ConfigError(f"clip.seams must be one of {SEAMS}")
    if c.get("continuity", "cuts") not in CONTINUITY:
        raise ConfigError(f"clip.continuity must be one of {CONTINUITY}")
    if c.get("join", "auto") not in JOINS:
        raise ConfigError(f"clip.join must be one of {JOINS}")
    for key in ("targetS", "minS", "maxS"):
        if not isinstance(c[key], (int, float)) or not 0.2 <= float(c[key]) <= 60:
            raise ConfigError(f"clip.{key} must be a number of seconds")
    if c["minS"] > c["maxS"]:
        raise ConfigError("clip.minS must not exceed clip.maxS")
    ov = int(c["overlapFrames"])
    if ov < 5 or ov % 17 != 5 or ov > 107:
        raise ConfigError("clip.overlapFrames must be on the 17k+5 grid (5, 22, 39, ...)")
    if not 1 <= int(c["maxChainDepth"]) <= 10:
        raise ConfigError("clip.maxChainDepth must be 1-10")
    if o["aspect"] not in ASPECTS:
        raise ConfigError(f"output.aspect must be one of {ASPECTS}")
    if o.get("tier", "native") not in TIERS:
        raise ConfigError(f"output.tier must be one of {TIERS}")
    if (s.get("quality") or "standard") not in QUALITIES:
        raise ConfigError(f"sampling.quality must be one of {QUALITIES}")
    if s.get("steps") is not None and not 4 <= int(s["steps"]) <= 50:
        raise ConfigError("sampling.steps must be 4-50")
    if not isinstance(s.get("hyperflow", False), bool):
        raise ConfigError("sampling.hyperflow is true or false")
    if not 1 <= int(cfg["takes"]) <= 8:
        raise ConfigError("takes must be 1-8")
    if cfg["master"]["target"] not in MASTER_TARGETS:
        raise ConfigError(f"master.target must be one of {MASTER_TARGETS}")
    lora = cfg.get("lora") or {}
    if lora.get("name") is not None and not isinstance(lora["name"], str):
        raise ConfigError("lora.name must be a LoRA file name or null")
    if not 0.0 <= float(lora.get("strength", 1.0)) <= 2.0:
        raise ConfigError("lora.strength must be 0-2")
    return cfg


LINE_MARKERS = ("speaks", "narrates")


def clean_handle(raw: str) -> str:
    """Accents are transliterated ("émile" -> "emile"); other characters become "-"."""
    ascii_ = unicodedata.normalize("NFKD", (raw or "").strip().lstrip("@")).encode("ascii", "ignore").decode()
    h = re.sub(r"[^a-z0-9_-]+", "-", ascii_.lower()).strip("-_")[:32].strip("-_")
    if not HANDLE_RE.match(h or ""):
        raise ConfigError("Handles need a letter or digit first and only letters, digits, - or _.")
    if h in LINE_MARKERS:
        raise ConfigError(f"@{h} is reserved for locked lines (@{h}(\"...\")); pick another handle.")
    return h


def mentions(text: str) -> list[str]:
    """@handles in order of first appearance, lowercased; @speaks and @narrates are line markers,
    not handles."""
    seen: list[str] = []
    for m in MENTION_RE.finditer(text or ""):
        h = m.group(1).lower()
        if h not in LINE_MARKERS and h not in seen:
            seen.append(h)
    return seen


LOCKED_RE = re.compile(r'@(speaks|narrates)\("(.*?)"\)', re.S)
SPEAKER_BEFORE_RE = re.compile(r"@([A-Za-z0-9][A-Za-z0-9_-]{0,31})[^@]{0,40}$")


def locked_lines(prompt: str) -> list[dict[str, Any]]:
    """@speaks("...") and @narrates("...") lines from a scene prompt, verbatim, in order. A spoken
    line takes the @handle written just before it (if any) as its speaker; a narrated line is an
    off-screen voice-over with no speaker."""
    out: list[dict[str, Any]] = []
    for m in LOCKED_RE.finditer(prompt or ""):
        if m.group(1) == "narrates":
            out.append({"line": m.group(2), "speaker": None, "voiceover": True})
            continue
        before = SPEAKER_BEFORE_RE.search(prompt[: m.start()])
        speaker = before.group(1).lower() if before and before.group(1).lower() not in LINE_MARKERS else None
        out.append({"line": m.group(2), "speaker": speaker})
    return out


def new_project(pid: str, name: str) -> dict[str, Any]:
    return {"id": pid, "name": name, "config": {}, "look": {}, "audio": {}, "resolvedLook": {}}


def new_subject(sid: str, project_id: str, handle: str, kind: str) -> dict[str, Any]:
    return {"id": sid, "project_id": project_id, "handle": handle, "kind": kind, "descriptor": "",
            "details": "", "assets": [], "voice": None, "pinned": False, "tags": []}


def new_scene(sid: str, project_id: str, idx: int, title: str) -> dict[str, Any]:
    return {"id": sid, "project_id": project_id, "idx": idx, "title": title, "prompt": "",
            "durationS": 20.0, "configOverrides": {}, "lookOverrides": {}, "shots": [],
            "plan": None, "sequence": [], "cut": None, "compiled": None}
