"""Build ComfyUI API-format prompts for H3 Studio from the JSON templates beside this file.

Pure stdlib: the backend never imports ComfyUI. Every public function deep-copies a template,
patches inputs by node id and returns ``(api_prompt, output_node_ids)``.

    build_draft(p)   -> draft_ir.json (enhance=True, OpenH3-IR writes the brief)
                        draft_raw.json (enhance=False, core MiniMax H3 nodes only)
    build_upscale(p) -> upscale_ic.json (Open-H3 Regenerate 2K IC refinement of one 124f window)
    build_clip(p)    -> draft_raw.json with a ready-made brief and MiniMaxH3AddGuide frame anchors
                        (one cinematic-studio clip)

Invalid requests raise ValueError with a message meant for the job's error field.
"""
from __future__ import annotations

import copy
import json
import math
import os
import random
import re
from pathlib import Path

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

FPS = 24
ASPECTS = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
CREATIVITY = ("restrained", "balanced", "bold", "extreme")
QUALITY_STEPS = {"fast": 8, "standard": 20, "high": 28}
MAX_SHOTS = 10
MAX_REFS = {"images": 9, "videos": 3, "audios": 3}
MAX_TRAY_FILES = 12
# OpenH3-IR tray roles per kind (ComfyUI-OpenH3-IR tray.py); the first is what an unset role means.
REF_ROLES = {
    "images": ("subject", "environment", "style", "placed_subject", "replacement_subject", "storyboard"),
    "videos": ("subject", "structure", "edit_source", "continuation_source"),
    "audios": ("bgm", "music_style", "beat_reference", "sfx", "voice_timbre"),
}
SWAP_ROLES = ("placed_subject", "replacement_subject")

TURBO_LORA_STRENGTH = 1.0
# Few-step LoRAs: the reference model's own turbo for ref2va, HyperFlow (built for text and first/last
# frame jobs) for fl2va; the ref2v turbo on the frames model rendered softer in the overnight A/B.
TURBO_LORA_REF2VA = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"
TURBO_LORA_FL2VA = "minimax_h3_hyperflow_8step_v1.0_comfyui_pruned_bf16.safetensors"
# HyperFlow is one file for t2va, fl2va and ref2va (upstream loads it onto the reference transformer
# for ref2va); its trained 8-step grid, video shift included, replaces the scheduler on ref2va clips.
HYPERFLOW_SIGMAS = "1.0, 0.9939097854, 0.9842874953, 0.9660637197, 0.9230769231, 0.8349423898, 0.6968520491, 0.4687533149, 0.0"
HYPERFLOW_STEPS = 8
BRIEF_SEED_MAX = 0xFFFFFFFFFFFFFF      # OpenH3IRCompile.seed max
NOISE_SEED_MAX = 0xFFFFFFFFFFFFFFFF    # RandomNoise.noise_seed max

DIT_REF2VA = "minimax_h3_ref2va_pruned_fp8_scaled.safetensors"
DIT_FL2VA = "minimax_h3_fl2va_pruned_fp8_scaled.safetensors"

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILE = str(REPO_ROOT / ".env")
DEFAULT_COMFY_USER_DIR = str(REPO_ROOT / "ComfyUI" / "user" / "default")
DEFAULT_LLM_URL = "http://127.0.0.1:8000/v1"
DEFAULT_LLM_MODEL = "qwen3.8-27b-abliterated"
# Where OpenH3-IR reads endpoint credentials (they are deliberately not a widget value).
OPENH3IR_KEY_STORE = ("openh3ir", "llm", "keys.json")

IC_FRAMES = 124
# Computed (W, H) per draft aspect: "1080p" = 1088 rows on the short edge, "2k" = 1440.
# OpenH3RegenFinish crops 1088 -> 1080 on the short edge of non-square outputs.
UPSCALE_TARGETS = {
    "16:9": {"1080p": (1920, 1088), "2k": (2560, 1440)},
    "9:16": {"1080p": (1088, 1920), "2k": (1440, 2560)},
    "4:3": {"1080p": (1440, 1088), "2k": (1920, 1440)},
    "3:4": {"1080p": (1088, 1440), "2k": (1440, 1920)},
    "1:1": {"1080p": (1088, 1088), "2k": (1440, 1440)},
    "21:9": {"1080p": (2560, 1088), "2k": (3392, 1440)},
}

# Draft-graph node ids (both draft templates share the render half).
_D_LORA, _D_NOISE, _D_GUIDER, _D_SCHED, _D_SAMPLER = "10", "11", "12", "14", "15"
_D_SAVE, _D_BRIEF = "18", "19"
# draft_ir.json
_IR_SETUP, _IR_MEDIA, _IR_MAIN = "1", "2", "3"
_IR_DIRECTOR = "90"  # added only when a style is chosen
# draft_raw.json
_RAW_UNET, _RAW_VAE, _RAW_AUDIO_VAE = "1", "3", "4"
_RAW_REF2VA, _RAW_I2V, _RAW_START, _RAW_END, _RAW_PROMPT = "5", "6", "7", "8", "9"
# upscale_ic.json
_UP_LOAD, _UP_DRAFT, _UP_PROMPT, _UP_COND = "1", "2", "10", "11"
_UP_UPSCALE, _UP_NOISE, _UP_FINISH, _UP_SAVE = "14", "17", "22", "23"
# build_clip guide nodes: loader str(160 + i), MiniMaxH3AddGuide str(180 + i).
_GUIDE_LOADER_BASE, _GUIDE_NODE_BASE = 160, 180
# Style LoRAs chained after the turbo LoRA slot: str(30 + i).
_STYLE_LORA_BASE, MAX_STYLE_LORAS = 30, 4
MAX_GUIDES = _GUIDE_NODE_BASE - _GUIDE_LOADER_BASE
GUIDE_KINDS = ("video", "image")
CLIP_MODES = ("ref2va", "fl2va")

_TEMPLATE_CACHE: dict[str, dict] = {}

