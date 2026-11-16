"""What each attached file is for, read from the prompt when the user did not say.

H3 only edits a clip, or puts somebody into it in place of a figure, when the brief says so: the clip
has to be attached as `edit_source` and each incoming person as a `replacement_subject` naming whom
they replace. Users never pick those words; they write "swap these two into the dancers" or "@a and
@b do @motion". One LLM call turns that sentence into roles (the selected planner model, or the local
model in confidential mode), with a keyword reading as the fallback when no model answers.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from . import settings
from .jobs import REF_ROLES

log = logging.getLogger("studio.roles")

# Phrasings that mean "these people do what the people in the clip do".
SWAP_RE = re.compile(
    r"\b(replac\w*|swap\w*|substitut\w*|in place of|instead of|take[sn]? (the )?place|stand[s]? in for|"
    r"put (them|him|her|these|those)\b.* into|insert\w*|as the (dancers?|people|couple|man|woman|guy|girl|person)|"
    r"(do|does|doing|perform\w*|copy\w*|mimic\w*|imitat\w*|recreat\w*|re-?enact\w*|follow\w*|match\w*)"
    r"( exactly)?( the)?( same)? (moves?|motion|movements?|dance|choreograph\w*|actions?|steps?|routine)|"
    r"dance like|move like|same (moves?|motion|dance|choreograph\w*))\b", re.I)
CAMERA_RE = re.compile(r"\b(camera (move|movement|motion|work)|same (shot|framing|camera)|shot like|"
                       r"framed like|copy (the )?camera)\b", re.I)
CONTINUE_RE = re.compile(r"\b(continue|continuation|carry on|pick up where|what happens next|extend)\b", re.I)

SYSTEM = """You decide what each file a user attached to a video request is for. The video model, MiniMax H3, needs it spelled out.

Video roles:
- edit_source: the new video IS this clip, edited. Use it whenever the user wants people or things from the pictures to take the place of people in the clip, to do the clip's moves/dance/actions/choreography, to be swapped or substituted into it, or wants the clip itself changed (new background, outfit, lighting, object). The clip's motion, timing and camera are kept.
- structure: only the clip's camera movement and cutting rhythm are copied, nothing in it.
- continuation_source: the new video continues on from where the clip ends.
- subject: the clip shows something (a person, product, place) to appear in a brand-new video. This is the default when none of the above is asked for.
At most one video is edit_source.

