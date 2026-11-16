"""Motion references: "@a and @b do @motion".

A `motion` subject is a video of somebody moving. When the scene asks characters to perform it, the
clip has to carry that video and say what it is for; how H3 is told is the subject's `motionMode`:

  swap      (default) the video is the clip being edited (`edit_source`) and each performer takes the
            place of one figure in it (`replacement_subject`), so its motion, timing and camera carry
            over exactly while the people change;
  transfer  the video is an ordinary reference and the brief says the performers copy its moves
            (measured: H3 redraws the clip's own people instead, so the UI no longer offers it);
  camera    only its camera movement and cutting rhythm are used (`structure`).

Each clip of a longer scene gets the stretch of the motion video that matches its own time range.
"""
from __future__ import annotations

import re
from typing import Any

from .models import mentions

MODES = ("swap", "transfer", "camera")
MIN_SLICE_S = 2.0
MAX_SLICE_S = 15.083


def performers(text: str, motion: str, characters: list[str]) -> list[str]:
    """Characters said to perform `motion` in `text`: those named in the sentences that mention
    @motion, in order of appearance."""
    out: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        if f"@{motion}" not in sentence.lower():
            continue
        out += [h for h in mentions(sentence) if h in characters and h not in out]
    return out


def _figures(subject: dict[str, Any], n: int) -> list[str]:
    """Who in the motion video each performer stands in for: the subject's own words
    (`motionWho`, one figure per line or comma) or left-to-right positions."""
    given = [w.strip() for w in re.split(r"[\n;]|,(?![^()]*\))", subject.get("motionWho") or "") if w.strip()]
    if n == 1:
        default = ["the person"]
    elif n == 2:
        default = ["the person on the left", "the person on the right"]
    else:
        default = [f"the {('first', 'second', 'third', 'fourth', 'fifth')[min(i, 4)]} person from the left"
                   for i in range(n)]
    return [given[i] if i < len(given) else default[i] for i in range(n)]


def motion_plan(scene: dict[str, Any], subjects: list[dict[str, Any]], uploads: dict[str, dict[str, Any]]
                ) -> dict[str, dict[str, Any]]:
    """motion handle -> {performers, figures, mode} for every motion subject with a video that the
    scene prompt mentions. Without a sentence naming performers, every character the prompt
    mentions performs it."""
    text = (scene.get("prompt") or "").lower()
    named = mentions(text)
    characters = [s["handle"] for s in subjects if s["kind"] == "character"]
    out: dict[str, dict[str, Any]] = {}
    for s in subjects:
        if s["kind"] != "motion" or s["handle"] not in named:
            continue
        if not any((uploads.get(a) or {}).get("kind") == "video" for a in s.get("assets") or []):
            continue
        who = performers(text, s["handle"], characters) or [h for h in named if h in characters]
        mode = s.get("motionMode") if s.get("motionMode") in MODES else "swap"
        out[s["handle"]] = {"performers": who, "figures": _figures(s, len(who)), "mode": mode}
    return out


def motion_slice(duration: float, start: float, length: float) -> tuple[list[float], str]:
    """([start, end] seconds of the motion video for a clip that starts `start` s into the scene and
    renders `length` s, note). The video runs 1:1 with the scene; past its end the clip reuses its
    final stretch."""
    length = max(MIN_SLICE_S, min(MAX_SLICE_S, length))
    note = ""
    if duration <= length:
        return [0.0, round(duration, 3)], ("" if start <= 0.05 else
                                           f"The motion video is {duration:.1f} s, so this clip follows it from the start again.")
    s = max(0.0, start)
    if s + length > duration + 0.05:
        if duration - s >= MIN_SLICE_S:
            # stay in step with the scene (and the previous take's tail); the last moments run past the video
            short = s + length - duration
            if short > 1.5:
                note = (f"The motion video ends {short:.1f} s before this clip does; the performers improvise the "
                        "rest. Make the scene as long as the motion video for one continuous performance.")
            return [round(s, 3), round(duration, 3)], note
        s = max(0.0, duration - length)
        note = (f"The motion video is only {duration:.1f} s; this clip reuses its last {length:.1f} s. "
                "Make the scene as long as the motion video for one continuous performance.")
    return [round(s, 3), round(min(duration, s + length), 3)], note
