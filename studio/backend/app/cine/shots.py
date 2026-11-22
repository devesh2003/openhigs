"""Shot planner: scene prompt + duration + tempo + look + subjects -> timed shots.

Two methods share one post-processing pass:
  * llm: one structured-output call to the local vLLM endpoint;
  * heuristic: deterministic, no model (the mock dev instance and an explicit fallback).
Post-processing snaps cuts to frames, enforces the tempo's minimum hold, keeps only known
framings/movements/subjects, and places every @speaks/@narrates line verbatim exactly once. Narration
the planner lifts from the prompt's own quotes is kept only when its words appear there verbatim.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

from .. import settings
from . import look as looklib
from .llm import chat_json
from .models import FPS, LOCKED_RE, LOOK_FIELDS, locked_lines, mentions

PLANNER_VERSION = "4"
FLOOR_HOLD = 1.2  # OpenH3-IR's minimum shot hold
MAX_SHOTS_PER_MINUTE = 50

HEURISTIC_LOOK = {"director": "none", "genre": "drama", "era": "contemporary", "tempo": "dynamic",
                  "cameraBody": "digital", "lens": "spherical", "aperture": "f4", "lighting": "window",
                  "palette": "teal_orange"}
FRAMING_CYCLE = ("wide", "medium", "close", "medium_wide", "extreme_close", "medium_close", "full", "insert")
MOVEMENT_CYCLE = ("push_in", "arc", "truck_right", "static", "pull_out", "follow", "crane_up", "creep_in")


class PlanError(ValueError):
    pass


SCENE_ONLY = ("tempo",)  # how a scene is cut belongs to that scene, never to the next one


def effective_look(look: dict[str, Any], resolved: dict[str, Any], own: bool = False) -> dict[str, Any]:
    """'auto' fields take an earlier resolution when there is one: the project's (look fields only;
    the tempo one dance scene chose must not make every later scene a single shot) or, with
    own=True, the scene's own plan."""
    out = dict(look)
    for f in LOOK_FIELDS:
        if out.get(f) == "auto" and resolved.get(f) and (own or f not in SCENE_ONLY):
            out[f] = resolved[f]
    return out


def plan_hash(scene: dict[str, Any], look: dict[str, Any], subjects: list[dict[str, Any]],
              audio: dict[str, Any], method: str, continuous: bool = False, confidential: bool = False) -> str:
    payload = {
        "v": PLANNER_VERSION, "method": method, "prompt": scene.get("prompt", ""),
        "duration": round(float(scene["durationS"]), 3), "look": look, "audio": audio,
        **({"continuous": True} if continuous else {}),
        **({"confidential": True} if confidential else {}),
        "subjects": [(s["handle"], s["kind"], s.get("descriptor"), s.get("details")) for s in subjects],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- prompts

def _schema(handles: list[str], auto_fields: list[str]) -> dict[str, Any]:
    lib = looklib.library()
    look_props = {f: {"type": "string", "enum": [o["id"] for o in lib[f]]} for f in auto_fields}
    subject_enum = {"type": "string", "enum": handles} if handles else {"type": "string"}
    speaker_enum = {"type": "string", "enum": [*handles, ""]} if handles else {"type": "string"}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["summary", "soundscape", "music", "typography", "look", "shots"],
        "properties": {
            "summary": {"type": "string"},
            "typography": {"type": "string"},
            "soundscape": {"type": "string"},
            "music": {"type": "string"},
            "look": {"type": "object", "additionalProperties": False, "required": list(look_props),
                     "properties": look_props},
            "shots": {
                "type": "array", "minItems": 1, "maxItems": 60,
                "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["startS", "framing", "movement", "subjects", "action", "performance",
                                 "dialogue", "sound"],
                    "properties": {
                        "startS": {"type": "number"},
                        "framing": {"type": "string", "enum": [o["id"] for o in lib["framing"]]},
                        "movement": {"type": "string", "enum": [o["id"] for o in lib["movement"]]},
                        "subjects": {"type": "array", "items": subject_enum},
                        "action": {"type": "string"},
                        "performance": {"type": "array", "items": {
                            "type": "object", "additionalProperties": False,
                            "required": ["subject", "emotion", "intensity"],
                            "properties": {"subject": subject_enum,
                                           "emotion": {"type": "string", "enum": [o["id"] for o in lib["emotion"]]},
                                           "intensity": {"type": "integer", "enum": [1, 2, 3]}}}},
                        "dialogue": {"type": "array", "items": {
                            "type": "object", "additionalProperties": False,
                            "required": ["speaker", "line", "delivery", "voiceover"],
                            "properties": {"speaker": speaker_enum, "line": {"type": "string"},
                                           "delivery": {"type": "string"},
                                           "voiceover": {"type": "boolean"}}}},
                        "sound": {"type": "string"},
                    },
                },
            },
        },
    }