STYLES_FILE = Path(__file__).resolve().parent / "styles.json"
DEFAULT_STYLE = "commercial"
# Professional multi-shot counts for shots="auto", by clip length (upper bound in seconds, shots).
# Keeps every shot >= ~1.7 s, above OpenH3-IR's 1.2 s minimum hold.
AUTO_SHOTS = ((5.5, 3), (8.2, 4), (11.0, 5), (float("inf"), 6))

_SPEAKS_OPEN = '@speaks("'
_SPEAKS_CLOSE = '")'
_MENTION = re.compile(r"@([\w-]+)", re.UNICODE)
_LABEL_BAD = re.compile(r"[^A-Za-z0-9-]+")


# --------------------------------------------------------------------------- public API

def build_draft(p: dict) -> tuple[dict, dict]:
    """A 768p-class draft render. enhance=True compiles a brief with OpenH3-IR first."""
    if p.get("enhance"):
        return _build_draft_ir(p)
    return _build_draft_raw(p)


def build_upscale(p: dict) -> tuple[dict, dict]:
    """IC 2K refinement of one 124-frame / 24 fps draft window (an mp4 in ComfyUI's input dir)."""
    video = _require_str(p, "video")
    resolution = str(p.get("resolution") or "").lower()
    width, height = _draft_size(p)
    aspect = _nearest_aspect(width, height)
    if resolution not in UPSCALE_TARGETS[aspect]:
        raise ValueError(f"resolution must be one of {sorted(UPSCALE_TARGETS[aspect])}, got {p.get('resolution')!r}")
    target_w, target_h = UPSCALE_TARGETS[aspect][resolution]

    g = _template("upscale_ic.json")
    g[_UP_LOAD]["inputs"]["video"] = video
    draft = g[_UP_DRAFT]["inputs"]
    draft["target_width"], draft["target_height"] = width, height
    draft["frame_count"] = IC_FRAMES
    g[_UP_PROMPT]["inputs"]["caption"] = str(p.get("brief") or "")
    for nid in (_UP_COND, _UP_UPSCALE):
        g[nid]["inputs"]["width"], g[nid]["inputs"]["height"] = target_w, target_h
    g[_UP_COND]["inputs"]["length"] = IC_FRAMES
    g[_UP_FINISH]["inputs"]["frame_count"] = IC_FRAMES
    g[_UP_NOISE]["inputs"]["noise_seed"] = _noise_seed(p)
    g[_UP_SAVE]["inputs"]["filename_prefix"] = _output_prefix(p)
    return g, {"video": _UP_SAVE}


def build_clip(p: dict) -> tuple[dict, dict]:
    """One cinematic-studio clip on the core H3 nodes (draft_raw.json).

    `brief` is the final H3 prompt, used verbatim. mode 'ref2va' renders from references
    (images / videos / audios); 'fl2va' takes none. `guides` anchor frames or clips of earlier
    renders at `frame_idx` (negative counts from the end) through chained MiniMaxH3AddGuide nodes.
    turbo (the HyperFlow 8-step LoRA) is only allowed without guides; on ref2va at 8 steps it samples
    on HyperFlow's own sigma grid.
    """
    brief = _require_str(p, "brief")
    mode = _choice(p.get("mode"), CLIP_MODES, "mode")
    frames = _frames(p)
    width, height = _draft_size(p)
    try:
        steps = int(p["steps"])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"steps is a required integer, got {p.get('steps')!r}") from None
    if steps < 1:
        raise ValueError(f"steps must be >= 1, got {steps}")
    turbo = bool(p.get("turbo"))
    refs = _refs(p)
    guides = _guides(p, frames)
    ref_image_size = p.get("ref_image_size")
    if ref_image_size:
        _choice(ref_image_size, ("match", "max"), "ref_image_size")

    if turbo and guides:
        raise ValueError("turbo is only available for clips without guides")

    g = _template("draft_raw.json")
    g[_RAW_PROMPT]["inputs"]["value"] = brief

    if mode == "ref2va":
        if not any(refs.values()):
            raise ValueError("ref2va needs at least one reference picture, clip or sound")
        files = sum(len(refs[k]) for k in refs) + sum(1 for r in refs["videos"] if r["audio"])
        if files > MAX_TRAY_FILES:
            raise ValueError(f"H3 takes at most {MAX_TRAY_FILES} reference files (a clip with its soundtrack "
                             f"counts as two), got {files}")
        cond = _RAW_REF2VA
        g[_RAW_UNET]["inputs"]["unet_name"] = DIT_REF2VA
        for nid in (_RAW_I2V, _RAW_START, _RAW_END):
            del g[nid]
        _add_ref_loaders(g, refs)
        if ref_image_size:
            g[cond]["inputs"]["ref_image_size"] = ref_image_size
    else:
        if any(refs.values()):
            raise ValueError("fl2va takes no reference pictures, clips or sounds; use mode ref2va")
        cond = _RAW_I2V
        g[_RAW_UNET]["inputs"]["unet_name"] = DIT_FL2VA
        for nid in (_RAW_REF2VA, _RAW_START, _RAW_END):
            del g[nid]

    c = g[cond]["inputs"]
    c["width"], c["height"], c["length"] = width, height, frames

    positive = [cond, 0]
    for i, guide in enumerate(guides):
        loader, node = str(_GUIDE_LOADER_BASE + i), str(_GUIDE_NODE_BASE + i)
        if guide["kind"] == "video":
            g[loader] = {"class_type": "VHS_LoadVideo", "_meta": {"title": f"Guide clip {i + 1}"},
                         "inputs": {"video": guide["file"], "force_rate": FPS, "custom_width": 0,
                                    "custom_height": 0, "frame_load_cap": guide["frames"],
                                    "skip_first_frames": 0, "select_every_nth": 1, "format": "None"}}
        else:
            g[loader] = {"class_type": "LoadImage", "_meta": {"title": f"Guide image {i + 1}"},
                         "inputs": {"image": guide["file"]}}
        inputs = {"positive": positive, "vae": [_RAW_VAE, 0], "latent": [cond, 1],
                  "image": [loader, 0], "frame_idx": guide["frame_idx"]}
        if guide["audio"]:
            inputs["audio_vae"] = [_RAW_AUDIO_VAE, 0]
            inputs["audio"] = [loader, 2]
        g[node] = {"class_type": "MiniMaxH3AddGuide",
                   "_meta": {"title": f"Guide {i + 1} at frame {guide['frame_idx']}"}, "inputs": inputs}
        positive = [node, 0]

    g[_D_GUIDER]["inputs"]["conditioning"] = positive
    g[_D_SAMPLER]["inputs"]["latent_image"] = [cond, 1]
    if turbo:
        g[_D_LORA]["inputs"]["strength_model"] = TURBO_LORA_STRENGTH
        g[_D_LORA]["inputs"]["lora_name"] = TURBO_LORA_FL2VA
    else:
        _bypass(g, _D_LORA, [_RAW_UNET, 0])
    g[_D_SCHED]["inputs"]["steps"] = steps
    if turbo and mode == "ref2va" and steps == HYPERFLOW_STEPS:
        g[_D_SCHED] = {"class_type": "ManualSigmas", "_meta": {"title": "HyperFlow 8-step sigmas"},
                       "inputs": {"sigmas": HYPERFLOW_SIGMAS}}
    g[_D_NOISE]["inputs"]["noise_seed"] = _noise_seed(p)
    g[_D_SAVE]["inputs"]["filename_prefix"] = _output_prefix(p)
    _add_style_loras(g, p)
    return g, {"video": _D_SAVE, "brief": _D_BRIEF}


