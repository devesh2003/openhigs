"""Clip Planner: H3's frame grid, canvas sizes, the three length policies, validators and cost estimates.

A clip is one H3 generation. A scene's shot cuts are split into clips by `plan_clips`; every clip
renders at a legal grid length that covers its span, and the extra frames are trimmed at stitch.
"""
from __future__ import annotations

import math
from typing import Any

from .. import config
from .models import FPS, TRAINED_MAX_FRAMES, TRAINED_MIN_FRAMES

EPS = 1e-6
# Untrained but renderable bounds behind clip.allowOutsideTrained.
OUTSIDE_MIN_FRAMES = 39
OUTSIDE_MAX_FRAMES = 719
WORDS_PER_SECOND = 2.5
REF_VIDEO_BUDGET_S = 15.0


# ---------------------------------------------------------------- grid and canvas

def grid_frames(allow_outside: bool = False) -> list[int]:
    lo, hi = (OUTSIDE_MIN_FRAMES, OUTSIDE_MAX_FRAMES) if allow_outside else (TRAINED_MIN_FRAMES, TRAINED_MAX_FRAMES)
    return [f for f in range(5, hi + 1, 17) if f >= lo]


def snap_frames(seconds: float, grid: list[int]) -> int:
    """Smallest grid length covering `seconds`; the longest one if nothing covers it."""
    need = seconds * FPS - EPS
    return next((f for f in grid if f >= need), grid[-1])


def clip_grid(cfg: dict[str, Any]) -> list[int]:
    """Grid lengths inside the config's [minS, maxS] window (always at least one value)."""
    c = cfg["clip"]
    full = grid_frames(bool(c.get("allowOutsideTrained")))
    lo = snap_frames(float(c["minS"]), full)
    hi = max((f for f in full if f <= float(c["maxS"]) * FPS + 0.5), default=lo)
    hi = max(hi, lo)
    return [f for f in full if lo <= f <= hi]


def is_outside_trained(frames: int) -> bool:
    return not TRAINED_MIN_FRAMES <= frames <= TRAINED_MAX_FRAMES


TIER_PIXELS = {"draft": 0.4e6, "rough": 0.23e6}


def canvas(aspect: str, tier: str = "native") -> tuple[int, int]:
    """The generator's native canvas (config.DRAFT_SIZES, which the IC upscaler targets too), or a
    0.4 MP draft / 0.23 MP rough canvas with sides in multiples of 32."""
    if tier not in TIER_PIXELS:
        return tuple(config.DRAFT_SIZES[aspect])  # type: ignore[return-value]
    a, b = (float(x) for x in aspect.split(":"))
    ratio = a / b
    h = math.sqrt(TIER_PIXELS[tier] / ratio)
    return max(32, round(h * ratio / 32) * 32), max(32, round(h / 32) * 32)


# ---------------------------------------------------------------- policies

def _clip(start: float, end: float, grid: list[int], in_shot: bool) -> dict[str, Any]:
    return {"startS": round(start, 4), "endS": round(end, 4), "renderFrames": snap_frames(end - start, grid),
            "startsInShot": bool(in_shot)}


def _split_long_shots(cuts: list[float], max_s: float) -> tuple[list[float], set[float]]:
    pts, in_shot = [cuts[0]], set()
    for a, b in zip(cuts, cuts[1:]):
        n = math.ceil((b - a) / max_s - EPS)
        for k in range(1, n):
            p = round(a + k * (b - a) / n, 4)
            pts.append(p)
            in_shot.add(p)
        pts.append(b)
    return pts, in_shot


