"""Brief Compiler: clip shots + routed references + look + audio -> the exact H3 brief.

The structure (subject definitions, retention, timed [Shot N] lines, soundscape, music) is rendered by
OpenH3-IR's deterministic renderer (`h3ir.render.render_ir`) from a Plan built here, so the same
inputs always give byte-identical text and a subject's definition line is identical in every clip.
No model writes anything at this stage: shot prose comes from the shot plan and the look templates,
and dialogue is the user's locked text inside H3's <d> markup.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from h3ir.grid import Target, ms_to_timestamp
from h3ir.models import (AssetKind, CameraMove, DialogueLine, ManifestEntry, Mode, Plan, Role, ShotPlan,
                         SpeakerPlan, SubjectPlan)
from h3ir.plan import retention_note
from h3ir.render import dialogue_markup, render_ir

from . import look as looklib
from .clips import negative_phrasing
from .models import FPS

COMPILER_VERSION = "cine-1"
SUBJECT_KIND = {"character": "person", "product": "object", "prop": "object", "location": "environment"}
WEARABLE_STYLE_RE = re.compile(
    r"\b(?:wear(?:s|ing)?|worn|dressed\s+in|clothed\s+in|attired\s+in|styled\s+in|"
    r"outfit|wardrobe|attire|garment|clothing|clothes|costume|dress|top|skirt|lingerie|"
    r"bikini|suit|bra|bodysuit|shirt|blouse|corset|pants|jeans|shorts|robe|heels|boots|stockings)\b",
    re.I,
)
DETERMINERS = ("A ", "An ", "The ")
# An action that already opens on a phrase of its own ("At a low angle, ...") cannot follow "In <framing>,".
LEADING_PHRASE_RE = re.compile(r"(?:At|In|On|From|Across|Through|Under|Over|Inside|Within|Beneath|Behind|Against|"
                               r"Along|Amid|As|During|After|Before|While|With|Without|Between|Beside|Near|Into)\b")
SPEAKS_RE = re.compile(r'@(?:speaks|narrates)[(]".*?"[)]', re.S)
HANDLE_RE = re.compile(r"@([A-Za-z0-9][A-Za-z0-9_-]{0,31})")
SENTENCE_START_RE = re.compile(r"((?:^|[.!?]\s+))(a|an|the)(?=\s)")
CAMERA_AS_RE = re.compile(r"\bThe camera\b[^.!?]*?\s+as\s+([^.!?]*[.!?])")
CAMERA_ONLY_RE = re.compile(r"\bThe camera\b[^.!?]*[.!?]")


def _sentence(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return ""
    t = t[0].upper() + t[1:]
    return t if t.endswith((".", "!", "?", '"', ">")) else t + "."


def _drop_camera_prose(text: str) -> str:
    """'The camera holds steady as she sips.' -> 'She sips.'; a sentence only about the camera goes."""
    out = CAMERA_AS_RE.sub(lambda m: m.group(1)[0].upper() + m.group(1)[1:], text)
    out = re.sub(r"\s{2,}", " ", CAMERA_ONLY_RE.sub("", out)).strip()
    return out or text


def _lower_lead(text: str) -> str:
    return text[0].lower() + text[1:] if text.startswith(DETERMINERS) else text


def _without_article(descriptor: str) -> str:
    return re.sub(r"^(?:a|an|the)\s+", "", descriptor.strip(), flags=re.I)


class _Namer:
    """@handle -> <Subject N> for subjects with routed visuals; otherwise their canonical words."""

    def __init__(self, subjects: dict[str, dict[str, Any]], labels: dict[str, str]):
        self.subjects, self.labels = subjects, labels
        self.seen: set[str] = set()

    def new_shot(self) -> None:
        self.seen = set()

    def name(self, handle: str) -> str:
        h = handle.lower()
        if h in self.labels:
            return self.labels[h]
        s = self.subjects.get(h)
        if not s:
            return handle
        desc = (s.get("descriptor") or h).strip()
        if h in self.seen:
            return "the " + _without_article(desc)
        self.seen.add(h)
        details = (s.get("details") or "").strip()
        return f"{desc} with {details}" if details else desc

    def sub(self, text: str) -> str:
        out = HANDLE_RE.sub(lambda m: self.name(m.group(1)), SPEAKS_RE.sub("", text or "")).strip()
        # "@maya" opening a sentence becomes "the young woman"; keep the sentence capitalised
        return SENTENCE_START_RE.sub(lambda m: m.group(1) + m.group(2).capitalize(), out)


def _camera_sentence(movement_id: str) -> str:
    mv = looklib.movement(movement_id)
    if not mv:
        return ""
    cam = mv.get("camera") or {}
    phrase = CameraMove(type=cam.get("type", "Static Shot"), amplitude=cam.get("amplitude"),
                        speed=cam.get("speed")).phrase()
    if mv.get("extra"):
        phrase += f" {mv['extra']}"
    return _sentence(phrase)


def _lens_sentence(shot: dict[str, Any], look: dict[str, Any]) -> str:
    cam = shot.get("camera") or {}
    bits = []
    lens = looklib.option("lens", cam.get("lens")) if cam.get("lens") else None
    if lens:
        bits.append(lens["style"])
    aperture = looklib.aperture_phrase(cam.get("aperture") or look.get("aperture"))
    if aperture:
        bits.append(aperture)
    focal = looklib.focal_phrase(cam.get("focalMm") or look.get("focalMm"))
    if focal:
        bits.append(focal)
    return _sentence(", ".join(bits)) if bits else ""


FRAMING_DISTANCE = {"extreme_wide": 0, "wide": 1, "full": 2, "medium_wide": 3, "medium": 4, "medium_close": 5,
                    "close": 6, "extreme_close": 7, "macro": 8}


def _move_phrase(prev: str | None, framing_id: str | None, framing: str) -> str:
    """How the camera travels into a beat's framing without cutting."""
    a, b = FRAMING_DISTANCE.get(prev or ""), FRAMING_DISTANCE.get(framing_id or "")
    if a is None or b is None:
        return f"the camera glides around into {framing}"
    if b > a:
        return f"the camera moves in to {framing}"
    if b < a:
        return f"the camera eases back to {framing}"
    return f"the camera drifts, holding {framing}"