Picture roles:
- replacement_subject: this person or thing takes the place of a figure in the edit_source clip (keeps that figure's position, actions and timing). `replaces` must then say which figure, in a few plain words a viewer can recognise from the clip breakdown (e.g. "the woman in the black top and red trousers", "the man on the right"). Two pictures never replace the same figure.
- placed_subject: added into the edit_source clip alongside the people already there.
- subject: appears in the video (the default).
- environment: the setting or location.
- style: only the look/medium/palette is copied.
Picture roles replacement_subject and placed_subject need an edit_source video; without one, use subject.

Audio roles: bgm (play it), music_style, beat_reference, sfx, voice_timbre.

edit_source keeps what happens in the clip. When the user asks for NEW actions the clip does not show (having coffee, arguing, walking out), the clip is only a source of a place or people: use subject for it, and subject for the pictures.

Examples (clip shows two people dancing in a kitchen):
- "swap these two into the dancers" -> clip edit_source; pictures replacement_subject (one per dancer)
- "@a and @b do @clip" / "@a and @b dance like @clip" -> clip edit_source; @a, @b replacement_subject
- "same dance but @a and @b, on a beach at sunset" -> clip edit_source; @a, @b replacement_subject (the edit changes the setting)
- "@a and @b have coffee in the kitchen from @clip" -> clip subject; @a, @b subject
- "@a walks through a market, shot like @clip" -> clip structure; @a subject
- "what happens after @clip, @a leaves" -> clip continuation_source; @a subject

Read the request literally and think about what the user wants to see. Return a role for every file, by its @name (`replaces` is "" unless the role is replacement_subject), and `why` as one short sentence."""


def _schema(names: list[str]) -> dict[str, Any]:
    roles = sorted({r for rs in REF_ROLES.values() for r in rs})
    return {
        "type": "object", "additionalProperties": False, "required": ["files", "why"],
        "properties": {
            "files": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["name", "role", "replaces"],
                "properties": {"name": {"type": "string", "enum": names} if names else {"type": "string"},
                               "role": {"type": "string", "enum": roles},
                               "replaces": {"type": "string"}}}},
            "why": {"type": "string"},
        },
    }


def needs_inference(refs: list[dict[str, Any]]) -> bool:
    """Only a mix of a clip and pictures can hide an edit; anything else keeps its plain defaults."""
    has_video = any(r["kind"] == "video" for r in refs)
    return has_video and any(not r.get("role") for r in refs if r["kind"] in ("video", "image"))


def heuristic(prompt: str, refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keyword reading: a swap/perform phrasing makes the first unassigned clip the edit and the
    pictures named as doers its replacements, ordered left to right."""
    out = [dict(r) for r in refs]
    videos = [r for r in out if r["kind"] == "video" and not r.get("role")]
    images = [r for r in out if r["kind"] == "image" and not r.get("role")]
    text = prompt or ""
    does_clip = any(re.search(rf"\b(do|does|doing|perform\w*|copy|copies|mimic\w*|recreat\w*|re-?enact\w*|"
                              rf"follow\w*|dance\w*|move\w*)\b[^.@]{{0,25}}@{re.escape(v['name'])}\b", text, re.I)
                    for v in videos)
    if videos and images and (SWAP_RE.search(text) or does_clip) and not any(r.get("role") == "edit_source" for r in out):
        videos[0]["role"] = "edit_source"
        doers = [r for r in images if f"@{r['name']}".lower() in text.lower()] or images
        for i, r in enumerate(doers):
            r["role"] = "replacement_subject"
            if not r.get("replaces"):
                r["replaces"] = ("the person on the left", "the person on the right")[i] if len(doers) == 2 \
                    else ("the person" if len(doers) == 1 else f"person number {i + 1} from the left")
    elif videos and CAMERA_RE.search(text):
        videos[0]["role"] = "structure"
    elif videos and CONTINUE_RE.search(text):
        videos[0]["role"] = "continuation_source"
    for r in out:
        if not r.get("role"):
            r["role"] = REF_ROLES[r["kind"]][0]
    return out


def _clean(answer: dict[str, Any], refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_name = {str(f.get("name") or "").lstrip("@").lower(): f for f in answer.get("files") or [] if isinstance(f, dict)}
    out = []
    for r in refs:
        r = dict(r)
        got = by_name.get(r["name"].lower()) or {}
        if not r.get("role"):
            role = str(got.get("role") or "")
            r["role"] = role if role in REF_ROLES[r["kind"]] else REF_ROLES[r["kind"]][0]
        if r["role"] == "replacement_subject" and not r.get("replaces"):
            r["replaces"] = str(got.get("replaces") or "").strip()[:120]
        out.append(r)
    edits = [r for r in out if r["role"] == "edit_source"]
    for extra in edits[1:]:
        extra["role"] = "subject"
    if not edits:
        for r in out:
            if r["role"] in ("replacement_subject", "placed_subject"):
                r["role"], r["replaces"] = "subject", ""
    return out


async def infer(prompt: str, refs: list[dict[str, Any]], breakdowns: dict[str, str] | None = None
                ) -> tuple[list[dict[str, Any]], str]:
    """(refs with every role filled, how it was decided). Roles the user set are kept as they are."""
    if not needs_inference(refs):
        return [{**r, "role": r.get("role") or REF_ROLES[r["kind"]][0]} for r in refs], "defaults"
    from .cine.llm import LLMError, chat_json

    lines = []
    for r in refs:
        bits = [f"@{r['name']}: {r['kind']}"]
        if r.get("duration_s"):
            bits.append(f"{float(r['duration_s']):.1f} s")
        if r.get("role"):
            bits.append(f"role fixed by the user: {r['role']}" + (f" (replaces {r['replaces']})" if r.get("replaces") else ""))
        lines.append("- " + ", ".join(bits))
        text = (breakdowns or {}).get(r["upload_id"])
        if text:
            lines.append("  What the clip shows:\n  " + text.strip().replace("\n", "\n  "))
    user = f"User's request:\n{prompt.strip()}\n\nAttached files:\n" + "\n".join(lines)
    try:
        answer = await chat_json(SYSTEM, user, _schema([r["name"] for r in refs]), name="ref_roles",
                                 thinking=False, remote=settings.remote("generate"), max_tokens=2000,
                                 temperature=0.1, timeout=60)
        out = _clean(answer, refs)
        return out, f"model: {str(answer.get('why') or '').strip()[:300]}"
    except (LLMError, Exception) as e:  # never block a render on this
        log.warning("role inference failed (%s); using the keyword reading", e)
        return heuristic(prompt, refs), "keywords"
