"""Confidential shot planning: explicit material stays on this server, the craft goes to the cloud.

    redact (local) -> audit (local, fail closed) -> plan (hosted) -> inject (local) -> validate (code)

The local model swaps each explicit span of the scene for a token ([[P1]], ...) and keeps the
original in a vault, with a neutral stand-in that tells the planner what it needs for blocking and
continuity. Only text that passes both the keyword scan (app/sensitive.py) and the local model's
own check is approved for sending (hosted.approve), and hosted.chat refuses anything else. The
hosted model plans the sanitized scene, copying the tokens into the shots where they happen, and
the local model writes the withheld details back into those shots. Timing, framing, movement and
subjects stay exactly as the hosted model planned them.

A refusal or an audit failure only ever sends less: a stricter redaction, then the next model of
the same provider, then a fully local plan. No attempt is made to talk a model past its filter.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .. import config, hosted, sensitive, settings
from . import shots as shotlib
from .llm import LLMError, hosted_json, hosted_messages, local_json

log = logging.getLogger("studio.cine.confidential")

TOKEN_RE = re.compile(r"\[\[P\d+\]\]")
KINDS = ("action", "body", "wardrobe", "dialogue", "other")
LEVELS = (1, 2, 3)
BARE_STAND_IN = "a private moment"

REDACT_SYSTEM = """You prepare a film scene for a planning assistant that must not see explicit material. Explicit material means sexual content, nudity, undressing toward nudity, sexual body description, and sexual acts or touching. The redacted text must not state, hint at or let a reader infer any of it.