def _clip_summary(shots: list[dict[str, Any]]) -> str:
    """What this clip shows: the opening sentence of each of its shots, without on-screen text."""
    firsts = [re.split(r"(?<=[.!?])\s+", (s.get("action") or "").strip())[0] for s in shots]
    return " ".join(_sentence(f) for f in firsts if f and not ON_SCREEN_TEXT_RE.search(f))


ON_SCREEN_TEXT_RE = re.compile(r'[\u201c"][^\u201d"]{1,120}[\u201d"]')


def _typography(action: str, typography: str) -> str:
    """The scene's one text look, restated in every shot that writes words on screen (each clip renders alone)."""
    if not typography or not ON_SCREEN_TEXT_RE.search(action or ""):
        return ""
    look = re.split(r"(?<=[.!?])\s+", typography.strip())[0].rstrip(".")
    if ON_SCREEN_TEXT_RE.search(look):
        return ""
    if len(look) > 1 and not look[1].isupper():
        look = look[0].lower() + look[1:]
    return _sentence(f"All on-screen text is set in {look}")


def shot_body(shot: dict[str, Any], namer: _Namer, look: dict[str, Any],
              speakers: dict[str, SpeakerPlan], language: str, first: bool, opening: str | None = None,
              fresh: bool = True, typography: str = "") -> str:
    """Shot 1 opens on its framing; later shots open with H3's cut phrase ("the camera cuts to").
    `opening` replaces that first sentence (continuous takes join beats with camera moves), and
    fresh=False keeps subjects introduced by an earlier beat of the same shot short."""
    if fresh:
        namer.new_shot()
    framing = looklib.framing_phrase(shot.get("framing")) or "a new shot"
    action = namer.sub(shot.get("action") or "")
    if opening:
        # the opening and the movement sentence own the camera in a continuous take
        action = _drop_camera_prose(action)
        parts = [_sentence(opening), _sentence(action)]
    elif not first:
        parts = [f"The camera cuts to {framing}.", _sentence(action)]
    elif shot.get("continues"):
        parts = [f"The shot continues as {framing}.", _sentence(action)]
    elif action and LEADING_PHRASE_RE.match(action):
        parts = [_sentence(f"The shot opens in {framing}"), _sentence(action)]
    else:
        parts = [_sentence(f"In {framing}, {_lower_lead(action)}") if action else _sentence(framing)]
    parts.append(_typography(action, typography))
    parts.append(_camera_sentence(shot.get("movement")))
    parts.append(_lens_sentence(shot, look))
    for p in shot.get("performance") or []:
        parts.append(_sentence(looklib.performance_phrase(p.get("emotion"), p.get("intensity"),
                                                           namer.name(p.get("subject") or ""))))
    if shot.get("sound"):
        parts.append(_sentence(namer.sub(shot["sound"])))
    for d in shot.get("dialogue") or []:
        sp = speakers.get((d.get("speaker") or "").lower())
        line = DialogueLine(text=d["line"], language=language, voiceover=bool(d.get("voiceover")))
        if d.get("delivery"):
            parts.append(_sentence(namer.sub(d["delivery"])))
        parts.append(dialogue_markup(line, sp))
    return " ".join(p for p in parts if p)


