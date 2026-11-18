"""Edit operations for long text and shot lists, so the agent changes what it means to change instead
of sending a whole field back (a rewritten 9,000-character prompt silently loses whatever it drops)."""
from __future__ import annotations

import copy
from typing import Any

WHOLE_FIELD_MAX = 500
SHOT_FIELDS = ("startS", "framing", "movement", "action", "subjects", "performance", "camera", "sound", "dialogue")


class OpError(ValueError):
    pass


def _unique(text: str, find: str, what: str) -> int:
    if not find:
        raise OpError(f"{what}: `find` is empty")
    n = text.count(find)
    if n == 0:
        raise OpError(f"{what}: {find[:80]!r} is not in the text (copy it exactly, including punctuation)")
    if n > 1:
        raise OpError(f"{what}: {find[:80]!r} occurs {n} times; include more surrounding words so it is unique")
    return text.index(find)


def apply_text_ops(text: str, ops: list[dict[str, Any]], field: str = "prompt") -> str:
    """replace_span{find, with} | insert{after|before, text} | append{text} | delete_span{find} | set{text}.
    `set` replaces the whole field and is only for fields up to WHOLE_FIELD_MAX characters."""
    out = text or ""
    for i, op in enumerate(ops):
        kind, what = op.get("op"), f"{field} op {i + 1} ({op.get('op')})"
        if kind == "replace_span":
            at = _unique(out, op.get("find") or "", what)
            out = out[:at] + str(op.get("with") or "") + out[at + len(op["find"]):]
        elif kind == "delete_span":
            at = _unique(out, op.get("find") or "", what)
            out = out[:at] + out[at + len(op["find"]):]
        elif kind == "insert":
            text_ = str(op.get("text") or "")
            if op.get("after"):
                at = _unique(out, op["after"], what) + len(op["after"])
            elif op.get("before"):
                at = _unique(out, op["before"], what)
            else:
                raise OpError(f"{what}: give `after` or `before` (or use append)")
            out = out[:at] + text_ + out[at:]
        elif kind == "append":
            out = out + str(op.get("text") or "")
        elif kind == "set":
            if len(out) > WHOLE_FIELD_MAX:
                raise OpError(f"{what}: the {field} is {len(out)} characters; edit it with replace_span/insert/"
                              f"delete_span instead of rewriting it whole")
            out = str(op.get("text") or "")
        else:
            raise OpError(f"{what}: unknown op (use replace_span, insert, append, delete_span or set)")
    return out


def apply_shot_ops(shots: list[dict[str, Any]], ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """set_shot_field{idx, field, value} | replace_in_shot{idx, field, find, with} | add_shot{after_idx, shot}
    | remove_shot{idx}. Indexes refer to the list as it is before this batch; shots keep their order by startS."""
    out = copy.deepcopy(shots)
    by_idx = {i: s for i, s in enumerate(out)}
    removed: set[int] = set()
    added: list[tuple[float, dict[str, Any]]] = []
    for n, op in enumerate(ops):
        kind, what = op.get("op"), f"shot op {n + 1} ({op.get('op')})"
        if kind == "add_shot":
            shot = dict(op.get("shot") or {})
            if "startS" not in shot:
                raise OpError(f"{what}: the new shot needs startS (seconds from the scene start)")
            base = {"framing": "medium", "movement": "static", "subjects": [], "action": "", "performance": [],
                    "dialogue": [], "sound": "", "camera": None}
            added.append((float(shot["startS"]), {**base, **shot}))
            continue
        idx = op.get("idx")
        if not isinstance(idx, int) or idx not in by_idx:
            raise OpError(f"{what}: idx {idx!r} is not a shot (0-{len(out) - 1})")
        if idx in removed:
            raise OpError(f"{what}: shot {idx} was removed earlier in this batch")
        shot = by_idx[idx]
        if kind == "remove_shot":
            removed.add(idx)
        elif kind == "set_shot_field":
            field = op.get("field")
            if field not in SHOT_FIELDS:
                raise OpError(f"{what}: field must be one of {', '.join(SHOT_FIELDS)}")
            shot[field] = op.get("value")
        elif kind == "replace_in_shot":
            field = op.get("field") or "action"
            if field not in ("action", "sound"):
                raise OpError(f"{what}: replace_in_shot works on action or sound")
            cur = str(shot.get(field) or "")
            at = _unique(cur, op.get("find") or "", what)
            shot[field] = cur[:at] + str(op.get("with") or "") + cur[at + len(op["find"]):]
        else:
            raise OpError(f"{what}: unknown op (use set_shot_field, replace_in_shot, add_shot or remove_shot)")
    kept = [s for i, s in by_idx.items() if i not in removed] + [s for _, s in added]
    kept.sort(key=lambda s: float(s.get("startS") or 0))
    if not kept:
        raise OpError("a scene needs at least one shot")
    for i, s in enumerate(kept):
        s["idx"] = i
    return kept