def plan_auto(cuts: list[float], grid: list[int], target_s: float, seams: str = "cut-only",
              w_cost: float = 1.0, w_dev: float = 0.5, w_clip: float = 2.0) -> list[dict[str, Any]]:
    """cinematic-studios.md 2b: a DP over boundary points minimising seams + cost + deviation from
    the target length. `cut-only` makes an in-shot boundary a last resort. `w_clip` is what every
    extra clip costs regardless of length (load/decode overhead, re-sent reference tokens, one more
    generation to keep consistent); without it the quadratic cost always prefers the shortest clips."""
    grid_s = [f / FPS for f in grid]
    max_s = grid_s[-1]
    w_seam = 1000.0 if seams == "cut-only" else 3.0
    pts, in_shot = _split_long_shots(cuts, max_s)
    best: dict[int, tuple[float, list[tuple[float, float, bool]]]] = {0: (0.0, [])}
    for i in range(len(pts)):
        if i not in best:
            continue
        for j in range(i + 1, len(pts)):
            span = pts[j] - pts[i]
            if span > max_s + EPS:
                break
            length = next(g for g in grid_s if g >= span - EPS)
            seam = w_seam if pts[i] in in_shot else 0.0
            cost = (length / grid_s[0]) ** 2
            score = best[i][0] + seam + w_clip + w_cost * cost + w_dev * abs(length - target_s)
            if j not in best or score < best[j][0]:
                best[j] = (score, best[i][1] + [(pts[i], pts[j], pts[i] in in_shot)])
    return [_clip(a, b, grid, ins) for a, b, ins in best[len(pts) - 1][1]]


def plan_max(cuts: list[float], grid: list[int], target_s: float) -> list[dict[str, Any]]:
    """Greedy packing of whole shots up to snap(target); a longer shot is split in-shot."""
    cap = snap_frames(target_s, grid) / FPS
    pts, in_shot = _split_long_shots(cuts, cap)
    out, start = [], pts[0]
    for k in range(1, len(pts)):
        nxt = pts[k + 1] if k + 1 < len(pts) else None
        if nxt is None or nxt - start > cap + EPS:
            out.append(_clip(start, pts[k], grid, start in in_shot))
            start = pts[k]
    return out


def plan_fixed(cuts: list[float], grid: list[int], target_s: float, min_s: float,
               snap_window: float = 1.0) -> list[dict[str, Any]]:
    """Equal clips of about snap(target); the remainder is spread evenly so none falls under
    minS, and a boundary moves onto a nearby cut when that keeps every clip on the grid."""
    total = cuts[-1] - cuts[0]
    size = snap_frames(target_s, grid) / FPS
    n = max(1, math.ceil(total / size - EPS))
    while n > 1 and total / n < min_s - EPS:
        n -= 1
    bounds = [cuts[0] + total * k / n for k in range(n + 1)]
    inner = cuts[1:-1]
    max_s = grid[-1] / FPS
    for k in range(1, n):
        near = min(inner, key=lambda c: abs(c - bounds[k]), default=None)
        if near is None or abs(near - bounds[k]) > snap_window:
            continue
        if near - bounds[k - 1] > EPS and bounds[k + 1] - near > EPS and near - bounds[k - 1] <= max_s + EPS \
                and bounds[k + 1] - near <= max_s + EPS:
            bounds[k] = near
    cut_set = {round(c, 4) for c in cuts}
    return [_clip(a, b, grid, round(a, 4) not in cut_set) for a, b in zip(bounds, bounds[1:])]