def compile_brief(*, shots: list[dict[str, Any]], render_frames: int, lead_frames: int, width: int, height: int,
                  refs: list[dict[str, Any]], subjects: list[dict[str, Any]], look: dict[str, Any],
                  audio: dict[str, Any], plan: dict[str, Any] | None, continuation: str = "",
                  continuous: bool = False, partial: bool = False) -> dict[str, Any]:
    """`refs` come from the router in label order (images, videos, then audio); each has upload_id,
    kind, subject (handle or None), role and retention. `continuation` is 'tail' when the clip opens
    on the previous take's frames and 'head' when it ends on the next one's. `continuous` renders
    the clip as a single [Shot 1] whose beats are joined by timed camera moves: every further
    [Shot N] is a cut to H3. `partial` marks a clip that renders only part of the scene: its summary
    and soundscape come from its own shots, because H3 draws whatever the scene-wide ones mention."""
    plan = plan or {}
    typography = str(plan.get("typography") or "").strip()
    by_handle = {s["handle"]: s for s in subjects}
    images = [r for r in refs if r["kind"] == "image"]
    videos = [r for r in refs if r["kind"] == "video"]
    audios = [r for r in refs if r["kind"] == "audio"]
    for i, r in enumerate(images):
        r["label"] = f"<Picture {i + 1}>"
    for i, r in enumerate(videos):
        r["label"] = f"<Video {i + 1}>"
    for i, r in enumerate(audios):
        r["label"] = f"<Audio {i + 1}>"
    ref2va = bool(refs)
    mode = Mode.REF2VA if ref2va else Mode.T2VA
    # "@a and @b do @motion": the motion video is edited with the performers swapped in, or copied
    performed = [r for r in videos if r["role"] == "motion" and r.get("performers")]
    swap = next((r for r in performed if r.get("motionMode", "swap") == "swap"), None)
    swapped_in = set(swap["performers"]) if swap else set()

    # A `style` subject that defines wearable attire/wardrobe (or is worn in the shots/summary) must
    # bind as Role.SUBJECT (<Subject N>, fully_preserved) rather than Role.STYLE (which tells H3 NOT to
    # reproduce the picture's contents and drops subject details).
    prose_blob = " ".join([str(plan.get("summary") or ""), *(str(sh.get("action") or "") for sh in shots)])
    wearable_styles: set[str] = set()
    for r in images:
        sh = r.get("subject")
        if r["role"] == "style" and sh:
            s_doc = by_handle.get(sh) or {}
            s_text = f"{s_doc.get('descriptor') or ''} {s_doc.get('details') or ''}"
            worn_in_prose = bool(re.search(
                rf"\b(?:wear(?:s|ing)?|worn|dressed\s+in|clothed\s+in|attired\s+in|styled\s+(?:in|with)|with)\s+(?:[^.!?]{{0,24}}\s+)?@{re.escape(sh)}\b",
                prose_blob, re.I,
            ))
            if worn_in_prose or WEARABLE_STYLE_RE.search(s_text):
                wearable_styles.add(sh)

    def _is_subject_ref(r: dict[str, Any]) -> bool:
        return r["role"] in SUBJECT_KIND or (r["role"] == "style" and r.get("subject") in wearable_styles)

    manifest: list[ManifestEntry] = []
    for slot, r in enumerate(images + videos + audios, start=1):
        kind = AssetKind(r["kind"])
        if r["role"] == "voice":
            role = Role.VOICE_TIMBRE
        elif r["role"] == "style" and r.get("subject") not in wearable_styles:
            role = Role.STYLE
        elif r is swap:
            role = Role.EDIT_SOURCE
        elif r["role"] == "motion" and kind is AssetKind.VIDEO and r in performed and r.get("motionMode") == "transfer":
            role = Role.SUBJECT
        elif r["role"] == "motion" and kind is AssetKind.VIDEO:
            role = Role.STRUCTURE
        elif kind is AssetKind.IMAGE and r.get("subject") in swapped_in and r["role"] in SUBJECT_KIND:
            role = Role.REPLACEMENT_SUBJECT
        elif r["role"] == "location":
            role = Role.ENVIRONMENT
        else:
            role = Role.SUBJECT
        manifest.append(ManifestEntry(slot=slot, label=r["label"], kind=kind, sha256=r["upload_id"],
                                      wiring=r["upload_id"], role=role))

    # Subjects with visual references become <Subject N>, numbered in first-reference order.
    subject_order: list[str] = []
    for r in images + videos:
        h = r.get("subject")
        if h and _is_subject_ref(r) and h not in subject_order:
            subject_order.append(h)
    labels = {h: f"<Subject {i + 1}>" for i, h in enumerate(subject_order)}
    names = dict(labels) if ref2va else {}
    for r in performed:
        if r.get("motionMode", "swap") in ("swap", "transfer"):
            names[r["subject"]] = f"the movements of the figures in {r['label']}"
    namer = _Namer(by_handle, names)

    # Speakers, in order of first line.
    speakers: dict[str, SpeakerPlan] = {}
    for shot in shots:
        for d in shot.get("dialogue") or []:
            h = (d.get("speaker") or "").lower()
            if not h and d.get("voiceover") and "" not in speakers:
                # Narration has no subject; its own speaker id keeps it from borrowing a character's voice.
                speakers[""] = SpeakerPlan(sid=f"(S{len(speakers) + 1})", subject=None, onscreen=False,
                                           descriptor="The narrator")
            if h and h not in speakers:
                voice = next((r["label"] for r in audios if r["role"] == "voice" and r.get("subject") == h), None)
                subj = by_handle.get(h)
                speakers[h] = SpeakerPlan(
                    sid=f"(S{len(speakers) + 1})", subject=labels.get(h) if ref2va else None, voice_ref=voice,
                    descriptor="" if (ref2va and h in labels) else (subj.get("descriptor") if subj else h) or h)
    voice_only = [r for r in audios if r["role"] == "voice" and r.get("subject") not in speakers]
    for r in voice_only:
        h = r.get("subject") or f"voice{len(speakers) + 1}"
        speakers[h] = SpeakerPlan(sid=f"(S{len(speakers) + 1})", subject=labels.get(h), voice_ref=r["label"])

    # Shot timing: lead frames replay the previous take, so the first shot absorbs them.
    total_ms = round(render_frames / FPS * 1000)
    lead_ms = round(lead_frames / FPS * 1000)
    plans: list[ShotPlan] = []
    language = audio.get("language") or "English"
    if swap and shots:
        # The edited clip owns the camera and the cutting; the shots only say what the people do and
        # when, so they become timed beats of one shot with the opening canonical camera token kept.
        beats, seen = [], []
        namer.new_shot()
        for i, shot in enumerate(shots):
            action = _drop_camera_prose(namer.sub(shot.get("action") or ""))
            at = round(float(shot["startS"]) * 1000) + lead_ms if i else 0
            text = _sentence(f"At {ms_to_timestamp(min(total_ms - 1, at))}, {_lower_lead(action)}") if i else _sentence(action)
            cam0 = _camera_sentence(shot.get("movement") or "static") if not i else ""
            parts = [f"The camera repeats the original camera movement, framing and cuts of {swap['label']}." if not i else "",
                     cam0, text, _typography(action, typography)]
            if shot.get("sound"):
                parts.append(_sentence(namer.sub(shot["sound"])))
            for p in shot.get("performance") or []:
                parts.append(_sentence(looklib.performance_phrase(p.get("emotion"), p.get("intensity"),
                                                                   namer.name(p.get("subject") or ""))))
            for d in shot.get("dialogue") or []:
                sp = speakers.get((d.get("speaker") or "").lower())
                parts.append(dialogue_markup(DialogueLine(text=d["line"], language=language,
                                                          voiceover=bool(d.get("voiceover"))), sp))
            beats.append(" ".join(p for p in parts if p))
            seen += [labels[h] for h in shot.get("subjects") or [] if h in labels and labels[h] not in seen]
        worn_lbls = [labels[sh] for sh in wearable_styles if sh in labels]
        lead_perf = next((labels[p] for p in swap["performers"] if p in labels), None)
        if worn_lbls and lead_perf and beats:
            missing_worn = [wl for wl in worn_lbls if wl not in " ".join(beats)]
            if missing_worn:
                beats[0] = (
                    f"With {' and '.join(missing_worn)} passed as {lead_perf}'s recurring style reference "
                    f"(adjusted, enhanced, changed, or removed per the scene's actions), {_lower_lead(beats[0])}"
                )
            for wl in worn_lbls:
                if wl not in seen:
                    seen.append(wl)
        plans.append(ShotPlan(n=1, start_ms=0, end_ms=total_ms, subjects=seen, body=" ".join(beats),
                              word_target=120 * len(shots)))
    elif continuous and shots:
        beats, seen = [], []
        namer.new_shot()
        for i, shot in enumerate(shots):
            framing = looklib.framing_phrase(shot.get("framing")) or "a new framing"
            if i == 0 and shot.get("continues"):
                opening = f"The shot continues as {framing}"
            elif i == 0 and lead_ms:
                opening = f"The shot continues, and the camera moves into {framing}"
            elif i == 0:
                opening = None
            else:
                at = ms_to_timestamp(min(total_ms - 1, round(float(shot["startS"]) * 1000) + lead_ms))
                opening = f"At {at}, in the same unbroken shot, " + _move_phrase(shots[i - 1].get("framing"),
                                                                                  shot.get("framing"), framing)
            beats.append(shot_body(shot, namer, look, speakers, language, first=True, opening=opening, fresh=False,
                                   typography=typography))
            seen += [labels[h] for h in shot.get("subjects") or [] if h in labels and labels[h] not in seen]
        plans.append(ShotPlan(n=1, start_ms=0, end_ms=total_ms, subjects=seen, body=" ".join(beats),
                              word_target=120 * len(shots)))
    for i, shot in enumerate([] if plans else shots):
        start = 0 if i == 0 else min(total_ms - 1, round(float(shot["startS"]) * 1000) + lead_ms)
        plans.append(ShotPlan(n=i + 1, start_ms=start, end_ms=total_ms,
                              subjects=[labels[h] for h in shot.get("subjects") or [] if h in labels],
                              body=shot_body(shot, namer, look, speakers, language, first=i == 0,
                                             typography=typography)))
    for a, b in zip(plans, plans[1:]):
        a.end_ms = b.start_ms

    subject_plans = []
    for h in subject_order:
        s = by_handle.get(h, {"handle": h, "kind": "prop"})
        srcs = [r for r in images + videos if r.get("subject") == h and _is_subject_ref(r)]
        attrs = [a.strip() for a in re.split(r"[,;]\s*", s.get("details") or "") if a.strip()]
        is_worn_style = h in wearable_styles
        raw_desc = (s.get("descriptor") or "").strip()
        desc = (raw_desc or "the outfit and styling") if is_worn_style else (raw_desc or h)
        ret = "partially_preserved" if is_worn_style else (srcs[0]["retention"] if srcs else "fully_preserved")
        sp = SubjectPlan(label=labels[h], kind="object" if is_worn_style else SUBJECT_KIND.get(s["kind"], "object"),
                         sources=[r["label"] for r in srcs], descriptor=desc,
                         attributes=attrs, retention=ret)
        sp.appears_in = [p.n for p in plans if sp.label in p.subjects] or [p.n for p in plans]
        sp.retention_note = retention_note(sp)
        subject_plans.append(sp)
    swap_pairs: list[tuple[str, SubjectPlan]] = []
    if swap:
        # one figure of the edited clip per performer, each handed to the performer who replaces it
        for h, who in zip(swap["performers"], swap.get("figures") or []):
            s = by_handle.get(h) or {}
            words = " with ".join(x for x in ((s.get("descriptor") or h).strip(), (s.get("details") or "").strip()) if x)
            incoming = labels.get(h) or words
            fig = SubjectPlan(label=f"<Subject {len(subject_plans) + 1}>", kind="person", sources=[swap["label"]],
                              descriptor=who, retention="attribute_transfer", taken_over_by=incoming)
            fig.appears_in = [p.n for p in plans]
            fig.retention_note = retention_note(fig)
            subject_plans.append(fig)
            swap_pairs.append((incoming, fig))

    worn_style_labels = [labels[sh] for sh in wearable_styles if sh in labels]
    summary = namer.sub(_clip_summary(shots) if partial else plan.get("summary") or "")
    if swap and swap_pairs:
        worn_clause = (
            f" styled with {' and '.join(worn_style_labels)} (adjusted, enhanced, changed, or removed as the scene requires) and"
            if worn_style_labels
            else ""
        )
        swap_clauses = ", ".join(
            f"{inc}{worn_clause if idx == 0 else ''} substituting in place of {fig.label} from head to toe"
            for idx, (inc, fig) in enumerate(swap_pairs)
        )
        absent_labels = " and ".join(fig.label for _, fig in swap_pairs)
        absent_verb = "does" if len(swap_pairs) == 1 else "do"
        # Never claim the replaced source figure (<Subject 2>) appears in the target video.
        for _, fig in swap_pairs:
            summary = re.sub(rf",?\s*{re.escape(fig.label)}\b", "", summary).strip()
        summary = re.sub(
            rf"^The target video is an edited version of {re.escape(swap['label'])}\s*[.,]?\s*",
            "",
            summary,
        ).strip()
        if len(swap_pairs) == 1:
            lead = (
                f"The target video is an edited version of {swap['label']}. "
                f"The edit shows {swap_clauses}, preserving exact hair, facial identity, chest, torso, hips, "
                f"and full lower-body features while {absent_labels} {absent_verb} not appear and any other "
                "subject and the setting stay unchanged."
            )
        else:
            lead = (
                f"The target video is an edited version of {swap['label']}. "
                f"The edit shows {swap_clauses}, each strictly matching their replaced counterpart's exact "
                f"movements, poses, blocking, and timing while preserving exact hair, facial identity, chest, "
                f"torso, hips, and full lower-body features ({absent_labels} {absent_verb} not appear) and "
                "keeping the setting, lighting, and camera unchanged."
            )
        summary = f"{lead} {summary}".strip() if summary else lead
    if continuation == "tail":
        summary = f"{summary} The target video opens on the exact moment the previous shot ends and continues it seamlessly.".strip()
    elif continuation == "head":
        summary = f"{summary} The target video ends on the exact moment the next shot begins.".strip()
    if continuous:
        summary = f"{summary} The whole video is one continuous, unbroken camera take.".strip()
    soundscape = audio.get("soundscape") or "auto"
    if soundscape == "auto" and partial:
        soundscape = " ".join(dict.fromkeys(_sentence(s["sound"]) for s in shots if (s.get("sound") or "").strip()))
    elif soundscape == "auto":
        soundscape = plan.get("soundscape") or ""
    ambient = [s for s in re.split(r"(?<=[.!?])\s+", namer.sub(soundscape)) if s.strip()]
    if audio.get("music") == "none":
        music = "N/A"
    else:
        music = (plan.get("music") or "").strip()
        if not music or music.upper() == "N/A":
            music = audio.get("musicNote") or ""
        if audio.get("musicNote") and audio["musicNote"] not in music:
            music = f"{music} {audio['musicNote']}".strip()
    task_types = []
    if images or videos:
        task_types.append("reference generation")
    if swap:
        task_types.append("video editing")
    if audios:
        task_types.append("audio reference")
    for r in performed:
        if r is swap or r.get("motionMode") != "transfer":
            continue
        who = " and ".join(namer.name(h) for h in r["performers"])
        summary = (f"{summary} {who} perform exactly the movements of the figures in {r['label']}: the same steps, "
                   "poses and timing, each keeping their own face, hair and outfit.").strip()

    target = Target(nominal_seconds=render_frames / FPS, frames=render_frames, canvas=(width, height))
    plan_obj = Plan(mode=mode, target=target, manifest=manifest if ref2va else [],
                    subjects=subject_plans if ref2va else [], speakers=list(speakers.values()), shots=plans,
                    task_types=task_types, style_phrase=looklib.style_phrase(look),
                    summary=summary, ambient_sound=ambient, music=_sentence(music) if music != "N/A" else "N/A")
    rendered = render_ir(plan_obj)
    text = rendered.prompt
    if swap and swap_pairs:
        text = _refine_swap_prompt(text, swap["label"], swap_pairs, subject_plans, worn_style_labels=worn_style_labels)
    text = _clean_unicode_hazards(text)

    warnings = []
    for shot in shots:
        bad = negative_phrasing(shot.get("action") or "")
        if bad:
            warnings.append(f"Shot {shot.get('sceneIdx', shot.get('idx', 0)) + 1}: \"{', '.join(bad)}\" phrasing; "
                            "H3 has no negative prompt, so describe what is there instead.")
    absent_donors = {fig.label for _, fig in swap_pairs} if (swap and swap_pairs) else set()
    findings = _validate(text, mode, render_frames, images, videos, audios, shots, absent_donors=absent_donors)
    return {
        "text": text,
        "hash": hashlib.sha256(text.encode()).hexdigest()[:16],
        "mode": "ref2va" if ref2va else "fl2va",
        "labels": {h: lbl for h, lbl in labels.items()},
        "warnings": warnings,
        "findings": findings + [f"note: {n}" for n in rendered.notes],
        "compiler": COMPILER_VERSION,
    }


