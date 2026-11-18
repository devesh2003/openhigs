"""Confidential Generate briefs: the hosted model writes the brief from OpenH3-IR's own compose
prompt, explicit material stays on this server.

    mark spans (local) -> compose (hosted) -> write back (local)

OpenH3-IR compiles inside ComfyUI. In confidential mode the studio hands it the local model, and
the h3studio_nodes pack routes only the compose call (one system prompt plus one text ask) here:
reference analysis, mode inference and correction rounds stay on the local model, and no picture
is ever forwarded. The local model lists the explicit spans of the ask; code swaps each for a token
([[P1]], ...) so the ask's structure reaches the hosted model untouched. Like the studio planner
(cine/confidential.py), the redaction is trusted as is, only a cloud refusal triggers a retry, and a
retry only ever sends less: a stricter redaction, a bare one, the provider's other models, then the
caller's local compose.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from . import config, hosted, settings
from .cine.confidential import BARE_STAND_IN, KINDS, STAND_IN, TOKEN_RE
from .cine.llm import LLMError, local_json

log = logging.getLogger("studio.confidential_brief")

LEVELS = (1, 2, 3)

SPANS_SYSTEM = """You prepare a video-generation request for a writing assistant that must not see explicit material. Explicit material means sexual content, nudity, undressing toward nudity, sexual body description, and sexual acts or touching. Once your spans are removed, the request must not state, hint at or let a reader infer any of it.

You get the request exactly as the assistant will receive it. List every explicit span in `spans`:
- `original`: the explicit words copied character for character from the request, so that they occur in it verbatim. Take the shortest clause or phrase that carries the explicit meaning; never a whole paragraph and never the request's instructions or rules.
- Leave labels such as <Picture 1> or <Subject 1>, @handles, timestamps, durations and @speaks markup outside the spans wherever you can.
- A spoken line whose words are explicit is one span (the words inside the quotes) with kind "dialogue".
- `kind`: one of action, body, wardrobe, dialogue, other.
- `standIn`: {stand_in}
- List each distinct span once. If nothing is explicit, return an empty list."""

SPANS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["spans"],
    "properties": {"spans": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["original", "kind", "standIn"],
        "properties": {"original": {"type": "string"}, "kind": {"type": "string", "enum": list(KINDS)},
                       "standIn": {"type": "string"}}}}},
}

CLOUD_NOTE = """

