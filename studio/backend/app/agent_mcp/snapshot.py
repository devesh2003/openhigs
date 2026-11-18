"""Compact views of a project bundle (GET /api/studio/projects/{pid}) for the Director: a small
overview by default, full detail per scene and clip on request."""
from __future__ import annotations

from typing import Any

HEAD = 400


def _take(t: dict[str, Any]) -> dict[str, Any]:
    out = {"id": t["id"], "take": t.get("take"), "status": t.get("status")}
    if t.get("status") in ("queued", "running"):
        out["progress"] = round(float(t.get("progress") or 0), 2)
        out["stage"] = t.get("stage")
    if t.get("error"):
        out["error"] = str(t["error"])[:300]
    if t.get("width"):
        out["size"] = f"{t['width']}x{t['height']}"
    for u in t.get("upscales") or []:
        out.setdefault("masters", []).append({"id": u.get("job_id"), "resolution": u.get("resolution"),
                                              "status": u.get("status")})
    return out


def clip_summary(c: dict[str, Any]) -> dict[str, Any]:
    rc = c.get("resolvedConfig") or {}
    return {
        "id": c["id"], "n": c.get("idx", 0) + 1, "kind": c.get("kind", "scene"),
        "span": [round(float(c.get("startS") or 0), 2), round(float(c.get("endS") or 0), 2)],
        "status": c.get("status"), "stale": c.get("stale", False), "selectedTake": c.get("selectedTake"),
        "takes": [_take(t) for t in c.get("takes") or []],
        "render": {"tier": (rc.get("output") or {}).get("tier", "native"), "quality": c.get("quality"),
                   "steps": c.get("steps"), "size": f"{c.get('width')}x{c.get('height')}", "frames": c.get("renderFrames")},
        "overrides": c.get("configOverrides") or {},
        "refs": [f"@{r.get('subject')}" if r.get("subject") else r.get("name") for r in c.get("refs") or []],
        "shots": len(c.get("shots") or []), "estimateS": c.get("estimateS"),
        "briefCustom": bool(c.get("briefCustom")), "warnings": len(c.get("warnings") or []),
        "version": c.get("version"),
    }


def scene_summary(s: dict[str, Any]) -> dict[str, Any]:
    plan = s.get("plan") or {}
    prompt = s.get("prompt") or ""
    return {
        "id": s["id"], "n": s.get("idx", 0) + 1, "title": s.get("title"), "version": s.get("version"),
        "durationS": s.get("durationS"), "promptChars": len(prompt),
        "promptHead": prompt[:HEAD] + ("..." if len(prompt) > HEAD else ""),
        "shots": len(s.get("shots") or []),
        "plan": {"method": plan.get("method"), "edited": bool(plan.get("edited")), "tempo": plan.get("tempo"),
                 "summary": (plan.get("summary") or "")[:300], "typography": plan.get("typography") or "",
                 "warnings": plan.get("warnings") or []} if plan else None,
        "overrides": {"config": s.get("configOverrides") or {}, "look": s.get("lookOverrides") or {}},
        "effective": {k: (s.get("effective") or {}).get("config", {}).get(k)
                      for k in ("clip", "output", "sampling", "takes", "lora")},
        "clips": [clip_summary(c) for c in s.get("clips") or []],
        "cuts": {res: {"status": c.get("status"), "url": c.get("url"), "error": c.get("error")}
                 for res, c in (s.get("cuts") or {}).items()},
        "warnings": s.get("warnings") or [], "estimateS": s.get("estimateS"),
    }


def subject_summary(s: dict[str, Any]) -> dict[str, Any]:
    out = {"id": s["id"], "handle": f"@{s['handle']}", "kind": s.get("kind"), "version": s.get("version"),
           "descriptor": s.get("descriptor") or s.get("autoDescriptor") or "",
           "details": (s.get("details") or "")[:300],
           "assets": [{"id": a["id"], "name": a.get("name"), "kind": a.get("kind")} for a in s.get("assetInfo") or []],
           "voice": (s.get("voiceInfo") or {}).get("name"), "pinned": bool(s.get("pinned"))}
    if s.get("kind") == "motion":
        out.update(motionMode=s.get("motionMode"), motionWho=s.get("motionWho"))
    return out


def overview(bundle: dict[str, Any], run: dict[str, Any] | None = None) -> dict[str, Any]:
    p = bundle["project"]
    eff = bundle.get("effective") or {}
    out = {
        "project": {"id": p["id"], "name": p["name"], "version": p.get("version")},
        "config": {"project": p.get("config") or {}, "effective": eff.get("config")},
        "look": {"project": p.get("look") or {}, "effective": eff.get("look")},
        "audio": eff.get("audio"),
        "subjects": [subject_summary(s) for s in bundle.get("subjects") or []],
        "scenes": [scene_summary(s) for s in bundle.get("scenes") or []],
    }
    if run:
        out["run"] = run_summary(run)
    return out


def run_summary(run: dict[str, Any]) -> dict[str, Any]:
    b, u = run.get("budgets") or {}, run.get("used") or {}
    return {"id": run.get("id"), "status": run.get("status"), "approvals": run.get("approvals") or [],
            "budget": {"gpuMinutes": f"{float(u.get('gpuS') or 0) / 60:.1f} / {b.get('gpuMinutes')}",
                       "renders": f"{u.get('renders', 0)} / {b.get('renders')}",
                       "iterations": f"{u.get('iterations', 0)} / {b.get('iterations')}"}}


def scene_detail(s: dict[str, Any]) -> dict[str, Any]:
    out = scene_summary(s)
    out.pop("promptHead")
    out["prompt"] = s.get("prompt") or ""
    out["shotList"] = s.get("shots") or []
    out["plan"] = {k: v for k, v in (s.get("plan") or {}).items() if k not in ("hash",)} or None
    out["effective"] = s.get("effective")
    return out


def clip_detail(c: dict[str, Any]) -> dict[str, Any]:
    out = clip_summary(c)
    out.update({
        "shotList": c.get("shots") or [],
        "refs": [{k: r.get(k) for k in ("upload_id", "subject", "kind", "role", "retention", "name", "trim", "performers")
                  if r.get(k) is not None} for r in c.get("refs") or []],
        "routerLog": c.get("routerLog") or [], "guides": c.get("guides") or [],
        "warnings": c.get("warnings") or [], "findings": c.get("findings") or [],
        "keep": [c.get("keepStart"), c.get("keepEnd")], "leadFrames": c.get("leadFrames"),
        "mode": c.get("mode"), "retention": c.get("retention") or {},
    })
    return out


def find_clip(bundle: dict[str, Any], cid: str) -> tuple[dict[str, Any], dict[str, Any]]:
    for s in bundle.get("scenes") or []:
        for c in s.get("clips") or []:
            if c["id"] == cid:
                return s, c
    raise KeyError(f"clip {cid} is not in this project")


def find_scene(bundle: dict[str, Any], sid: str) -> dict[str, Any]:
    for s in bundle.get("scenes") or []:
        if s["id"] == sid:
            return s
    raise KeyError(f"scene {sid} is not in this project")


def find_take(bundle: dict[str, Any], tid: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    for s in bundle.get("scenes") or []:
        for c in s.get("clips") or []:
            for t in c.get("takes") or []:
                if t["id"] == tid:
                    return s, c, t
    raise KeyError(f"take {tid} is not in this project")