SYSTEM = """You are a feature-film director and first AD planning one scene for MiniMax H3, a text-to-video model that renders picture and sound together.

Write a shot list for the scene. Rules:
- The scene description is the brief you must deliver. Every action, beat and instruction in it appears in some shot, in the order the user wrote it ("then", "after", "finally"), at the moment it is asked for: a camera move or framing the user names (a slow push in, a close up at the end, an overhead shot) becomes that shot's framing/movement; wardrobe, props, setting, counts and who does what are kept exactly. Never drop, merge away or reorder something the user asked for, and never swap who does it.
- Unless the tempo is a single shot, give each distinct beat of the description its own shot (an action, a reaction, an exit), and when the user says how the scene ends (end on a close up, push in on her face as the door closes) that is the last shot, with that framing and movement. One shot holds one or two actions, never a whole sequence.
- Shots are contiguous: shot 1 starts at 0.0 and each later shot starts where the previous one ends. The last shot ends at the scene duration. Respect the tempo's hold lengths.
- framing and movement come from the allowed lists only. Vary them shot to shot so the edit has rhythm and every shot shows something new (new side, distance, state or reveal). Never describe camera movement inside `action`; the movement field carries it.
- action: 2-4 present-tense sentences (about 40-80 words) of concrete visible action, setting, light, texture and motion for that shot. Refer to subjects only as @handle (e.g. "@maya pushes the door open"). Phrase everything positively: describe what is there, never "no X" or "without X".
- Every clip of the scene is rendered on its own, from only its own shots, so each shot's action must stand on its own. Name recurring subjects by @handle, and each time a recurring prop, place, wardrobe or piece of food without a @handle reappears, restate the details that identify it (shape, material, colour, distinguishing marks) instead of pointing back at an earlier shot: never "the same tray", "the established phrase", "as before" or "the previous shot". Never mention times or seconds inside `action`; startS carries the timing.
- Only the listed subjects exist as recurring characters/products; extras may be described generically. Do not invent brand names, logos or readable text that the scene does not ask for.
- performance: for people in the shot, an emotion and intensity (1 subtle, 2 clear, 3 strong).
- dialogue: spoken words are never invented or reworded. Place every locked line given, copied character for character, each exactly once, in order, in the shot where it fits; a locked line marked narrator is an off-screen voice-over (voiceover true, speaker ""), every other one is spoken by its @handle (voiceover false). Narration or voice-over that the scene description writes out in quotes (for example lines under a "Narrator:" heading) is placed too: copy each quoted line character for character, without its quotation marks, into the shot covering its moment in the script, with voiceover true and speaker "", and put pauses or delivery notes in `delivery`. Never write a spoken line that is not a locked line or a quoted line of the description.
- sound: one short clause of synchronized sound for the shot (footsteps, a door, rain), or empty.
- summary: one sentence saying what the scene shows, using @handles.
- typography: when the scene puts words on screen, ONE sentence about the lettering alone (it is repeated into every clip that shows text, so it never names subjects, products, labels, objects, the words themselves, timings or particular shots), fixing how every piece of on-screen text looks: typeface style and weight, colour, size relative to the frame, position in frame, and how it appears and leaves (for example "oxblood geometric sans-serif, medium weight, about a tenth of the frame height, centred in the upper third, soft one-second fades"), following any typography the scene asks for. Empty when nothing is written on screen. This field only describes the look: every piece of on-screen text the scene asks for must still appear in the `action` of the shot where it shows, as its exact words in double quotes (for example: The words "Into the cold." fade in above @tray), without restating the look.
- soundscape: 1-3 sentences of ambience and foley for the whole scene, no music.
- music: one sentence describing a score that suits the scene, or "N/A" when music is off.
- look: for each field listed as auto, choose the option that best serves the scene."""