INPAINT_PATCH = "minimax_h3_fun_controlnet_union_2.0_pruned_int8_convrot.safetensors"
# build_inpaint nodes: source clip, painted mask (+ grown copy for the control net, blurred copy for
# the composite), the control-net patch and the composite back over the source.
_IN_SRC, _IN_MASK, _IN_GROW, _IN_PATCH, _IN_APPLY = "50", "51", "52", "53", "54"
_IN_MIMG, _IN_BLUR, _IN_SOFT, _IN_COMP, _IN_EDGES = "55", "56", "57", "58", "59"


def build_inpaint(p: dict) -> tuple[dict, dict]:
    """Regenerate the painted region of a clip (draft_raw.json + MiniMax H3 Fun ControlNet inpainting).

    `video` is the source clip already cut and scaled to width x height with exactly `frames` frames;
    `mask` an image of the same size, white where the video is replaced. With reference pictures the
    reference model renders (they fill the region as <Picture N>), otherwise the frames model. `keep`
    composites the result back over the source through a softened mask, so nothing outside the region
    moves; `keep_audio` keeps the source soundtrack instead of H3's.
    """
    video, mask, prompt = _require_str(p, "video"), _require_str(p, "mask"), _require_str(p, "prompt")
    frames = int(p.get("frames") or 0)
    if frames < 5 or frames % 17 != 5:
        raise ValueError(f"frames must be on the 17k+5 grid, got {p.get('frames')!r}")
    width, height = _draft_size(p)
    refs = _refs(p)
    if refs["videos"] or refs["audios"]:
        raise ValueError("inpainting takes reference pictures only")
    strength = float(p.get("strength", 1.0))
    if not 0.0 < strength <= 2.0:
        raise ValueError(f"strength must be in (0, 2], got {strength}")

    g = _template("draft_raw.json")
    tags = _h3_tags(refs)
    g[_RAW_PROMPT]["inputs"]["value"] = _raw_prompt(prompt, tags)
    if refs["images"]:
        cond = _RAW_REF2VA
        g[_RAW_UNET]["inputs"]["unet_name"] = DIT_REF2VA
        for nid in (_RAW_I2V, _RAW_START, _RAW_END):
            del g[nid]
        _add_ref_loaders(g, refs)
    else:
        cond = _RAW_I2V
        g[_RAW_UNET]["inputs"]["unet_name"] = DIT_FL2VA
        for nid in (_RAW_REF2VA, _RAW_START, _RAW_END):
            del g[nid]
    c = g[cond]["inputs"]
    c["width"], c["height"], c["length"] = width, height, frames
    g[_D_GUIDER]["inputs"]["conditioning"] = [cond, 0]
    g[_D_SAMPLER]["inputs"]["latent_image"] = [cond, 1]

    g[_IN_SRC] = {"class_type": "VHS_LoadVideo", "_meta": {"title": "Source clip"},
                  "inputs": {"video": video, "force_rate": FPS, "custom_width": 0, "custom_height": 0,
                             "frame_load_cap": frames, "skip_first_frames": 0, "select_every_nth": 1,
                             "format": "None"}}
    g[_IN_MASK] = {"class_type": "LoadImageMask", "_meta": {"title": "Painted mask"},
                   "inputs": {"image": mask, "channel": "red"}}
    g[_IN_GROW] = {"class_type": "GrowMask", "_meta": {"title": "Mask margin"},
                   "inputs": {"mask": [_IN_MASK, 0], "expand": int(p.get("grow", 8)), "tapered_corners": True}}
    g[_IN_PATCH] = {"class_type": "ModelPatchLoader", "_meta": {"title": "Fun ControlNet Union"},
                    "inputs": {"name": p.get("patch") or INPAINT_PATCH}}
    _patch_render(g, {**p, "loras": p.get("loras") or []}, model_source=[_RAW_UNET, 0], seed=_noise_seed(p))
    g[_IN_APPLY] = {"class_type": "MiniMaxH3FunControlNetApply", "_meta": {"title": "Inpaint control"},
                    "inputs": {"model": g[_D_GUIDER]["inputs"]["model"], "model_patch": [_IN_PATCH, 0],
                               "vae": [_RAW_VAE, 0], "strength": strength, "start_percent": 0.0,
                               "end_percent": 1.0, "mask": [_IN_GROW, 0], "source_video": [_IN_SRC, 0]}}
    g[_D_GUIDER]["inputs"]["model"] = [_IN_APPLY, 0]
    g[_D_SCHED]["inputs"]["model"] = [_IN_APPLY, 0]
    if p.get("follow_motion"):
        # edges of the source as the control video: the new subject keeps the old one's pose and timing
        g[_IN_EDGES] = {"class_type": "Canny", "_meta": {"title": "Source movement (edges)"},
                        "inputs": {"image": [_IN_SRC, 0], "low_threshold": 0.3, "high_threshold": 0.6}}
        g[_IN_APPLY]["inputs"]["control_video"] = [_IN_EDGES, 0]

    images = ["16", 0]
    if p.get("keep", True):
        g[_IN_MIMG] = {"class_type": "MaskToImage", "inputs": {"mask": [_IN_GROW, 0]}}
        g[_IN_BLUR] = {"class_type": "ImageBlur", "inputs": {"image": [_IN_MIMG, 0], "blur_radius": 6, "sigma": 3.0}}
        g[_IN_SOFT] = {"class_type": "ImageToMask", "inputs": {"image": [_IN_BLUR, 0], "channel": "red"}}
        g[_IN_COMP] = {"class_type": "ImageCompositeMasked", "_meta": {"title": "Back over the source"},
                       "inputs": {"destination": [_IN_SRC, 0], "source": ["16", 0], "x": 0, "y": 0,
                                  "resize_source": False, "mask": [_IN_SOFT, 0]}}
        images = [_IN_COMP, 0]
    g[_D_SAVE]["inputs"]["images"] = images
    if p.get("keep_audio"):
        g[_D_SAVE]["inputs"]["audio"] = [_IN_SRC, 2]
    return g, {"video": _D_SAVE, "brief": _D_BRIEF}


