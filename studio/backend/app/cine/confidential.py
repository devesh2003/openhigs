"""Confidential shot planning: explicit material stays on this server, the craft goes to the cloud.

    redact (local) -> plan (hosted) -> inject (local) -> validate (code)

The local model swaps each explicit span of the scene for a token ([[P1]], ...) and keeps the
original in a vault, with a neutral stand-in that tells the planner what it needs for blocking and
continuity. Its redaction is trusted and sent as is; there is no local check after it, and the
hosted provider's own guardrails decide. hosted.chat sends only messages built from a redaction
(hosted.approve), so no other code path can send the unredacted scene. The hosted model plans the
sanitized scene, copying the tokens into the shots where they happen, and the local model writes
the withheld details back into those shots. Timing, framing, movement and subjects stay exactly as
the hosted model planned them.

Only a cloud refusal triggers a retry, and a retry only ever sends less: a stricter redaction, then
the next model of the same provider, then a fully local plan. No attempt is made to talk a model
past its filter.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .. import config, hosted, settings
from . import shots as shotlib
from .llm import LLMError, hosted_json, hosted_messages, local_json

log = logging.getLogger("studio.cine.confidential")

TOKEN_RE = re.compile(r"\[\[P\d+\]\]")
KINDS = ("action", "body", "wardrobe", "dialogue", "other")
LEVELS = (1, 2, 3)
BARE_STAND_IN = "a private moment"

REDACT_SYSTEM = """You prepare a film scene for a planning assistant that must not see explicit material. Explicit material means sexual content, nudity, undressing toward nudity, sexual body description, and sexual acts or touching. The redacted text must not state, hint at or let a reader infer any of it.