Rewrite the inputs so that NO explicit material remains, changing as little as possible:
- Copy every non-explicit word exactly: story, setting, light, props, camera, timing, emotions, @handles and @speaks("...") markup.
- Replace each explicit span with a placeholder token [[P1]], [[P2]], ... numbered in order of first appearance, and record each one in `vault` with the exact original text as `original`, a `kind`, and a `standIn`. Spans are whole sentences or whole clauses, never fragments: a towel or garment coming off together with what it reveals is one span.
- What is left around a token must read as ordinary, fully non-sexual action (for example "@maya stands by the bed. [[P1]] She smiles at the camera.").
- standIn: {stand_in}
- Explicit physical description in a subject's descriptor or details also becomes a token (for example details "long blonde hair, [[P2]]").
- A locked line @speaks("...") whose words are explicit becomes @speaks("[[Pn]]") with kind "dialogue"; its standIn says only that a private line is spoken.
- `title` and `context` (the previous scene's summary) are redacted the same way.
- If nothing is explicit, return the inputs unchanged with an empty vault."""

STAND_IN = {
    1: ("a neutral description of only what a camera crew needs for blocking and continuity: where the subject "
        "stands or sits, how large and how long the movement is, the mood, and any prop that moves (for example "
        "\"a slow, quiet private moment standing by the bed, about 4 s, calm and smiling\"). It never mentions "
        "clothing, undressing, skin, body parts, touching of the body, or anything sexual."),
    2: ("at most eight plain words about position and duration only (for example \"private moment by the bed, "
        "about 4 s\"). Be stricter than usual: also turn suggestive wording (clothing coming off, a focus on "
        "the body, intimate touching) into tokens."),
}

AUDIT_SYSTEM = """You check text before it is sent to an outside service. Set explicit=true if the text contains or clearly implies sexual content, nudity, sexual body description, or sexual acts or touching. Placeholder tokens like [[P1]] are fine, and ordinary romance, affection or clothing are fine."""

AUDIT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["explicit", "reason"],
                "properties": {"explicit": {"type": "boolean"}, "reason": {"type": "string"}}}

CLOUD_RULES = """Placeholders: tokens like [[P1]] stand for private details that someone else fills in later. Copy each token that appears in the scene description verbatim, exactly once, as its own sentence in the `action` of the shot where it happens; a locked line that is a token goes into `dialogue` verbatim. Tokens inside a subject's details are part of that subject's look: leave them out of the shots. Plan each shot around the token's listed stand-in (blocking, duration, framing), but never guess, describe, rename or expand what a token stands for."""

INJECT_SYSTEM = """You finish a shot list for a film scene. A planner wrote it with placeholder tokens [[Pn]] where private details belong; the details are listed with their tokens.

For every shot, rewrite `action` (and `sound` if it holds a token) so each token is replaced by its private detail. A detail is a fragment cut from the user's own prompt: rephrase it into complete, grammatical present-tense sentences in the same concrete, cinematic style as the words around it, keeping every concrete element of the detail, so the shot reads as one natural passage with correct capitalisation and no repeated or broken sentences. Keep the rest of the shot's wording, adjusting only the words right next to a token so the joins read naturally. A token from a subject's details that appears in a shot becomes a short natural mention of that look. Refer to subjects only as @handle. Rewrite `summary` the same way. A detail listed under `unplaced` was left out by the planner: add it to the shot where it fits best (its stand-in says where and when). Return every shot by its idx, and no tokens anywhere."""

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
    raw = await local_json(REDACT_SYSTEM.format(stand_in=STAND_IN[level]), json.dumps(payload, ensure_ascii=False),
                           _redact_schema([s["handle"] for s in subjects]), name="confidential_redact",
                           max_tokens=6000, temperature=0.1)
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


# ---------------------------------------------------------------- audit and cloud call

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
    if red["vault"]:
        user += "\n\nPrivate details (placeholders; copy each token exactly once):\n" + "\n".join(
            f"- {v['token']}: {v['standIn'] or BARE_STAND_IN}" for v in red["vault"])
    return system, user, schema


async def audit(red: dict[str, Any], messages: list[dict[str, Any]]) -> tuple[bool, str]:
    """Fail closed: the keyword scan over everything that would be sent, then the local model's check
    of the user message exactly as it would be sent (the system prompt is ours). Any doubt, including
    an error, is a failure."""
    found = sensitive.hits(json.dumps(messages, ensure_ascii=False))
    if found:
        return False, f"listed terms remain ({', '.join(found[:5])})"
    try:
        verdict = await local_json(AUDIT_SYSTEM, messages[-1]["content"], AUDIT_SCHEMA, name="confidential_audit",
                                   max_tokens=300, temperature=0.0)
    except LLMError as e:
        return False, f"the local check failed ({e})"
    if verdict.get("explicit") is not False:
        return False, f"the local check flagged it ({str(verdict.get('reason') or '')[:120]})"
    return True, ""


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


async def inject(raw: dict[str, Any], red: dict[str, Any], scene: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Write the withheld details back into the hosted plan locally; returns (plan, warnings)."""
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
    if not used and not unplaced:
        return plan, warnings
    payload = {
        "scene": scene.get("prompt") or "",
        "details": [{"token": v["token"], "detail": v["original"], "standIn": v["standIn"]}
                    for v in red["vault"] if v["token"] in used],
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

    li, mi = 0, 0
    while li < len(LEVELS) and mi < len(models):
        level, model = LEVELS[li], models[mi]
        try:
            red = await redaction(level)
        except LLMError as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "redact_failed", "detail": str(e)[:200]})
            break
        system, user, schema = cloud_request(red, scene, subjects, look, audio, auto_fields, continuous)
        messages = hosted_messages(model, system, user, schema)
        ok, why = await audit(red, messages)
        if not ok:
            attempts.append({"level": level, "model": model["label"], "outcome": "audit_failed", "detail": why})
            li += 1
            continue
        hosted.approve(messages)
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
        attempts.append({"level": level, "model": model["label"], "outcome": "ok", "detail": ""})
        plan_raw, warnings = await inject(raw, red, scene)
        record.update(outcome="cloud", model=model["label"], level=level, tokens=len(red["vault"]),
                      vault=red["vault"], warnings=warnings)
        if level > 1 or mi > 0:
            record["warnings"].insert(0, f"Confidential: planned by {model['label']} at redaction level {level} "
                                         f"after {len(attempts) - 1} declined or failed attempt(s).")
        return plan_raw, record

    last = attempts[-1] if attempts else {"outcome": "none", "detail": ""}
    record["warnings"].append(f"Confidential: planned fully on the local model ({last['outcome'].replace('_', ' ')}"
                              f"{': ' + last['detail'] if last['detail'] else ''}).")
    system, user, schema = shotlib.planner_prompt(scene, look, subjects, audio, auto_fields, context, continuous)
    raw = await local_json(system, user, schema, name="shot_plan", thinking=settings.thinking("planner"))
    return raw, record