CONTINUOUS_RULES = """This scene is ONE CONTINUOUS TAKE. These rules override the ones above where they differ:
- The camera never cuts. Each item in `shots` is a beat of the same unbroken shot, and the camera travels from one beat's framing into the next through the beat's movement. Step between neighbouring framings (wide to medium_wide, medium to medium_close) and pick the movement that gets there: push_in or creep_in to go closer, pull_out to go wider, arc or truck to change side, static to hold.
- Beats last 4-8 s, never under 3 s.
- Each beat's action opens in exactly the state the previous beat ended: same place, pose, wardrobe, props, light and time. Begin with how the previous beat left things, then move the action forward. The action only progresses; it never restarts or repeats an earlier moment.
- One location, continuous time, no time jumps."""

VERTICAL_MOBILE_RULES = """VERTICAL 9:16 MOBILE & INSTAGRAM REELS COMPOSITION RULES (NON-NEGOTIABLE):
- Phone screens are tall (9:19.5) and aspect-fill crops ~10% off the left and right edges, while Instagram UI overlays cover the top 14%, bottom 28%, and right 14% of the frame.
- PRODUCT PROPORTION & BREATHING ROOM: For product/pouch shots, use `medium` or `medium_wide` framing (NOT `close` or `extreme_close`) so a single pouch occupies roughly 35-55% of frame width with generous surrounding environment and clean negative space on all 4 sides. Never frame a pouch edge-to-edge filling the screen.
- SAFE-ZONE TYPOGRAPHY: Every on-screen title or caption MUST sit comfortably inside the Instagram mobile safe zone (middle vertical band between 18% and 68% of frame height, max ~60-65% of frame width with generous left/right margins). NEVER place text at the very top edge, bottom edge, or full-width edge-to-edge, and NEVER let text overlap printed brand logos/wordmarks or people's faces.
- POSITIVE PHRASING ONLY: Never mention banned objects/logos/text after "no" or "without" (e.g. never write "no OAVA logo" or "no fresh fruit"); describe only what IS in the frame."""
CONTINUOUS_MIN_HOLD = 3.0
CONTINUOUS_HOLD = 6.0
CONTINUOUS_FRAMINGS = ("wide", "medium_wide", "medium", "medium_close", "close", "medium_close", "medium", "medium_wide")


def _user_prompt(scene: dict[str, Any], look: dict[str, Any], subjects: list[dict[str, Any]],
                 audio: dict[str, Any], auto_fields: list[str], context: str, continuous: bool = False) -> str:
    lib = looklib.library()
    duration = float(scene["durationS"])
    tempo = looklib.tempo(look)
    if continuous:
        tempo_line = (f"Tempo: one continuous take with no cuts; beats of {CONTINUOUS_MIN_HOLD + 1:g}-8 s, "
                      f"never shorter than {CONTINUOUS_MIN_HOLD:g} s.")
    elif tempo is None:
        tempo_line = "Tempo: choose it (calm 4-6 s holds, dynamic 2-3 s, chaotic 1.2-1.8 s, or a single shot)."
    elif tempo["id"] == "single":
        tempo_line = "Tempo: single shot. Write exactly one shot covering the whole scene."
    else:
        lo, hi = tempo["typical"]
        tempo_line = f"Tempo: {tempo['label']}, typical holds {lo:g}-{hi:g} s, never shorter than {tempo['min']:g} s."
    subj_lines = [f"- @{s['handle']} ({s['kind']}): {s.get('descriptor') or s['handle']}"
                  + (f"; {s['details']}" if s.get("details") else "") for s in subjects] or ["- none"]
    fixed = []
    for f in LOOK_FIELDS:
        if f in auto_fields:
            continue
        opt = looklib.option(f, look.get(f))
        if opt:
            fixed.append(f"- {f}: {opt['label']}")
    lines = locked_lines(scene.get("prompt", ""))
    locked = [f'- narrator (voice-over): "{ln["line"]}"' if ln.get("voiceover") else
              f'- @{ln["speaker"] or "?"}: "{ln["line"]}"' for ln in lines] or ["- none"]
    director = looklib.director_notes(look)
    parts = [
        f"Scene title: {scene.get('title') or 'Untitled'}",
        f"Scene duration: {duration:.3f} s",
        f"Scene description:\n{LOCKED_RE.sub('[locked line]', scene.get('prompt') or '')}",
        tempo_line,
        "Subjects:\n" + "\n".join(subj_lines),
        "Locked dialogue lines (verbatim):\n" + "\n".join(locked),
        "Look already decided:\n" + ("\n".join(fixed) or "- nothing"),
        "Look fields to choose (auto): " + (", ".join(auto_fields) or "none"),
        f"Music: {'off (write N/A)' if audio.get('music') == 'none' else 'on'}"
        + (f"; direction: {audio['musicNote']}" if audio.get("musicNote") else ""),
        "Allowed framings: " + ", ".join(o["id"] for o in lib["framing"]),
        "Allowed movements: " + ", ".join(f"{o['id']} ({o['label']})" for o in lib["movement"]),
    ]
    if director:
        parts.append(f"Director's taste (follow it where the scene leaves room):\n{director}")
    if context:
        parts.append(context)
    return "\n\n".join(parts)