def _add_style_loras(g: dict, p: dict) -> None:
    """p['loras'] = [{'name', 'strength'}]: LoraLoaderModelOnly nodes chained into the sampler's model
    after the turbo slot, so they apply on top of any quality."""
    raw = p.get("loras") or []
    if not isinstance(raw, list) or len(raw) > MAX_STYLE_LORAS:
        raise ValueError(f"loras must be a list of at most {MAX_STYLE_LORAS}")
    src = g[_D_GUIDER]["inputs"]["model"]
    for i, lo in enumerate(raw):
        name = str((lo or {}).get("name") or "").strip()
        if not name:
            raise ValueError(f"loras[{i}].name is required")
        try:
            strength = float(lo.get("strength", 1.0))
        except (TypeError, ValueError):
            raise ValueError(f"loras[{i}].strength must be a number") from None
        if not 0.0 <= strength <= 2.0:
            raise ValueError(f"loras[{i}].strength must be 0-2, got {strength}")
        nid = str(_STYLE_LORA_BASE + i)
        g[nid] = {"class_type": "LoraLoaderModelOnly", "_meta": {"title": f"Style LoRA {i + 1}"},
                  "inputs": {"model": src, "lora_name": name, "strength_model": strength}}
        src = [nid, 0]
    g[_D_GUIDER]["inputs"]["model"] = src
    if g[_D_SCHED]["class_type"] != "ManualSigmas":  # a fixed sigma grid takes no model
        g[_D_SCHED]["inputs"]["model"] = src


