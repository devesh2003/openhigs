"""/api/studio routes (see studio/frontend/src/cine/types.ts for the response shapes)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .service import CineService, Conflict, Finished, Stale, StudioError
from .store import NotFound

router = APIRouter(prefix="/api/studio")
_service: CineService | None = None


def bind(service: CineService) -> None:
    global _service
    _service = service


def svc() -> CineService:
    if _service is None:
        raise HTTPException(503, "Studio is starting")
    return _service


def _stale(e: Stale) -> HTTPException:
    return HTTPException(409, {"message": str(e), "version": e.version, "stale": True})


def guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Stale as e:
        raise _stale(e)
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    except StudioError as e:
        raise HTTPException(400, str(e))
    except Finished as e:
        raise HTTPException(409, str(e))


async def aguard(coro):
    try:
        return await coro
    except Stale as e:
        raise _stale(e)
    except NotFound as e:
        raise HTTPException(404, str(e).strip("'\""))
    except StudioError as e:
        raise HTTPException(400, str(e))
    except Finished as e:
        raise HTTPException(409, str(e))


class NameBody(BaseModel):
    name: str = ""


class ProjectPatch(BaseModel):
    ifVersion: int | None = None     # 409 unless the project is still at this version
    name: str | None = None
    config: dict[str, Any] | None = None
    look: dict[str, Any] | None = None
    audio: dict[str, Any] | None = None


class SubjectBody(BaseModel):
    ifVersion: int | None = None
    handle: str | None = None
    kind: str | None = None
    descriptor: str | None = None
    details: str | None = None
    assets: list[str] | None = None
    voice: str | None = None
    pinned: bool | None = None
    tags: list[str] | None = None
    motionMode: str | None = None    # motion subjects: swap | transfer | camera (cine/motion.py)
    motionWho: str | None = None     # who in the motion video each performer replaces, in order


class SceneBody(BaseModel):
    ifVersion: int | None = None
    title: str | None = None
    prompt: str | None = None
    durationS: float | None = None
    configOverrides: dict[str, Any] | None = None
    lookOverrides: dict[str, Any] | None = None
    typography: str | None = None
    shots: list[dict[str, Any]] | None = None


class ReorderBody(BaseModel):
    ids: list[str]


class PlanBody(BaseModel):
    method: str = "llm"
    force: bool = False


class CompileBody(BaseModel):
    overwriteCustom: bool = False


class RenderBody(BaseModel):
    clipIds: list[str] | None = None
    takes: int | None = Field(default=None, ge=1, le=8)
    seeds: list[int] | None = Field(default=None, max_length=8)  # clip renders only: one take per seed


class StitchBody(BaseModel):
    resolution: str = "draft"


class ExtendBody(BaseModel):
    prompt: str = ""
    seconds: float = 8.0


class MasterBody(BaseModel):
    resolution: str = "2k"


@router.get("/options")
async def options():
    from .. import loras
    return {**svc().options(), "loras": await loras.available()}


@router.get("/projects")
async def list_projects():
    return {"projects": svc().projects()}


@router.post("/projects")
async def create_project(body: NameBody):
    return svc().create_project(body.name)


@router.post("/projects/{pid}/clone")
async def clone_project(pid: str, body: NameBody):
    return guard(svc().clone_project, pid, body.name)


@router.get("/projects/{pid}")
async def get_project(pid: str):
    return guard(svc().bundle, pid)


@router.patch("/projects/{pid}")
async def patch_project(pid: str, body: ProjectPatch):
    return guard(svc().patch_project, pid, body.model_dump(exclude_unset=True))


@router.delete("/projects/{pid}")
async def delete_project(pid: str):
    await aguard(svc().delete_project(pid))
    return {"ok": True}


@router.post("/projects/{pid}/subjects")
async def create_subject(pid: str, body: SubjectBody):
    return guard(svc().create_subject, pid, body.model_dump(exclude_unset=True))


@router.patch("/subjects/{sid}")
async def patch_subject(sid: str, body: SubjectBody):
    return guard(svc().patch_subject, sid, body.model_dump(exclude_unset=True))


@router.post("/subjects/{sid}/describe")
async def describe_subject(sid: str):
    return await aguard(svc().describe_subject(sid))


@router.delete("/subjects/{sid}")
async def delete_subject(sid: str):
    guard(svc().delete_subject, sid)
    return {"ok": True}


@router.post("/projects/{pid}/scenes")
async def create_scene(pid: str, body: SceneBody):
    return guard(svc().create_scene, pid, body.model_dump(exclude_unset=True))


@router.post("/projects/{pid}/scenes/reorder")
async def reorder_scenes(pid: str, body: ReorderBody):
    return guard(svc().reorder_scenes, pid, body.ids)


@router.patch("/scenes/{sid}")
async def patch_scene(sid: str, body: SceneBody):
    return guard(svc().patch_scene, sid, body.model_dump(exclude_unset=True))


@router.delete("/scenes/{sid}")
async def delete_scene(sid: str):
    await aguard(svc().delete_scene(sid))
    return {"ok": True}


@router.post("/scenes/{sid}/plan")
async def plan_scene(sid: str, body: PlanBody):
    if body.method not in ("llm", "heuristic"):
        raise HTTPException(400, "method must be llm or heuristic")
    return await aguard(svc().plan(sid, body.method, body.force))


@router.post("/scenes/{sid}/compile")
async def compile_scene(sid: str, body: CompileBody):
    try:
        return guard(svc().compile, sid, body.overwriteCustom)
    except Conflict as e:
        return JSONResponse({"detail": {"message": e.message, "customClips": e.custom}}, status_code=409)


@router.get("/scenes/{sid}/estimate")
async def estimate(sid: str):
    return guard(svc().estimate, sid)


@router.post("/scenes/{sid}/render")
async def render_scene(sid: str, body: RenderBody):
    return guard(svc().render, sid, body.clipIds, body.takes)


@router.post("/scenes/{sid}/stitch")
async def stitch_scene(sid: str, body: StitchBody):
    return guard(svc().stitch, sid, body.resolution)


@router.patch("/clips/{cid}")
async def patch_clip(cid: str, body: dict[str, Any]):
    allowed = {"configOverrides", "brief", "selectedTake", "retention", "ifVersion"}
    unknown = set(body) - allowed
    if unknown:
        raise HTTPException(400, f"Unknown clip fields: {sorted(unknown)}")
    return guard(svc().patch_clip, cid, body)


@router.post("/clips/{cid}/render")
async def render_clip(cid: str, body: RenderBody):
    return guard(svc().render_clip, cid, body.takes, body.seeds)


@router.delete("/clips/{cid}")
async def delete_clip(cid: str):
    return await aguard(svc().delete_clip(cid))


@router.post("/takes/{tid}/sequel")
async def sequel(tid: str, body: ExtendBody):
    return guard(svc().extend, tid, "sequel", body.prompt, body.seconds)


@router.post("/takes/{tid}/prequel")
async def prequel(tid: str, body: ExtendBody):
    return guard(svc().extend, tid, "prequel", body.prompt, body.seconds)


@router.post("/takes/{tid}/master")
async def master(tid: str, body: MasterBody):
    return guard(svc().master, tid, body.resolution)


@router.post("/takes/{tid}/cancel")
async def cancel_take(tid: str):
    return await aguard(svc().cancel_take(tid))


@router.delete("/takes/{tid}")
async def delete_take(tid: str):
    return await aguard(svc().delete_take(tid))