def plan_clips(cut_times: list[float], duration_s: float, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Clips for a scene. `cut_times` are shot start times (seconds); 0 and the end are implied."""
    if duration_s <= 0:
        raise ValueError("scene duration must be positive")
    cuts = sorted({0.0, round(duration_s, 4), *(round(t, 4) for t in cut_times if EPS < t < duration_s - EPS)})
    grid = clip_grid(cfg)
    c = cfg["clip"]
    target = float(c["targetS"])
    if c["policy"] == "fixed":
        return plan_fixed(cuts, grid, target, float(c["minS"]))
    if c["policy"] == "max":
        return plan_max(cuts, grid, target)
    return plan_auto(cuts, grid, target, c["seams"])


# ---------------------------------------------------------------- shots within a clip

def clip_shots(shots: list[dict[str, Any]], start_s: float, end_s: float) -> list[dict[str, Any]]:
    """The scene's shots that overlap [start, end), re-timed to the clip (first starts at 0)."""
    out = []
    for i, shot in enumerate(shots):
        s0 = float(shot["startS"])
        s1 = float(shots[i + 1]["startS"]) if i + 1 < len(shots) else math.inf
        if s1 <= start_s + EPS or s0 >= end_s - EPS:
            continue
        local = dict(shot)
        local["sceneIdx"] = shot.get("idx", i)
        local["startS"] = round(max(0.0, s0 - start_s), 4)
        local["continues"] = s0 < start_s - EPS
        out.append(local)
    return out


# ---------------------------------------------------------------- validation

def dialogue_words(shots: list[dict[str, Any]]) -> int:
    return sum(len((d.get("line") or "").split()) for s in shots for d in s.get("dialogue") or [])


def validate_clip(clip: dict[str, Any], cfg: dict[str, Any], *, ref_video_s: float = 0.0,
                  has_refs: bool = False, words: int = 0) -> list[str]:
    """cinematic-studios.md 2d; warnings shown on the clip card and in the estimate."""
    warnings = []
    if ref_video_s > REF_VIDEO_BUDGET_S + 0.05:
        warnings.append(f"Reference video totals {ref_video_s:.1f} s; H3 takes at most {REF_VIDEO_BUDGET_S:g} s.")
    tier = cfg["output"].get("tier")
    if tier in TIER_PIXELS and has_refs:
        warnings.append(f"{tier.capitalize()} tier ({TIER_PIXELS[tier] / 1e6:g} MP) with references attached: "
                        "references apply weakly.")
    seconds = (clip["endS"] - clip["startS"])
    if words and words > seconds * WORDS_PER_SECOND:
        warnings.append(f"{words} words of dialogue in {seconds:.1f} s is more than about "
                        f"{WORDS_PER_SECOND:g} words per second; lines may be rushed or cut.")
    if is_outside_trained(int(clip["renderFrames"])):
        warnings.append(f"{clip['renderFrames']} frames is outside H3's trained 124-362 frame range; "
                        "quality may drop.")
    return warnings


POSITIVE_ONLY_HINTS = (" no ", " not ", " without ", " never ", "n't ", " avoid ")


def negative_phrasing(text: str) -> list[str]:
    """H3 runs at CFG 1 with no negative branch, so 'no X' tends to add X."""
    low = f" {text.lower()} "
    return [w.strip() for w in POSITIVE_ONLY_HINTS if w in low]


# ---------------------------------------------------------------- cost

def latent_t(frames: int) -> int:
    return 2 if frames <= 5 else ((frames - 5) // 17) * 5 + 2


def tokens(frames: int, width: int, height: int) -> int:
    """Section 12: latent frames x (W/32) x (H/32)."""
    return latent_t(frames) * (width // 32) * (height // 32)


# s/step = A*t^2 + B*t, fitted so a 124 f 1344x768 clip is ~6 s/step and 243 f is ~18 s/step on an H100.
COST_A = 2.59e-9
COST_B = 6.4e-5
COST_OVERHEAD_S = 40.0


def estimate_seconds(frames: int, width: int, height: int, steps: int, ref_tokens: int = 0,
                     scale: float = 1.0) -> float:
    t = tokens(frames, width, height) + ref_tokens
    return (steps * (COST_A * t * t + COST_B * t) + COST_OVERHEAD_S) * scale


def ref_tokens(refs: list[dict[str, Any]], width: int, height: int) -> int:
    per_image = (width // 32) * (height // 32)
    total = 0
    for r in refs:
        if r["kind"] == "image":
            total += per_image
        elif r["kind"] == "video":
            total += tokens(int(round((r.get("duration_s") or 5.0) * FPS)), width, height)
    return total


def cost_table() -> list[dict[str, Any]]:
    """Section 2c's trade-off for the UI hint, relative to a 124-frame clip."""
    base = estimate_seconds(124, 1344, 768, 20) - COST_OVERHEAD_S
    rows = []
    for f in (124, 192, 243, 362):
        c = estimate_seconds(f, 1344, 768, 20) - COST_OVERHEAD_S
        rows.append({"frames": f, "seconds": round(f / FPS, 3), "relCost": round(c / base, 1),
                     "relCostPerSecond": round((c / f) / (base / 124), 1),
                     "seamsPerMinute": round(60 / (f / FPS), 1)})
    return rows