def _guides(p: dict, frames: int) -> list[dict]:
    """Normalised build_clip guides: [{'file', 'kind', 'frame_idx', 'frames', 'audio'}]."""
    out = []
    raw = p.get("guides") or []
    if len(raw) > MAX_GUIDES:
        raise ValueError(f"a clip takes at most {MAX_GUIDES} guides, got {len(raw)}")
    for i, guide in enumerate(raw):
        what = f"guides[{i}]"
        if not isinstance(guide, dict):
            raise ValueError(f"{what} must be an object")
        file = str(guide.get("file") or "").strip()
        if not file:
            raise ValueError(f"{what} has no file")
        kind = guide.get("kind")
        if kind not in GUIDE_KINDS:
            raise ValueError(f"{what}.kind must be one of {list(GUIDE_KINDS)}, got {kind!r}")
        try:
            frame_idx = int(guide["frame_idx"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{what}.frame_idx is a required integer, got {guide.get('frame_idx')!r}") from None
        audio = bool(guide.get("audio"))
        if kind == "image":
            if audio:
                raise ValueError(f"{what} is an image and cannot carry audio")
            n = 1
        else:
            try:
                n = int(guide["frames"])
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"{what}.frames is a required integer for a video guide, "
                                 f"got {guide.get('frames')!r}") from None
            if n < 1:
                raise ValueError(f"{what}.frames must be >= 1, got {n}")
        start = frames + frame_idx if frame_idx < 0 else frame_idx
        if start < 0 or start + n > frames:
            raise ValueError(f"{what} ({n} frame(s) at frame_idx {frame_idx}) does not fit in a "
                             f"{frames}-frame clip")
        out.append({"file": file, "kind": kind, "frame_idx": frame_idx, "frames": n, "audio": audio})
    return out


# --------------------------------------------------------------------------- drafts

def _build_draft_ir(p: dict) -> tuple[dict, dict]:
    frames = _frames(p)
    width, height = _draft_size(p)
    aspect = _aspect(p, width, height)
    refs = _refs(p)
    start, end = p.get("start_frame"), p.get("end_frame")
    if (start or end) and any(refs.values()):
        raise ValueError("start/end frames cannot be combined with references: H3's frame job (fl2va) "
                         "takes no reference pictures, clips or sounds")

    slots, label_of = _tray(refs, start, end)
    g = _template("draft_ir.json")

    llm_url, llm_model, llm_key = _llm_settings()
    if p.get("llm"):
        llm_url, llm_model, llm_key = p["llm"]["url"], p["llm"]["model"], p["llm"].get("key", "")
    setup = g[_IR_SETUP]["inputs"]
    setup["llm_url"], setup["llm_model"] = llm_url, llm_model
    _sync_llm_key(llm_url, llm_key)

    g[_IR_MEDIA]["inputs"]["tray"] = json.dumps(slots, ensure_ascii=False)

    main = g[_IR_MAIN]["inputs"]
    main["intent"] = _ir_intent(_require_str(p, "prompt"), label_of)
    main["seconds"] = frames / FPS
    # "max" has the writer reason before it writes (Qwen thinking on); "standard" answers directly.
    main["effort"] = _choice(p.get("effort", "max"), ("fast", "standard", "max"), "effort")
    main["aspect"] = aspect
    main["megapixels"] = _ir_megapixels(aspect, width, height)
    main["creativity"] = _creativity(p)
    main["silent"] = _silent(p)
    # an edit keeps the clip's own cutting: planned cuts on top of it fight the source (and the swap)
    edit = any(r["role"] == "edit_source" for r in refs["videos"])
    main["shots"] = "1" if edit and p.get("shots", "auto") in (None, "", "auto") else _shots(p, frames)
    style = _style(p)
    if style is not None:
        g[_IR_DIRECTOR] = {
            "class_type": "OpenH3IRDirector",
            "inputs": {"profile": json.dumps({"name": style["label"], "notes": style["notes"]},
                                             ensure_ascii=False)},
            "_meta": {"title": f"Director: {style['label']}"},
        }
        main["director"] = [_IR_DIRECTOR, 0]
    seed = _noise_seed(p)
    main["seed"] = int(p.get("brief_seed", seed)) % (BRIEF_SEED_MAX + 1)
    if p.get("ref_image_size"):
        main["sizing"] = _choice(p["ref_image_size"], ("match", "max"), "ref_image_size")
    if p.get("spoken_language"):
        main["spoken_language"] = str(p["spoken_language"])

    _patch_render(g, p, model_source=[_IR_MAIN, 0], seed=seed)
    return g, {"video": _D_SAVE, "brief": _D_BRIEF}


def _build_draft_raw(p: dict) -> tuple[dict, dict]:
    frames = _frames(p)
    width, height = _draft_size(p)
    # creativity / music / shots only steer the OpenH3-IR writer; validated here so a bad request
    # fails the same way in both modes.
    _creativity(p), _silent(p), _shots(p)
    refs = _refs(p)
    start, end = p.get("start_frame"), p.get("end_frame")
    if (start or end) and any(refs.values()):
        raise ValueError("start/end frames cannot be combined with references: H3's frame job (fl2va) "
                         "takes no reference pictures, clips or sounds")

    g = _template("draft_raw.json")
    tags = _h3_tags(refs)
    raw = _raw_prompt(_require_str(p, "prompt"), tags)
    g[_RAW_PROMPT]["inputs"]["value"] = _edit_brief(refs, raw) or raw

    if any(refs.values()):
        cond = _RAW_REF2VA
        g[_RAW_UNET]["inputs"]["unet_name"] = DIT_REF2VA
        for nid in (_RAW_I2V, _RAW_START, _RAW_END):
            del g[nid]
        _add_ref_loaders(g, refs)
        if p.get("ref_image_size"):
            g[cond]["inputs"]["ref_image_size"] = _choice(p["ref_image_size"], ("match", "max"), "ref_image_size")
    else:
        cond = _RAW_I2V
        g[_RAW_UNET]["inputs"]["unet_name"] = DIT_FL2VA
        del g[_RAW_REF2VA]
        for nid, name, key in ((_RAW_START, start, "first_frame"), (_RAW_END, end, "last_frame")):
            if name:
                g[nid]["inputs"]["image"] = str(name)
                g[cond]["inputs"][key] = [nid, 0]
            else:
                del g[nid]

    c = g[cond]["inputs"]
    c["width"], c["height"], c["length"] = width, height, frames
    g[_D_GUIDER]["inputs"]["conditioning"] = [cond, 0]
    g[_D_SAMPLER]["inputs"]["latent_image"] = [cond, 1]

    _patch_render(g, p, model_source=[_RAW_UNET, 0], seed=_noise_seed(p))
    return g, {"video": _D_SAVE, "brief": _D_BRIEF}


def _patch_render(g: dict, p: dict, model_source: list, seed: int) -> None:
    quality = _choice(p.get("quality") or "standard", tuple(QUALITY_STEPS), "quality")
    steps = int(p.get("steps") or QUALITY_STEPS[quality])
    if steps < 1:
        raise ValueError(f"steps must be >= 1, got {steps}")
    if quality == "fast":
        g[_D_LORA]["inputs"]["strength_model"] = TURBO_LORA_STRENGTH
        g[_D_LORA]["inputs"]["lora_name"] = TURBO_LORA_REF2VA if any(_refs(p).values()) else TURBO_LORA_FL2VA
    else:
        _bypass(g, _D_LORA, model_source)
    g[_D_SCHED]["inputs"]["steps"] = steps
    g[_D_NOISE]["inputs"]["noise_seed"] = seed
    g[_D_SAVE]["inputs"]["filename_prefix"] = _output_prefix(p)
    _add_style_loras(g, p)


def _add_ref_loaders(g: dict, refs: dict) -> None:
    """Loader nodes for every reference, wired into MiniMaxH3ReferenceToVideo's autogrow slots
    (0-based, in request order: images, then videos with paired soundtracks, then audios)."""
    cond = g[_RAW_REF2VA]["inputs"]
    for i, ref in enumerate(refs["images"]):
        nid = str(100 + i)
        g[nid] = {"class_type": "LoadImage", "_meta": {"title": f"Ref image {i + 1}"},
                  "inputs": {"image": ref["file"]}}
        cond[f"ref_images.ref_image_{i}"] = [nid, 0]
    for k, ref in enumerate(refs["videos"]):
        nid = str(120 + k)
        g[nid] = {"class_type": "VHS_LoadVideo", "_meta": {"title": f"Ref video {k + 1}"},
                  "inputs": {"video": ref["file"], "force_rate": FPS, "custom_width": 0, "custom_height": 0,
                             "frame_load_cap": 0, "skip_first_frames": 0, "select_every_nth": 1,
                             "format": "None"}}
        cond[f"ref_videos.ref_video_{k}"] = [nid, 0]
        if ref["audio"]:
            cond[f"ref_video_audios.ref_video_audio_{k}"] = [nid, 2]
    for j, ref in enumerate(refs["audios"]):
        nid = str(140 + j)
        g[nid] = {"class_type": "LoadAudio", "_meta": {"title": f"Ref audio {j + 1}"},
                  "inputs": {"audio": ref["file"]}}
        cond[f"ref_audios.ref_audio_{j}"] = [nid, 0]


# --------------------------------------------------------------------------- references & prompts

def _refs(p: dict) -> dict:
    """Normalised refs: {'images'|'videos'|'audios': [{'file', 'name', 'label', 'audio', 'role', 'note'}]}."""
    out = {}
    taken: set[str] = set()
    default_prefix = {"images": "picture", "videos": "video", "audios": "audio"}
    for kind in ("images", "videos", "audios"):
        items = []
        for n, ref in enumerate(p.get(kind) or [], start=1):
            if isinstance(ref, str):
                ref = {"file": ref}
            file = str(ref.get("file") or "").strip()
            if not file:
                raise ValueError(f"{kind}[{n - 1}] has no file")
            name = str(ref.get("name") or "").strip()
            label = _unique_label(_label(name) or f"{default_prefix[kind]}{n}", taken)
            role = str(ref.get("role") or "").strip()
            if role and role not in REF_ROLES[kind]:
                raise ValueError(f"{kind}[{n - 1}].role must be one of {list(REF_ROLES[kind])}, got {role!r}")
            replaces = str(ref.get("replaces") or "").strip() if role == "replacement_subject" else ""
            items.append({"file": file, "name": name, "label": label,
                          "audio": kind == "videos" and bool(ref.get("audio") or ref.get("has_audio")),
                          "role": role, "replaces": replaces, "note": str(ref.get("note") or "").strip()})
        if len(items) > MAX_REFS[kind]:
            raise ValueError(f"H3 takes at most {MAX_REFS[kind]} {kind}, got {len(items)}")
        out[kind] = items
    edits = [r for r in out["videos"] if r["role"] == "edit_source"]
    if len(edits) > 1:
        raise ValueError("only one video can be the clip being edited")
    if not edits:
        # a swap role means nothing without a clip to edit; read it as an ordinary reference
        for r in out["images"]:
            if r["role"] in SWAP_ROLES:
                r["role"], r["replaces"] = "subject", ""
    swaps = [r for r in out["images"] if r["role"] == "replacement_subject"]
    if len(swaps) > 1:
        # OpenH3-IR refuses two replacements that do not say whom they replace
        for i, r in enumerate(swaps):
            r["replaces"] = r["replaces"] or _ordinal_figure(i, len(swaps))
    return out


def _ordinal_figure(i: int, n: int) -> str:
    if n == 2:
        return ("the person on the left", "the person on the right")[i]
    return f"the {('first', 'second', 'third', 'fourth', 'fifth')[min(i, 4)]} person from the left"


def _label(name: str) -> str:
    label = _LABEL_BAD.sub("-", name).strip("-")
    return label if re.search(r"[A-Za-z0-9]", label) else ""


def _unique_label(label: str, taken: set[str]) -> str:
    if label.lower() == "speaks":
        label = "speaks-ref"
    base, n = label, 2
    while label.lower() in taken:
        label, n = f"{base}-{n}", n + 1
    taken.add(label.lower())
    return label


def _mention_map(refs: dict, value_of) -> dict[str, str]:
    """lowercased @name (as typed, or its sanitised label) -> replacement."""
    out: dict[str, str] = {}
    for kind in ("images", "videos", "audios"):
        for idx, ref in enumerate(refs[kind]):
            value = value_of(kind, idx, ref)
            out.setdefault(ref["label"].lower(), value)
            if ref["name"]:
                out.setdefault(ref["name"].lower(), value)
    return out


def _tray(refs: dict, start, end) -> tuple[list[dict], dict[str, str]]:
    kinds = {"images": "picture", "videos": "video", "audios": "sound"}
    slots = []
    for kind in ("images", "videos", "audios"):
        for ref in refs[kind]:
            slot = {"kind": kinds[kind], "label": ref["label"], "file": ref["file"]}
            if ref["role"]:
                slot["role"] = ref["role"]
            if ref.get("replaces"):
                slot["replaces"] = ref["replaces"]
            if ref["note"]:
                slot["note"] = ref["note"]
            slot["soundtrack"] = "paired" if ref["audio"] else "off"
            slots.append(slot)
    taken = {s["label"].lower() for s in slots}
    for name, role, label in ((start, "frame_anchor_first", "start-frame"), (end, "frame_anchor_last", "end-frame")):
        if name:
            slots.append({"kind": "picture", "label": _unique_label(label, taken), "role": role,
                          "file": str(name), "soundtrack": "off"})
    files = sum(2 if s["soundtrack"] != "off" else 1 for s in slots)
    if files > MAX_TRAY_FILES:
        raise ValueError(f"OpenH3-IR takes at most {MAX_TRAY_FILES} files (a clip with its soundtrack counts "
                         f"as two), got {files}")
    return slots, _mention_map(refs, lambda kind, idx, ref: "@" + ref["label"])


def _h3_tags(refs: dict) -> dict[str, str]:
    """@name -> <Picture i> / <Video k> / <Audio j>, numbered the way MiniMaxH3ReferenceToVideo
    presents them: images, then each video (its soundtrack's <Audio j> just before it), then audios."""
    audio_no = 0
    video_audio: list[int] = []
    for ref in refs["videos"]:
        if ref["audio"]:
            audio_no += 1
        video_audio.append(audio_no)
    standalone = [audio_no + j + 1 for j in range(len(refs["audios"]))]

    def tag(kind, idx, ref):
        if kind == "images":
            return f"<Picture {idx + 1}>"
        if kind == "videos":
            return f"<Video {idx + 1}>"
        return f"<Audio {standalone[idx]}>"

    return _mention_map(refs, tag)


def _split_speaks(text: str) -> list[tuple[str, str]]:
    """[('text', s) | ('spoken', words)], with @speaks("...") spans pulled out verbatim."""
    pieces, i = [], 0
    while True:
        at = text.find(_SPEAKS_OPEN, i)
        if at < 0:
            pieces.append(("text", text[i:]))
            return pieces
        end = text.find(_SPEAKS_CLOSE, at + len(_SPEAKS_OPEN))
        if end < 0:
            raise ValueError('a spoken line was opened with @speaks(" and never closed')
        pieces.append(("text", text[i:at]))
        pieces.append(("spoken", text[at + len(_SPEAKS_OPEN):end]))
        i = end + len(_SPEAKS_CLOSE)


def _replace_mentions(text: str, mapping: dict[str, str], unknown) -> str:
    return _MENTION.sub(lambda m: mapping.get(m.group(1).lower()) or unknown(m.group(1)), text)


def _ir_intent(prompt: str, label_of: dict[str, str]) -> str:
    """The prompt with @names rewritten to tray labels. Unknown mentions lose their @ (OpenH3-IR
    refuses a mention of a slot that does not exist); @speaks lines pass through for the compiler."""
    out = []
    for kind, value in _split_speaks(prompt):
        if kind == "spoken":
            out.append(f'{_SPEAKS_OPEN}{value}{_SPEAKS_CLOSE}')
        else:
            out.append(_replace_mentions(value, label_of, lambda name: name))
    return "".join(out)


def _edit_brief(refs: dict, prompt: str) -> str:
    """A raw prompt with a clip to edit, laid out the way OpenH3-IR writes an edit (h3ir.render):
    each picture a subject that takes the place of a named figure of the clip, the figure itself
    defined only to be removed, and the clip's framing, camera, setting, action and timing kept.
    Free-form edit sentences changed the setting and swapped only the first person; this layout is
    what renders both swaps. Empty when nothing is being edited."""
    clip = next((f"<Video {k + 1}>" for k, r in enumerate(refs["videos"]) if r["role"] == "edit_source"), None)
    if not clip:
        return ""
    swaps = [(f"<Picture {i + 1}>", r) for i, r in enumerate(refs["images"]) if r["role"] in SWAP_ROLES]
    others = [f"<Picture {i + 1}>" for i, r in enumerate(refs["images"]) if r["role"] not in SWAP_ROLES]
    n_in = len(swaps)
    defs, retention, changes = [], [], []
    for k, (pic, r) in enumerate(swaps):
        me = f"<Subject {k + 1}>"
        if r["role"] == "placed_subject":
            defs.append(f"{me} is the subject in {pic}. {me} is placed into {clip} in the target video, which is "
                        "otherwise unchanged.")
            changes.append(f"{me} is placed into the scene")
        else:
            gone = f"<Subject {n_in + 1 + sum(1 for _, x in swaps[:k] if x['role'] == 'replacement_subject')}>"
            defs.append(f"{me} is the person in {pic}. {me} takes the place of {gone} in {clip}, keeping that "
                        "figure's position in frame, actions and timing.")
            changes.append(f"{me} takes the place of {gone}")
        retention.append(f"{me} (appears in [Shot 1]): fully_preserved - the complete head-to-toe physical identity, "
                         f"including top hair, exact facial identity, facial structure, eyes, nose, lips, skin tone, "
                         f"neck, shoulders, chest, torso, waist, hips, legs, and all lower-body features to the bottom "
                         f"of the person in {pic}, is strictly preserved.")
    for k, (pic, r) in enumerate(x for x in swaps if x[1]["role"] == "replacement_subject"):
        gone, me = f"<Subject {n_in + 1 + k}>", f"<Subject {swaps.index((pic, r)) + 1}>"
        who = r["replaces"] or "the person"
        defs.append(f"{gone} is {who} in {clip}, the figure {me} replaces. {gone} is an absent motion donor that "
                    f"serves strictly as the motion, pose, position and timing reference for {me}'s head-to-toe "
                    "substitution and does NOT appear in the target video.")
        retention.append(f"{gone} (absent motion donor from {clip}): attribute_transfer - {gone} does not appear in "
                         f"the target video and serves strictly as the motion, pose, blocking and timing donor for "
                         f"{me}'s head-to-toe substitution; {me} takes over the position in frame, actions and timing "
                         f"of {who}, whose own hair, facial, chest, torso, and full-body appearance from head to toe "
                         "are discarded and not retained.")
    defs += [f"{p} is a reference for the target video." for p in others]
    defs.append(f"{clip} is the source video for the target video edit.")
    for k, (pic, _) in enumerate(swaps):
        prompt = re.sub(rf"{re.escape(pic)}(?!\d)", f"<Subject {k + 1}>", prompt)
    what = " and ".join(changes) or "the edit is applied"
    retention.append(f"{clip} (source video editing): partially_preserved - the background setting, lighting, "
                     f"original framing, camera movement, timing, and the appearance and clothes of the other subject "
                     f"that appears in {clip} are kept unchanged while {what}, and the replaced donor's appearance is discarded.")
    return (f"subject_definitions:\n" + "\n".join(defs) +
            f"\n\nsummary:\n[reference generation + video editing] The target video is an edited version of {clip}. "
            f"{prompt.strip()}\n\nretention_analysis:\n" + "\n".join(retention) +
            f"\n\ndetailed_description:\n[Shot 1] The camera repeats the original camera movement and framing of "
            f"{clip}. {prompt.strip()}")


def _raw_prompt(prompt: str, tags: dict[str, str]) -> str:
    """The prompt H3 encodes directly: @names become H3 reference tags, @speaks("x") becomes "x"."""
    out = []
    for kind, value in _split_speaks(prompt):
        if kind == "spoken":
            out.append(f'"{value}"')
        else:
            out.append(_replace_mentions(value, tags, lambda name: "@" + name))
    return "".join(out)


# --------------------------------------------------------------------------- params

def _frames(p: dict) -> int:
    frames = int(p.get("frames") or 124)
    if frames < 5:
        raise ValueError(f"frames must be >= 5, got {frames}")
    return frames + (5 - frames) % 17


def _draft_size(p: dict) -> tuple[int, int]:
    try:
        width, height = int(p["width"]), int(p["height"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("width and height are required integers") from None
    if width < 32 or height < 32:
        raise ValueError(f"width/height must be >= 32, got {width}x{height}")
    return _round32(width), _round32(height)


def _round32(v: float) -> int:
    return max(32, int(math.floor(v / 32 + 0.5)) * 32)


def _nearest_aspect(width: int, height: int) -> str:
    r = math.log(width / height)
    return min(ASPECTS, key=lambda a: abs(r - math.log(_ratio(a))))


def _ratio(aspect: str) -> float:
    a, b = aspect.split(":")
    return float(a) / float(b)


def _aspect(p: dict, width: int, height: int) -> str:
    aspect = str(p.get("aspect") or "")
    return aspect if aspect in ASPECTS else _nearest_aspect(width, height)


def _adapt_canvas(width: float, height: float) -> tuple[int, int]:
    """h3ir.grid.adapt_canvas: 768 short edge, area capped at 768*1344, per-axis round to 32."""
    ratio = width / height
    nom_w, nom_h = (768 * ratio, 768) if ratio >= 1.0 else (768, 768 / ratio)
    if nom_w * nom_h > 768 * 1344:
        s = math.sqrt(768 * 1344 / (nom_w * nom_h))
        nom_w, nom_h = nom_w * s, nom_h * s
    return max(32, round(nom_w / 32) * 32), max(32, round(nom_h / 32) * 32)


def _canvas_for(aspect: str, megapixels: float | None) -> tuple[int, int]:
    """h3ir.grid.canvas_for_aspect."""
    a, b = (float(x) for x in aspect.split(":"))
    if megapixels is None:
        return _adapt_canvas(int(a * 1000), int(b * 1000))
    ratio = a / b
    h = math.sqrt(megapixels * 1_000_000 / ratio)
    return max(32, round(h * ratio / 32) * 32), max(32, round(h / 32) * 32)


def _ir_megapixels(aspect: str, width: int, height: int) -> float:
    """The OpenH3IRCompile `megapixels` value whose canvas is exactly width x height.

    0 keeps H3's native 768-short-edge canvas. Otherwise the compiler rounds the value to 0.01, so
    the 0.01 step closest to width*height that lands on the same canvas is returned.
    """
    if _canvas_for(aspect, None) == (width, height):
        return 0.0
    want = width * height / 1e6
    hits = [m / 100 for m in range(25, 251) if _canvas_for(aspect, m / 100) == (width, height)]
    if not hits:
        raise ValueError(f"{width}x{height} is not a canvas OpenH3-IR can produce for aspect {aspect}")
    return min(hits, key=lambda m: abs(m - want))


def _creativity(p: dict) -> str:
    return _choice(p.get("creativity") or "balanced", CREATIVITY, "creativity")


def _silent(p: dict) -> bool:
    return _choice(p.get("music") or "auto", ("auto", "none"), "music") == "none"


def styles() -> list[dict]:
    """Director profiles for the prompt enhancer: [{id, label, description, notes}]."""
    return json.loads(STYLES_FILE.read_text(encoding="utf-8"))


def _style(p: dict) -> dict | None:
    sid = p.get("style") or DEFAULT_STYLE
    if sid == "none":
        return None
    for s in styles():
        if s["id"] == sid:
            return s
    raise ValueError(f"unknown style {sid!r}")


def _shots(p: dict, frames: int | None = None) -> str:
    """'writer' lets OpenH3-IR choose the edit; 'auto' pins a multi-shot count from the length."""
    shots = p.get("shots", "auto")
    if shots == "writer":
        return "auto"
    if shots in (None, "", "auto"):
        if frames is None:
            return "auto"
        if p.get("end_frame"):
            return "1"
        seconds = frames / FPS
        return str(next(n for limit, n in AUTO_SHOTS if seconds <= limit))
    try:
        n = int(shots)
    except (TypeError, ValueError):
        raise ValueError(f"shots must be 'auto' or 1..{MAX_SHOTS}, got {shots!r}") from None
    if not 1 <= n <= MAX_SHOTS:
        raise ValueError(f"shots must be 'auto' or 1..{MAX_SHOTS}, got {shots!r}")
    return str(n)


def _noise_seed(p: dict) -> int:
    seed = p.get("seed")
    if seed is None:
        seed = random.SystemRandom().randrange(0, 2 ** 53)
    return int(seed) % (NOISE_SEED_MAX + 1)


def _output_prefix(p: dict) -> str:
    prefix = str(p.get("output_prefix") or "").strip().lstrip("/")
    if not prefix or ".." in prefix.split("/"):
        raise ValueError(f"output_prefix must be a relative path under ComfyUI's output dir, got {prefix!r}")
    return prefix


def _choice(value, options: tuple, what: str):
    if value not in options:
        raise ValueError(f"{what} must be one of {list(options)}, got {value!r}")
    return value


def _require_str(p: dict, key: str) -> str:
    value = p.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} is required")
    return value


# --------------------------------------------------------------------------- LLM endpoint

def _read_env_file(path: str) -> dict[str, str]:
    env: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export "):].strip()
                env[key] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


def _llm_settings() -> tuple[str, str, str]:
    env = _read_env_file(os.environ.get("H3STUDIO_ENV_FILE", DEFAULT_ENV_FILE))
    url = (env.get("LLM_BASE_URL") or DEFAULT_LLM_URL).strip().rstrip("/")
    model = (env.get("LLM_MODEL") or DEFAULT_LLM_MODEL).strip()
    return url, model, env.get("LLM_API_KEY", "")


def _sync_llm_key(url: str, key: str) -> None:
    """OpenH3IRSetup has no API-key input: the compiler reads `<comfy user>/openh3ir/llm/keys.json`
    (keyed by the exact base URL), else $H3IR_LLM_KEY. Keep that store in step with .env.
    Best effort: a failure here leaves the env-var fallback."""
    if not key:
        return
    path = Path(os.environ.get("H3STUDIO_COMFY_USER_DIR", DEFAULT_COMFY_USER_DIR), *OPENH3IR_KEY_STORE)
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(saved, dict):
            saved = {}
        if saved.get(url) == key:
            return
        saved[url] = key
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(saved, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except (OSError, ValueError):
        pass


# --------------------------------------------------------------------------- graph helpers

def _template(name: str) -> dict:
    if name not in _TEMPLATE_CACHE:
        with open(TEMPLATE_DIR / name, encoding="utf-8") as fh:
            _TEMPLATE_CACHE[name] = json.load(fh)
    return copy.deepcopy(_TEMPLATE_CACHE[name])


def _bypass(g: dict, node_id: str, source: list) -> None:
    """Remove a single-output pass-through node, pointing its consumers at `source`."""
    del g[node_id]
    for node in g.values():
        for key, value in node["inputs"].items():
            if isinstance(value, list) and len(value) == 2 and value[0] == node_id:
                node["inputs"][key] = list(source)