Placeholders: tokens like [[P1]] stand for private details of this request that someone else writes in after you. Copy every token verbatim into the brief where its detail happens (a token that is a spoken line goes inside the dialogue quotes exactly as given), write the brief around each token's stand-in, and never guess, describe, rename or expand what a token stands for.
Tokens:
"""

INJECT_SYSTEM = """You finish a video brief. A writer who could not see the private parts of the user's request wrote it with placeholder tokens [[Pn]]. You get the user's original request, the private details with their tokens, and the writer's brief. Return the brief so it serves the original request in full:
- Replace every token with its private detail, rephrased to fit the sentence around it in the brief's concrete, present-tense style, keeping every concrete element of the detail.
- Carry the private details through the brief wherever the original request implies it, so it stays continuous: wardrobe and body state before and after a detail happens, where hands and gaze are, performance and breathing, synchronized sound.
- A detail listed under `unplaced` was left out by the writer: add it where it fits best (its stand-in says where and when).
- Keep everything else exactly as written: the section headings and their order, every label such as <Picture 1> or <Subject 1>, every cut time, every quoted spoken line, and the brief's layout and length. Never add events the user did not ask for.
- Return the whole brief in `brief`, with no tokens anywhere."""

INJECT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["brief"],
                 "properties": {"brief": {"type": "string"}}}


class Incomplete(RuntimeError):
    """The local model named a span that is not in the ask, so the redaction cannot be trusted."""


def target() -> dict[str, Any] | None:
    """The hosted model a confidential Generate brief is written by, or None (local only)."""
    s = settings.get()["llm"]
    return settings.target(s["model"], "generate", s) if s["confidential"] else None


def _models(first: dict[str, Any]) -> list[dict[str, Any]]:
    out = [first]
    for m in config.REMOTE_MODELS:
        if m["provider"] == first["provider"] and m["id"] != first["id"]:
            t = settings.target(m["id"], "generate")
            if t:
                out.append(t)
    return out


async def mark(ask: str, level: int) -> dict[str, Any]:
    """{ask, vault}: the ask with every explicit span swapped for a token (levels 1-2; see bare)."""
    raw = await local_json(SPANS_SYSTEM.format(stand_in=STAND_IN[level]), ask, SPANS_SCHEMA,
                           name="confidential_brief_spans",
                           max_tokens=min(16000, max(4000, len(ask) // 4)), temperature=0.1)
    spans: dict[str, dict[str, Any]] = {}
    for s in raw.get("spans") or []:
        original = str(s.get("original") or "").strip()
        if original and original not in spans:
            spans[original] = s
    missing = [o for o in spans if o not in ask]
    if missing:
        raise Incomplete(f"{len(missing)} span(s) not found verbatim in the request")
    if not spans:
        return {"ask": ask, "vault": []}
    # Longest alternative first, so a span inside a longer one never splits it.
    pattern = re.compile("|".join(re.escape(o) for o in sorted(spans, key=len, reverse=True)))
    tokens: dict[str, str] = {}
    vault = []
    for m in pattern.finditer(ask):
        original = m.group(0)
        if original in tokens:
            continue
        tokens[original] = f"[[P{len(tokens) + 1}]]"
        s = spans[original]
        vault.append({"token": tokens[original], "kind": s.get("kind") if s.get("kind") in KINDS else "other",
                      "original": original, "standIn": str(s.get("standIn") or "").strip()})
    return {"ask": pattern.sub(lambda m: tokens[m.group(0)], ask), "vault": vault}


def bare(red: dict[str, Any]) -> dict[str, Any]:
    return {**red, "vault": [{**v, "standIn": BARE_STAND_IN} for v in red["vault"]]}


def cloud_messages(system: str, red: dict[str, Any]) -> list[dict[str, Any]]:
    user = red["ask"]
    if red["vault"]:
        user += CLOUD_NOTE + "\n".join(f"- {v['token']}: {v['standIn'] or BARE_STAND_IN}" for v in red["vault"])
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _substitute(text: str, vault: dict[str, dict[str, Any]], kinds: tuple[str, ...] | None = None) -> str:
    return TOKEN_RE.sub(lambda m: vault[m.group(0)]["original"]
                        if m.group(0) in vault and (kinds is None or vault[m.group(0)]["kind"] in kinds)
                        else m.group(0), text)


async def inject(brief: str, red: dict[str, Any], ask: str) -> tuple[str, list[str]]:
    """The hosted brief with the withheld details written back by the local model; (brief, warnings)."""
    vault = {v["token"]: v for v in red["vault"]}
    # A locked line has to come back word for word, so it is restored by code rather than rephrased.
    brief = _substitute(brief, vault, ("dialogue",))
    used = set(TOKEN_RE.findall(brief))
    in_ask = set(TOKEN_RE.findall(red["ask"]))
    unplaced = [v for v in red["vault"] if v["token"] in in_ask and v["token"] not in used and v["kind"] != "dialogue"]
    warnings = []
    if unplaced:
        warnings.append(f"the writer left out {len(unplaced)} private detail(s); the local model added them")
    if not used and not unplaced:
        return brief, warnings
    payload = {
        "request": ask,
        "details": [{"token": v["token"], "detail": v["original"], "standIn": v["standIn"]}
                    for v in red["vault"] if v["kind"] != "dialogue"],
        "unplaced": [{"detail": v["original"], "standIn": v["standIn"]} for v in unplaced],
        "brief": brief,
    }
    for attempt in range(2):
        try:
            out = await local_json(INJECT_SYSTEM, json.dumps(payload, ensure_ascii=False), INJECT_SCHEMA,
                                   name="confidential_brief_inject",
                                   max_tokens=min(24000, max(8000, len(brief) // 2)), temperature=0.3)
        except LLMError as e:
            log.warning("confidential brief inject failed (%s)", e)
            continue
        text = str(out.get("brief") or "").strip()
        left = TOKEN_RE.findall(text)
        if text and not left:
            return text, warnings
        log.warning("confidential brief inject left %s (attempt %d)", left, attempt + 1)
    warnings.append("the local model could not rewrite every private detail; the original words were put in place")
    return _substitute(brief, vault), warnings


async def compose(system: str, ask: str, max_tokens: int = 20000) -> dict[str, Any]:
    """{text, record}: the brief, or text None when no hosted model wrote it (the caller composes
    locally). The record names what was sent and how it went; the withheld originals stay out of it."""
    first = target()
    attempts: list[dict[str, Any]] = []
    record: dict[str, Any] = {"outcome": "local", "model": None, "level": None, "tokens": 0,
                              "attempts": attempts, "warnings": []}
    if first is None:
        return {"text": None, "record": record}
    models = _models(first)
    cache: dict[int, dict[str, Any]] = {}

    async def redaction(level: int) -> dict[str, Any]:
        if level not in cache:
            cache[level] = bare(await redaction(2)) if level == 3 else await mark(ask, level)
        return cache[level]

    li, mi = 0, 0
    while li < len(LEVELS) and mi < len(models):
        level, model = LEVELS[li], models[mi]
        try:
            red = await redaction(level)
        except Incomplete as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "redact_incomplete", "detail": str(e)})
            if level >= 2:
                break
            li += 1
            continue
        except LLMError as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "redact_failed", "detail": str(e)[:200]})
            break
        messages = cloud_messages(system, red)
        hosted.approve(messages)
        try:
            text = await hosted.chat(model, {"messages": messages, "temperature": 0.3,
                                             "max_tokens": max_tokens + 28000}, timeout=600.0)
        except hosted.HostedRefusal as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "refused", "detail": str(e)[:200]})
            li += 1
            if li == len(LEVELS) and mi + 1 < len(models):
                li, mi = len(LEVELS) - 1, mi + 1
            continue
        except hosted.HostedError as e:
            attempts.append({"level": level, "model": model["label"], "outcome": "error", "detail": str(e)[:200]})
            mi += 1
            continue
        attempts.append({"level": level, "model": model["label"], "outcome": "ok", "detail": ""})
        brief, warnings = await inject(text, red, ask)
        record.update(outcome="cloud", model=model["label"], level=level, tokens=len(red["vault"]), warnings=warnings)
        log.info("confidential brief: written by %s at level %d with %d token(s)%s", model["label"], level,
                 len(red["vault"]), f" ({'; '.join(warnings)})" if warnings else "")
        return {"text": brief, "record": record}

    last = attempts[-1] if attempts else {"outcome": "none", "detail": ""}
    log.warning("confidential brief: composing locally (%s%s)", last["outcome"].replace("_", " "),
                f": {last['detail']}" if last["detail"] else "")
    return {"text": None, "record": record}