def _refine_swap_prompt(
    text: str,
    video_label: str,
    swap_pairs: list[tuple[str, SubjectPlan]],
    subject_plans: list[SubjectPlan],
    worn_style_labels: list[str] | None = None,
) -> str:
    """Ensure swap briefs define and preserve incoming identity strongly while marking replaced donors absent:
    - incoming <Subject M> explicitly preserves head-to-toe identity from its pictures;
    - wearable style <Subject W> explicitly preserves the outfit/styling on <Subject M>;
    - replaced <Subject K> is tagged `(absent motion donor from <Video 1>)` (never `appears in [Shot 1]`) and serves
      strictly as a motion/pose/timing donor;
    - source <Video 1> is `partially_preserved`, explicitly keeping the clothes and appearance of any other subject
      that appears in <Video 1> alongside the background, camera, lighting, and timing.
    """
    out = text
    by_label = {sp.label: sp for sp in subject_plans}
    lead_incoming = swap_pairs[0][0] if swap_pairs else "<Subject 1>"

    for w_lbl in worn_style_labels or []:
        w_sp = by_label.get(w_lbl)
        if w_sp and w_sp.sources:
            w_pics = ", ".join(w_sp.sources)
            w_detail = f" ({', '.join(w_sp.attributes)})" if w_sp.attributes else ""
            def_pat = re.compile(rf"^{re.escape(w_lbl)} is ([^\n.]+)\.", re.M)
            out = def_pat.sub(
                rf"{w_lbl} is \1, passed across all scenes as the recurring style reference for {lead_incoming}.",
                out,
                count=1,
            )
            w_ret_pat = re.compile(rf"^{re.escape(w_lbl)}\s*(\([^)]*\)):\s*\w+\s*-\s*.*$", re.M)
            out = w_ret_pat.sub(
                f"{w_lbl} \\1: partially_preserved - {w_lbl} is passed across all scenes as the recurring style "
                f"and wardrobe reference{w_detail} from {w_pics} for {lead_incoming}, applying to {lead_incoming} "
                "and dynamically adjusting, enhancing, changing, shifting, or being removed as required by each "
                "shot's scene and actions.",
                out,
            )

    for incoming, fig in swap_pairs:
        inc_sp = by_label.get(incoming)
        if inc_sp and inc_sp.sources:
            pics = ", ".join(inc_sp.sources)
            feat_detail = f" ({', '.join(inc_sp.attributes)})" if inc_sp.attributes else ""
            inc_ret_pat = re.compile(rf"^{re.escape(incoming)}\s*(\([^)]*\)):\s*fully_preserved\s*-\s*.*$", re.M)
            out = inc_ret_pat.sub(
                f"{incoming} \\1: fully_preserved - the complete head-to-toe physical identity, including top hair, "
                f"exact facial identity, facial structure, eyes, nose, lips, skin tone, neck, shoulders, chest, "
                f"torso, waist, hips, legs, and all lower-body features to the bottom{feat_detail} from {pics}, "
                "is strictly preserved in every frame.",
                out,
            )

        old_def = (
            f"{fig.label} is {fig.descriptor} in {video_label}, the figure {incoming} replaces. "
            f"{fig.label} does NOT appear in the target video: only its position in frame, its "
            f"actions and its timing carry over to {incoming}."
        )
        new_def = (
            f"{fig.label} is {fig.descriptor} in {video_label}, the figure {incoming} replaces. "
            f"{fig.label} is an absent motion donor that serves strictly as the motion, pose, position and timing "
            f"reference for {incoming}'s head-to-toe substitution and does NOT appear in the target video."
        )
        out = out.replace(old_def, new_def)

        ret_pat = re.compile(rf"^{re.escape(fig.label)}\s*\([^)]*\):\s*attribute_transfer\s*-\s*.*$", re.M)
        out = ret_pat.sub(
            f"{fig.label} (absent motion donor from {video_label}): attribute_transfer - {fig.label} does not appear "
            f"in the target video and serves strictly as the motion, pose, blocking and timing donor for {incoming}'s "
            f"head-to-toe substitution; {incoming} takes over the position in frame, actions and timing of "
            f"{fig.descriptor}, whose own hair, facial features, chest, torso, and full-body appearance from head to "
            "toe are discarded and not retained.",
            out,
        )

    changes = ", ".join(
        f"{inc} substitutes in place of {fig.label} (using {fig.label} solely as an absent motion donor)"
        for inc, fig in swap_pairs
    )
    vid_pat = re.compile(rf"^{re.escape(video_label)}\s*\(source video editing\):\s*fully_preserved\s*-\s*.*$", re.M)
    if len(swap_pairs) == 1:
        vid_ret = (
            f"{video_label} (source video editing): partially_preserved - the background setting, lighting, "
            f"camera framing, camera movement, timing, and the appearance and clothes of the other subject that appears "
            f"in {video_label} are kept unchanged while {changes}, and the replaced donor's appearance is discarded."
        )
    else:
        vid_ret = (
            f"{video_label} (source video editing): partially_preserved - the background setting, lighting, "
            f"camera framing, camera movement, action choreography, and timing of {video_label} are kept unchanged "
            f"while {changes}, each replacement strictly following their respective donor's exact movements, poses, "
            "and garment states (with any recolored or restyled attire described in the shots) while all replaced "
            "donors' facial and physical appearances are discarded."
        )
    out = vid_pat.sub(vid_ret, out)
    return out


def _clean_unicode_hazards(text: str) -> str:
    try:
        from h3ir.validate import UNICODE_HAZARDS
        for bad, good in UNICODE_HAZARDS.items():
            if bad in text:
                text = text.replace(bad, good)
    except Exception:
        pass
    return text


def _validate(text: str, mode: Mode, frames: int, images: list, videos: list, audios: list,
              shots: list[dict[str, Any]], absent_donors: set[str] | None = None) -> list[str]:
    try:
        from h3ir.validate import Context, validate
        ctx = Context(mode=mode.value, duration_s=frames / FPS, n_pictures=len(images), n_videos=len(videos),
                      n_audios=len(audios),
                      expected_dialogue=tuple(d["line"] for s in shots for d in s.get("dialogue") or []),
                      generation_task=True)
        donors = absent_donors or set()
        out = []
        for f in validate(text, ctx):
            if f.severity not in ("ERROR", "WARN"):
                continue
            if f.rule == "R3-missing-appears-in" and any(lbl in f.msg for lbl in donors):
                continue
            out.append(f"{f.severity}: {f.rule}: {f.msg}")
        return out
    except Exception as e:  # the validator is advisory; a crash in it never blocks a render
        return [f"validator unavailable: {e.__class__.__name__}"]