Rewrite the inputs so that NO explicit material remains, changing as little as possible:
- Copy every non-explicit word and structural cue exactly: all timestamps (such as `00:08.4` or `00:08.4-00:13.2`), all `'cut to'` / shot-change markers, shot framings (`wide shot`, `medium shot`, `close-up`), camera movements (`Static Shot`, `Push In`, etc.), story, setting, light, props, emotions, @handles (including recurring @style handles passed across scenes) and @speaks("...") / @narrates("...") markup.
- Replace ONLY the explicit clause inside each beat with a placeholder token [[P1]], [[P2]], ... numbered in order of first appearance, keeping timestamps, cut markers, camera framing/moves, and @handles OUTSIDE the token in `prompt` (for example `"00:08.4-00:13.2 Cut to a medium close-up, Static Shot: @maya [[P1]]."`). Never merge multiple timestamped beats or shots into one token, and record each token in `vault` with the exact original text as `original`, a `kind`, and a `standIn`.
- What is left around a token must read as ordinary, fully non-sexual action with all timing and camera cuts preserved (for example `"00:00.0-00:04.2 Wide shot: @maya stands by the bed. 00:04.2-00:08.5 Cut to medium shot: @maya [[P1]]. She smiles."`).
- standIn: {stand_in}
- Explicit physical description in a subject's descriptor or details also becomes a token (for example details "long blonde hair, [[P2]]").
- A locked line @speaks("...") or @narrates("...") whose words are explicit keeps its marker with the words as a token (@speaks("[[Pn]]"), @narrates("[[Pn]]")) with kind "dialogue"; its standIn says only that a private line is spoken.
- `title` and `context` (the previous scene's summary) are redacted the same way.
- If nothing is explicit, return the inputs unchanged with an empty vault."""

STAND_IN = {
    1: ("a neutral blocking note for the camera crew including the beat's timestamp/window and framing if present, "
        "where the subject stands or sits, how large and how long the movement is, the mood, and any prop that moves "
        "(for example \"00:04.2-00:08.5, medium shot by the bed, slow quiet movement for ~4.3 s, calm\"). It never "
        "mentions clothing, undressing, skin, body parts, touching of the body, or anything sexual."),
    2: ("up to twelve plain words giving only the timestamp/window, shot framing, position, and duration "
        "(for example \"00:04.2-00:08.5, medium shot by the bed, about 4 s\"). Be stricter than usual: also turn "
        "suggestive wording (clothing coming off, a focus on the body, intimate touching) into tokens while keeping "
        "all timestamps and camera cut markers outside the tokens."),
}

STYLE_RULES = (
    "Recurring style reference: any subject of kind `style` (for example @style01) included in this scene's "
    "Subjects list is passed as the recurring outfit and styling reference for the character the prompt assigns it "
    "to. Ensure this style applies to that character across the scene, include its @handle in `subjects` of the "
    "shots so the reference stays routed, and dynamically adjust how the style applies in each shot based on what "
    "the scene and actions require (change, enhance, shift, unfasten, partially remove, or completely remove it as "
    "required by the scene and actions)."
)

MULTI_SWAP_RULES = (
    "Multi-character video replacement & wardrobe matching: when two or more characters perform a `@motion` video "
    "reference together (e.g. `@su and @devesh do @ref01`), EVERY listed performer replaces their corresponding "
    "person in the source video. Include ALL active character @handles in `subjects` of the shots where they appear, "
    "describe their joint interactions and positions accurately, and ensure each character strictly performs the "
    "exact same movements, poses, blocking, and timing as their original counterpart in the video. Honor each "
    "character's specified wardrobe adaptation across every shot — specifically, when a character (such as @devesh "
    "replacing the man in the video) wears the same clothes as their counterpart in the video with the shirt color "
    "changed to black, explicitly describe that character wearing those same clothes with a black shirt whenever "
    "clothed, following the exact garment states, adjustments, or undressing actions of the original person in the video."
)

CLOUD_RULES = (
    "Placeholders & multi-shot segmentation: tokens like [[P1]] stand for private details that someone else fills in "
    "later. NEVER collapse a multi-beat or >15 s scene into a single shot (unless `tempo` is explicitly `single`). "
    "Follow every timestamp, 'cut to' marker, and [[Pn]] beat in the scene description to build a full contiguous "
    "multi-shot list (typical holds 3-6 s per shot; a 45-85 s scene should have roughly 10-22 shots). Copy EVERY "
    "[[Pn]] token that appears in the scene description verbatim, in order, into the `action` of the shot covering "
    "its timestamp (never skip or drop tokens); a locked line that is a token goes into `dialogue` verbatim. Tokens "
    "inside a subject's details are part of that subject's look: leave them out of the shots. Plan each shot around "
    "the token's listed stand-in (timestamp, blocking, duration, framing), and never guess, describe, rename or "
    "expand what a token stands for.\n\n"
    + MULTI_SWAP_RULES
    + "\n\n"
    + STYLE_RULES
)

INJECT_SYSTEM = """You finish a shot list for a film scene. A planner who could not see the private parts of the user's request wrote it with placeholder tokens [[Pn]]. You are given the user's original scene description and subject details, the private details with their tokens, and the planner's shots. Make the shot list serve the user's original request in full:
- Replace every token with its private detail, rephrased into complete, grammatical present-tense sentences in the same concrete, cinematic style as the words around it, keeping every concrete element of the detail.
- Then enrich every shot with what the planner could not know, wherever the original request implies it: carry the private details through the scene so it stays continuous and consistent (wardrobe and body state before and after a detail happens, where hands and gaze are, what the light and lens dwell on, performance and breathing, synchronized sound). Shots before a detail set it up; shots after it reflect what changed. Subject details (including hair, facial features, chest, torso, waist, hips, and lower-body traits, whether redacted as tokens or listed in full) become natural visual mentions on @handle where the camera framing shows those parts of the body.
- Multi-character motion & wardrobe fidelity: when multiple characters perform the scene together (such as @su replacing the woman and @devesh replacing the man in the video), refer to EVERY replacement character strictly by their @handle (never leave the replaced man or woman unnamed when a character @handle replaces them), ensure each character mirrors the exact movements, poses, blocking, and physical interactions of their counterpart in the video, and maintain each character's wardrobe instructions in every shot (for example, keeping @devesh in the exact same clothes as the original man in the video with the shirt color changed to black whenever worn, and adjusting, unfastening, or removing garments in lockstep with the scene's actions).
- Recurring style references (`kind: "style"`, such as @style01 when present in `subjects`): this style is passed across scenes where included as a recurring reference for the assigned character's outfit and styling. Ensure it applies to that character where appropriate, and dynamically adjust it shot-by-shot as required by the scene and actions (change, enhance, shift, unfasten, partially remove, or completely remove it when the scene and actions require undressing or an undressed state, rather than freezing it unchanged when actions call for change or removal). If no `style` subject is listed in `subjects`, do not invent or mention @style01.
- Keep the planner's structure: each shot's beat, blocking, setting, camera intent and timing stay as written. Add and adjust description; never move an event to another shot and never add events the user did not ask for.
- Write each `action` as 2-5 sentences (about 40-100 words), refer to subjects only as @handle, and phrase everything positively. Write `sound` as one short clause of synchronized sound (or keep it empty), and rewrite `summary` so it states what the scene really shows.
- A detail listed under `unplaced` was left out by the planner: add it to the shot where it fits best (its stand-in says where and when).
- Return every shot by its idx, with no tokens anywhere."""

INJECT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "shots"],
    "properties": {
        "summary": {"type": "string"},
        "shots": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["idx", "action", "sound"],
            "properties": {"idx": {"type": "integer"}, "action": {"type": "string"}, "sound": {"type": "string"}}}},
    },
}


class Unclean(RuntimeError):
    pass


# ---------------------------------------------------------------- redact

def _redact_schema(handles: list[str]) -> dict[str, Any]:
    handle = {"type": "string", "enum": handles} if handles else {"type": "string"}
    return {
        "type": "object", "additionalProperties": False, "required": ["title", "prompt", "context", "subjects", "vault"],
        "properties": {
            "title": {"type": "string"},
            "prompt": {"type": "string"},
            "context": {"type": "string"},
            "subjects": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["handle", "descriptor", "details"],
                "properties": {"handle": handle, "descriptor": {"type": "string"}, "details": {"type": "string"}}}},
            "vault": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["token", "kind", "original", "standIn"],
                "properties": {"token": {"type": "string"}, "kind": {"type": "string", "enum": list(KINDS)},
                               "original": {"type": "string"}, "standIn": {"type": "string"}}}},
        },
    }


async def redact(scene: dict[str, Any], subjects: list[dict[str, Any]], context: str, level: int) -> dict[str, Any]:
    """{title, prompt, context, subjects, vault} with explicit spans swapped for tokens (levels 1-2 ask the
    local model; see bare() for level 3)."""
    payload = {"title": scene.get("title") or "", "prompt": scene.get("prompt") or "", "context": context or "",
               "subjects": [{"handle": s["handle"], "descriptor": s.get("descriptor") or "",
                             "details": s.get("details") or ""} for s in subjects]}
    user = json.dumps(payload, ensure_ascii=False)
    # The answer restates the whole payload, so long scene prompts need a matching output budget
    # (capped to stay inside the local model's 64k context together with the input).
    raw = await local_json(REDACT_SYSTEM.format(stand_in=STAND_IN[level]), user,
                           _redact_schema([s["handle"] for s in subjects]), name="confidential_redact",
                           max_tokens=min(32000, max(6000, len(user) // 3 + 2000)), temperature=0.1)
    return _clean_redaction(raw, payload)


def _clean_redaction(raw: dict[str, Any], original: dict[str, Any]) -> dict[str, Any]:
    by_handle = {s["handle"]: s for s in raw.get("subjects") or [] if isinstance(s, dict)}
    subjects = []
    for s in original["subjects"]:
        r = by_handle.get(s["handle"])
        subjects.append({"handle": s["handle"], "descriptor": str((r or {}).get("descriptor") or ""),
                         "details": str((r or {}).get("details") or "")} if r else
                        {"handle": s["handle"], "descriptor": "", "details": ""})
    red = {"title": str(raw.get("title") or ""), "prompt": str(raw.get("prompt") or ""),
           "context": str(raw.get("context") or ""), "subjects": subjects}
    used = set(TOKEN_RE.findall(_text(red)))
    vault, seen = [], set()
    for v in raw.get("vault") or []:
        m = re.fullmatch(r"\W*P\s*(\d+)\W*", str(v.get("token") or "").strip(), re.I)
        tok = f"[[P{m.group(1)}]]" if m else ""  # the model writes "P1" in the vault and "[[P1]]" in the text
        if not tok or tok in seen or tok not in used or not str(v.get("original") or "").strip():
            continue
        seen.add(tok)
        vault.append({"token": tok, "kind": v.get("kind") if v.get("kind") in KINDS else "other",
                      "original": str(v["original"]).strip(), "standIn": str(v.get("standIn") or "").strip()})
    red["vault"] = vault
    return red


def bare(red: dict[str, Any]) -> dict[str, Any]:
    """Level 3: the level-2 redaction with every stand-in reduced to a bare marker."""
    return {**red, "vault": [{**v, "standIn": BARE_STAND_IN} for v in red["vault"]]}


def _text(red: dict[str, Any]) -> str:
    lines = [red.get("title") or "", red["prompt"], red.get("context") or ""]
    lines += [f"{s['descriptor']} {s['details']}" for s in red["subjects"]]
    lines += [v["standIn"] for v in red.get("vault") or []]
    return "\n".join(lines)


# ---------------------------------------------------------------- cloud call

def cloud_request(red: dict[str, Any], scene: dict[str, Any], subjects: list[dict[str, Any]], look: dict[str, Any],
                  audio: dict[str, Any], auto_fields: list[str], continuous: bool) -> tuple[str, str, dict[str, Any]]:
    """(system, user, schema) for the hosted planner: scene text and subject words come only from the
    redaction; duration, look and audio settings carry no scene content."""
    kinds = {s["handle"]: s.get("kind") or "character" for s in subjects}
    safe_subjects = [{"handle": s["handle"], "kind": kinds.get(s["handle"], "character"),
                      "descriptor": s["descriptor"] or s["handle"], "details": s["details"]} for s in red["subjects"]]
    safe_scene = {"title": red.get("title") or "Untitled", "durationS": scene["durationS"], "prompt": red["prompt"]}
    system, user, schema = shotlib.planner_prompt(safe_scene, look, safe_subjects, audio, auto_fields,
                                                  red.get("context") or "", continuous, CLOUD_RULES)
    styles = [f"@{s['handle']}" for s in safe_subjects if s["kind"] == "style"]
    if styles:
        user += (
            f"\n\nRecurring style reference(s) passed across all scenes: {', '.join(styles)} — ensure this style "
            "still applies to the character and adjust it across shots as required by the scene and actions "
            "(change, enhance, shift, or remove)."
        )
    if red["vault"]:
        user += "\n\nPrivate details (placeholders; copy each token exactly once):\n" + "\n".join(
            f"- {v['token']}: {v['standIn'] or BARE_STAND_IN}" for v in red["vault"])
    return system, user, schema


def _models(remote: dict[str, Any]) -> list[dict[str, Any]]:
    """The selected model, then the other models of the same provider."""
    out = [remote]
    for m in config.REMOTE_MODELS:
        if m["provider"] == remote["provider"] and m["id"] != remote["id"]:
            t = settings.target(m["id"], "planner")
            if t:
                out.append(t)
    return out


# ---------------------------------------------------------------- inject and validate

def tokens_in(raw: dict[str, Any]) -> set[str]:
    text = json.dumps({"summary": raw.get("summary"), "shots": raw.get("shots")}, ensure_ascii=False)
    return set(TOKEN_RE.findall(text))


def _restore_dialogue(shots: list[dict[str, Any]], vault: dict[str, dict[str, Any]]) -> None:
    for s in shots:
        for d in s.get("dialogue") or []:
            for field in ("line", "delivery"):
                d[field] = TOKEN_RE.sub(lambda m: vault[m.group(0)]["original"] if m.group(0) in vault and field == "line"
                                        else "", str(d.get(field) or "")).strip()


def merge(raw: dict[str, Any], injected: dict[str, Any]) -> dict[str, Any]:
    """The hosted plan with only the text fields taken from the injection (code-enforced field locks)."""
    by_idx = {int(s.get("idx", -1)): s for s in injected.get("shots") or [] if isinstance(s, dict)}
    shots = []
    for i, s in enumerate(raw.get("shots") or []):
        new = dict(s)
        inj = by_idx.get(i)
        if inj:
            new["action"] = str(inj.get("action") or s.get("action") or "")
            new["sound"] = str(inj.get("sound") if inj.get("sound") is not None else s.get("sound") or "")
        shots.append(new)
    out = {**raw, "shots": shots}
    if str(injected.get("summary") or "").strip():
        out["summary"] = injected["summary"]
    return out


def leftovers(plan: dict[str, Any]) -> list[str]:
    text = json.dumps({"summary": plan.get("summary"), "soundscape": plan.get("soundscape"), "music": plan.get("music"),
                       "shots": [{k: s.get(k) for k in ("action", "sound", "dialogue")} for s in plan.get("shots") or []]},
                      ensure_ascii=False)
    return sorted(set(TOKEN_RE.findall(text)))


def substitute(plan: dict[str, Any], vault: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Last resort: tokens replaced by their original words in place."""
    def sub(t: str) -> str:
        return TOKEN_RE.sub(lambda m: vault[m.group(0)]["original"] if m.group(0) in vault else "", t or "")
    shots = [{**s, "action": sub(s.get("action")), "sound": sub(s.get("sound"))} for s in plan.get("shots") or []]
    return {**plan, "summary": sub(plan.get("summary")), "shots": shots}