MOTION_RULES = """Motion reference: the user wants characters to perform the movement recorded in a motion video (below).
- Put the motion subject's @handle in `subjects` of every shot in which the performers do that movement, next to the performers' handles.
- In those shots, `action` describes exactly the moves the video shows during that shot's time range (the scene runs on the video 1:1 from 0 s), done by the performers, using their @handles and the @motion handle, e.g. "@lena and @marcus do the @dance routine: they step apart, spin once and meet again". Never invent other choreography or actions the video does not show; add only expression, interaction, wardrobe and setting the user asked for. Do not write timestamps or second counts inside `action`; startS carries the timing.
- Past the end of the motion video the performers have no recorded moves: continue the scene naturally from their last pose.
- Cut points follow the video's own timestamped beats and camera changes across the full scene duration (typically 3-6 s per shot unless tempo is explicitly single); give each timestamped beat or camera cut its own contiguous shot."""


def scene_context(previous: str = "", motion_notes: str = "") -> str:
    """The free-text context block of the planner's user prompt."""
    parts = []
    if previous:
        parts.append(f"Continuity from the previous scene:\n{previous}")
    if motion_notes:
        parts.append(f"{MOTION_RULES}\n\n{motion_notes}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- heuristic

def _sentences(text: str) -> list[tuple[str, list[str]]]:
    """(sentence without locked lines, the locked lines it contained)."""
    lines: list[str] = []

    def hold(m: re.Match) -> str:
        lines.append(m.group(2))
        return f" \u27e6{len(lines) - 1}\u27e7"

    marked = LOCKED_RE.sub(hold, text or "")
    out = []
    for p in re.split(r"(?<=[.!?])\s+|\n+", marked):
        found = [lines[int(k)] for k in re.findall(r"\u27e6(\d+)\u27e7", p)]
        clean = re.sub(r"\s*\u27e6\d+\u27e7", "", p).strip().rstrip(":").strip()
        if clean or found:
            out.append((clean or "The moment holds.", found))
    return out or [("The scene unfolds.", [])]


def heuristic_plan(scene: dict[str, Any], look: dict[str, Any], subjects: list[dict[str, Any]],
                   audio: dict[str, Any], auto_fields: list[str], continuous: bool = False) -> dict[str, Any]:
    duration = float(scene["durationS"])
    resolved = {f: HEURISTIC_LOOK[f] for f in auto_fields}
    tempo = looklib.tempo({**look, **resolved}) or looklib.option("tempo", "dynamic")
    if continuous:
        n = max(1, round(duration / CONTINUOUS_HOLD))
    elif tempo["id"] == "single":
        n = 1
    else:
        hold = sum(tempo["typical"]) / 2
        n = max(1, round(duration / hold))
    sents = _sentences(scene.get("prompt", ""))
    n = min(n, len(sents))  # one shot per written beat; never repeat a sentence to fill time
    known = [s["handle"] for s in subjects]
    shots = []
    for i in range(n):
        action, said = sents[i % len(sents)]
        in_shot = [h for h in mentions(action) if h in known] or known[:1]
        if continuous:
            framing = CONTINUOUS_FRAMINGS[i % len(CONTINUOUS_FRAMINGS)]
            closer = 1 <= i % len(CONTINUOUS_FRAMINGS) <= 4
            movement = "static" if i == 0 else ("push_in" if closer else "pull_out")
        else:
            framing, movement = FRAMING_CYCLE[i % len(FRAMING_CYCLE)], MOVEMENT_CYCLE[i % len(MOVEMENT_CYCLE)]
        shots.append({
            "startS": duration * i / n, "framing": framing,
            "movement": movement, "subjects": in_shot, "action": action,
            "performance": [], "sound": "",
            "dialogue": [{"speaker": in_shot[0] if in_shot else "", "line": ln, "delivery": ""}
                         for ln in said] if i < len(sents) else [],
        })
    return {
        "summary": sents[0][0],
        "soundscape": "Natural ambience of the setting with subtle room tone and close foley.",
        "music": "N/A" if audio.get("music") == "none" else "A restrained cinematic score that builds gently.",
        "typography": "", "look": resolved, "shots": shots,
    }


# ---------------------------------------------------------------- post-processing

def _snap(t: float) -> float:
    return round(round(t * FPS) / FPS, 4)


def normalize(raw: dict[str, Any], scene: dict[str, Any], look: dict[str, Any],
              subjects: list[dict[str, Any]], auto_fields: list[str], continuous: bool = False) -> dict[str, Any]:
    duration = float(scene["durationS"])
    known = {s["handle"] for s in subjects}
    characters = [s["handle"] for s in subjects if s["kind"] == "character"]
    lib = looklib.library()
    framings = {o["id"] for o in lib["framing"]}
    movements = {o["id"] for o in lib["movement"]}
    emotions = {o["id"] for o in lib["emotion"]}
    warnings: list[str] = []

    resolved = {}
    for f in auto_fields:
        v = (raw.get("look") or {}).get(f)
        resolved[f] = v if v in {o["id"] for o in lib.get(f, [])} else HEURISTIC_LOOK[f]
    tempo = looklib.tempo({**look, **resolved})
    min_hold = max(FLOOR_HOLD, float(tempo["min"])) if tempo and tempo["id"] != "single" else FLOOR_HOLD
    if continuous:
        min_hold = max(FLOOR_HOLD, CONTINUOUS_MIN_HOLD)
    if min_hold > duration:
        min_hold = duration

    items = [s for s in (raw.get("shots") or []) if isinstance(s, dict)]
    if tempo and tempo["id"] == "single" and not continuous:
        items = items[:1]
    items.sort(key=lambda s: float(s.get("startS") or 0))
    shots: list[dict[str, Any]] = []
    for s in items:
        start = 0.0 if not shots else _snap(max(0.0, float(s.get("startS") or 0)))
        if shots and (start - shots[-1]["startS"] < min_hold - 1e-6 or duration - start < min_hold - 1e-6):
            # too short to hold: fold its action into the previous shot rather than drop it
            prev = shots[-1]
            extra = str(s.get("action") or "").strip()
            if extra and extra not in prev["action"]:
                prev["action"] = f"{prev['action']} {extra}".strip()
            prev["dialogue"] += [d for d in s.get("dialogue") or [] if isinstance(d, dict)]
            continue
        subs = [h.lower().lstrip("@") for h in s.get("subjects") or [] if isinstance(h, str)]
        action = str(s.get("action") or "").strip() or "The scene continues."
        subs = list(dict.fromkeys([h for h in subs if h in known] + [h for h in mentions(action) if h in known]))
        perf = []
        for p in s.get("performance") or []:
            if not isinstance(p, dict):
                continue
            h = str(p.get("subject") or "").lower().lstrip("@")
            if h in known and p.get("emotion") in emotions:
                perf.append({"subject": h, "emotion": p["emotion"], "intensity": max(1, min(3, int(p.get("intensity") or 2)))})
        shots.append({
            "idx": len(shots), "startS": start,
            "framing": s.get("framing") if s.get("framing") in framings else "medium",
            "movement": s.get("movement") if s.get("movement") in movements else "static",
            "camera": None, "subjects": subs, "action": action, "performance": perf,
            "dialogue": [d for d in s.get("dialogue") or [] if isinstance(d, dict)],
            "sound": str(s.get("sound") or "").strip(),
        })
    if not shots:
        raise PlanError("The planner returned no usable shots.")
    if not continuous and len(shots) > max(1, int(duration / 60 * MAX_SHOTS_PER_MINUTE) + 1):
        warnings.append("The plan has an unusually high cut count for its length.")

    _place_dialogue(shots, scene.get("prompt", ""), known, characters, warnings)
    if str(raw.get("typography") or "").strip() and not any(QUOTED_RE.search(s["action"]) for s in shots):
        warnings.append("The plan sets an on-screen text style but no shot shows any text; re-plan or add the "
                        "words to the shots.")
    for s in shots:
        s["idx"] = shots.index(s)
    return {
        "shots": shots,
        "summary": str(raw.get("summary") or "").strip(),
        "soundscape": str(raw.get("soundscape") or "").strip(),
        "music": str(raw.get("music") or "").strip(),
        "typography": str(raw.get("typography") or "").strip(),
        "resolvedLook": resolved,
        "tempo": (tempo or {}).get("id", "auto"),
        "warnings": warnings,
    }


def _place_dialogue(shots: list[dict[str, Any]], prompt: str, known: set[str], characters: list[str],
                    warnings: list[str]) -> None:
    """Every locked line exactly once, verbatim. A voice-over line the planner lifted from the
    prompt's own text is kept when its words appear there verbatim; anything else is dropped."""
    locked = locked_lines(prompt)
    remaining = [dict(ln) for ln in locked]
    proposed = [(i, d) for i, s in enumerate(shots) for d in s["dialogue"]]
    for s in shots:
        s["dialogue"] = []
    source = _flat(prompt)
    lifted: set[str] = set()
    invented = 0
    placed: list[tuple[int, dict[str, Any]]] = []
    for i, d in proposed:
        line = str(d.get("line") or "").strip()
        match = next((ln for ln in remaining if ln["line"].strip() == line), None)
        if match is not None:
            remaining.remove(match)
        elif d.get("voiceover") and line and _flat(line) in source and _flat(line) not in lifted \
                and not any(ln["line"].strip() == line for ln in locked):
            lifted.add(_flat(line))
            match = {"line": line, "speaker": None, "voiceover": True}
        else:
            invented += 1
            continue
        placed.append((i, match | {"delivery": str(d.get("delivery") or "").strip(),
                                    "proposedSpeaker": str(d.get("speaker") or "").lower().lstrip("@")}))
    if invented:
        warnings.append(f"Dropped {invented} spoken line(s) the planner wrote that are neither locked lines "
                        "nor quoted in the scene description.")
    # Lines the model left out go to the shot whose subjects include the speaker, else spread in order.
    for k, ln in enumerate(remaining):
        idx = next((i for i, s in enumerate(shots) if ln["speaker"] and ln["speaker"] in s["subjects"]), None)
        if idx is None:
            idx = min(len(shots) - 1, round(k * len(shots) / max(1, len(remaining))))
        placed.append((idx, ln | {"delivery": "", "proposedSpeaker": ""}))
    placed.sort(key=lambda p: source.find(_flat(p[1]["line"])))
    for i, ln in placed:
        voiceover = bool(ln.get("voiceover"))
        if voiceover:
            speaker = ln["speaker"] if ln["speaker"] in known else None
        else:
            speaker = ln["speaker"] if ln["speaker"] in known else (
                ln["proposedSpeaker"] if ln["proposedSpeaker"] in known else (characters[0] if characters else None))
        shot = shots[i]
        shot["dialogue"].append({"speaker": speaker, "line": ln["line"], "delivery": ln["delivery"],
                                 "voiceover": voiceover})
        if speaker and not voiceover and speaker not in shot["subjects"]:
            shot["subjects"].append(speaker)


def _flat(text: str) -> str:
    """For finding a line in the prompt: one space for any run of whitespace, plain quote marks."""
    return " ".join(text.translate(QUOTES).split())


QUOTED_RE = re.compile(r'[\u201c"][^\u201d"]{1,120}[\u201d"]')
QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


# ---------------------------------------------------------------- entry point

async def plan_scene(scene: dict[str, Any], look: dict[str, Any], subjects: list[dict[str, Any]],
                     audio: dict[str, Any], method: str, context: str = "", continuous: bool = False,
                     motion: dict[str, Any] | None = None, motion_notes: str = "",
                     aspect: str = "") -> dict[str, Any]:
    """`look` is the scene's effective look with earlier project resolutions already applied.
    `continuous` plans one unbroken take: the shots are beats joined by camera moves, not cuts.
    `motion` (cine.motion.motion_plan) names motion videos the scene asks characters to perform and
    `motion_notes` what they show; every shot with a performer keeps the motion subject tagged."""
    if float(scene.get("durationS") or 0) <= 0:
        raise PlanError("Set a scene duration first.")
    if not (scene.get("prompt") or "").strip():
        raise PlanError("Write a scene prompt first.")
    context = scene_context(context, motion_notes if motion else "")
    relevant, auto_fields = relevant_subjects(scene, subjects), auto_look_fields(look)
    extra_rules = VERTICAL_MOBILE_RULES if aspect == "9:16" else ""
    record = None
    if method == "llm":
        remote = settings.remote("planner")
        if remote and settings.confidential():
            from . import confidential
            raw, record = await confidential.plan(scene, look, relevant, audio, auto_fields, context, continuous, remote)
        else:
            system, user, schema = planner_prompt(scene, look, relevant, audio, auto_fields, context, continuous,
                                                  extra_rules=extra_rules)
            raw = await chat_json(system, user, schema, name="shot_plan",
                                  thinking=settings.thinking("planner"), remote=remote)
    else:
        raw = heuristic_plan(scene, look, relevant, audio, auto_fields, continuous)
    out = normalize(raw, scene, look, relevant, auto_fields, continuous)
    for handle, m in (motion or {}).items():
        doers = set(m.get("performers") or [])
        for s in out["shots"]:
            if handle not in s["subjects"] and (not doers or doers & set(s["subjects"])):
                s["subjects"].append(handle)
    char_handles = {s["handle"] for s in relevant if s.get("kind") == "character"}
    style_handles = [s["handle"] for s in relevant if s.get("kind") == "style"]
    if style_handles and char_handles:
        for s in out["shots"]:
            if char_handles & set(s["subjects"]):
                for sh in style_handles:
                    if sh not in s["subjects"]:
                        s["subjects"].append(sh)
    if record:
        out["confidential"] = record
        out["warnings"] = record.get("warnings", []) + out["warnings"]
    if audio.get("music") == "none":
        out["music"] = "N/A"
    out["method"] = method
    out["at"] = time.time()
    return out


def relevant_subjects(scene: dict[str, Any], subjects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    used = set(mentions(scene.get("prompt", "")))
    return [s for s in subjects if s["handle"] in used or s.get("pinned")] or subjects


def auto_look_fields(look: dict[str, Any]) -> list[str]:
    return [f for f in LOOK_FIELDS if look.get(f) == "auto"]


def planner_prompt(scene: dict[str, Any], look: dict[str, Any], subjects: list[dict[str, Any]],
                   audio: dict[str, Any], auto_fields: list[str], context: str = "",
                   continuous: bool = False, extra_rules: str = "") -> tuple[str, str, dict[str, Any]]:
    """(system, user, schema) of the shot-planning call."""
    system = f"{SYSTEM}\n\n{CONTINUOUS_RULES}" if continuous else SYSTEM
    if extra_rules:
        system = f"{system}\n\n{extra_rules}"
    return (system, _user_prompt(scene, look, subjects, audio, auto_fields, context, continuous),
            _schema([s["handle"] for s in subjects], auto_fields))