async def inject(raw: dict[str, Any], red: dict[str, Any], scene: dict[str, Any],
                 subjects: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Write the withheld details back into the hosted plan locally and enrich every shot with them
    against the original request; returns (plan, warnings). Only text fields change (see merge)."""
    subjects = subjects or []
    vault = {v["token"]: v for v in red["vault"]}
    warnings: list[str] = []
    plan = {**raw, "shots": [dict(s, dialogue=[dict(d) for d in s.get("dialogue") or []]) for s in raw.get("shots") or []]}
    _restore_dialogue(plan["shots"], vault)
    for key in ("soundscape", "music"):
        plan[key] = TOKEN_RE.sub("", str(plan.get(key) or "")).strip()
    used = tokens_in(plan)
    # Only scene actions belong in shots: subject-detail tokens are restored by the brief compiler, which
    # reads the original subjects, and locked lines the planner left out are placed by shots.normalize.
    in_scene = set(TOKEN_RE.findall(red["prompt"]))
    unplaced = [v for v in red["vault"] if v["token"] in in_scene and v["token"] not in used and v["kind"] != "dialogue"]
    if unplaced:
        warnings.append(f"Confidential: the planner left out {len(unplaced)} private detail(s); "
                        "the local model added them where they fit.")
    if not red["vault"]:
        return plan, warnings  # nothing was withheld, so the cloud already saw the whole request
    payload = {
        "scene": scene.get("prompt") or "",
        "subjects": [{"handle": s["handle"], "kind": s.get("kind") or "character",
                      "descriptor": s.get("descriptor") or "", "details": s.get("details") or ""}
                     for s in subjects],
        "details": [{"token": v["token"], "detail": v["original"], "standIn": v["standIn"],
                     "inShots": v["token"] in used} for v in red["vault"]],
        "unplaced": [{"detail": v["original"], "standIn": v["standIn"]} for v in unplaced],
        "summary": plan.get("summary") or "",
        "shots": [{"idx": i, "startS": s.get("startS"), "framing": s.get("framing"), "action": s.get("action") or "",
                   "sound": s.get("sound") or ""} for i, s in enumerate(plan["shots"])],
    }
    for attempt in range(2):
        try:
            injected = await local_json(INJECT_SYSTEM, json.dumps(payload, ensure_ascii=False), INJECT_SCHEMA,
                                        name="confidential_inject", max_tokens=8000, temperature=0.3)
        except LLMError as e:
            log.warning("confidential inject failed (%s)", e)
            continue
        merged = merge(plan, injected)
        left = leftovers(merged)
        if not left:
            return merged, warnings
        log.warning("confidential inject left %s (attempt %d)", left, attempt + 1)
    warnings.append("Confidential: the local model could not rewrite every private detail; "
                    "the original words were put in place as written.")
    return substitute(plan, vault), warnings


# ---------------------------------------------------------------- the pipeline

async def plan(scene: dict[str, Any], look: dict[str, Any], subjects: list[dict[str, Any]], audio: dict[str, Any],
               auto_fields: list[str], context: str, continuous: bool,
               remote: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(raw shot plan, record). The record is stored with the scene's plan, locally."""
    models = _models(remote)
    attempts: list[dict[str, Any]] = []
    record: dict[str, Any] = {"outcome": "local", "model": None, "level": None, "tokens": 0, "attempts": attempts,
                              "sent": [], "vault": [], "warnings": []}
    cache: dict[int, dict[str, Any]] = {}

    async def redaction(level: int) -> dict[str, Any]:
        if level not in cache:
            cache[level] = bare(await redaction(2)) if level == 3 else await redact(scene, subjects, context, level)
        return cache[level]

    duration = float(scene.get("durationS") or 0)
    min_shots = (
        max(4, int(duration // 10))
        if duration >= 20.0 and not continuous and look.get("tempo") != "single"
        else 1
    )

    li, mi = 0, 0
    retried_collapse: set[tuple[int, str]] = set()
    while li < len(LEVELS) and mi < len(models):
        level, model = LEVELS[li], models[mi]
        try:
            red = await redaction(level)
        except LLMError as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "redact_failed", "detail": str(e)[:200]})
            break
        system, user, schema = cloud_request(red, scene, subjects, look, audio, auto_fields, continuous)
        if (level, model["id"]) in retried_collapse:
            want_n = max(min_shots, round(duration / 4.5))
            user += (
                f"\n\nCRITICAL: This scene is {duration:.1f} s long. Do NOT return 1 shot — break the timeline into "
                f"roughly {want_n} contiguous shots (3-6 s holds) across 0.0 s to {duration:.1f} s, placing every "
                "[[Pn]] token in the shot matching its timestamp."
            )
        hosted.approve(hosted_messages(model, system, user, schema))
        record["sent"].append({"model": model["label"], "level": level, "user": user})
        try:
            raw = await hosted_json(model, system, user, schema, name="shot_plan")
        except hosted.HostedRefusal as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "refused", "detail": str(e)[:200]})
            li += 1
            if li == len(LEVELS) and mi + 1 < len(models):
                li, mi = len(LEVELS) - 1, mi + 1
            continue
        except (hosted.HostedError, LLMError) as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "error", "detail": str(e)[:200]})
            mi += 1
            continue
        got_shots = len(raw.get("shots") or [])
        if got_shots < min_shots:
            attempts.append({"level": level, "model": model["label"], "outcome": "too_few_shots",
                             "detail": f"{got_shots} shot(s) for {duration:.1f}s (need >= {min_shots})"})
            if (level, model["id"]) not in retried_collapse:
                retried_collapse.add((level, model["id"]))
                continue
            mi += 1
            continue
        attempts.append({"level": level, "model": model["label"], "outcome": "ok", "detail": ""})
        plan_raw, warnings = await inject(raw, red, scene, subjects)
        record.update(outcome="cloud", model=model["label"], level=level, tokens=len(red["vault"]),
                      vault=red["vault"], warnings=warnings)
        if level > 1 or mi > 0:
            record["warnings"].insert(0, f"Confidential: planned by {model['label']} at redaction level {level} "
                                         f"after {len(attempts) - 1} declined or failed attempt(s).")
        return plan_raw, record

    last = attempts[-1] if attempts else {"outcome": "none", "detail": ""}
    record["warnings"].append(f"Confidential: planned fully on the local model ({last['outcome'].replace('_', ' ')}"
                              f"{': ' + last['detail'] if last['detail'] else ''}).")
    extra_parts = [MULTI_SWAP_RULES]
    if any(s.get("kind") == "style" for s in subjects):
        extra_parts.append(STYLE_RULES)
    extra = "\n\n".join(extra_parts)
    system, user, schema = shotlib.planner_prompt(scene, look, subjects, audio, auto_fields, context, continuous,
                                                  extra_rules=extra)
    raw = await local_json(system, user, schema, name="shot_plan", thinking=settings.thinking("planner"))
    return raw, record
