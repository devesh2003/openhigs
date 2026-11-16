"""ComfyUI HTTP + websocket client."""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import websockets

log = logging.getLogger("studio.comfy")

VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv")

EventHandler = Callable[[str, dict[str, Any]], Awaitable[None] | None]


class ComfyError(Exception):
    pass


class ComfyInterrupted(ComfyError):
    pass


def format_prompt_error(body: Any) -> str:
    """Make ComfyUI's /prompt 400 response readable."""
    if not isinstance(body, dict):
        return f"ComfyUI rejected the workflow: {str(body)[:500]}"
    parts = []
    err = body.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or err.get("type") or "invalid prompt"
        if err.get("details"):
            msg += f" ({err['details']})"
        parts.append(msg)
    elif err:
        parts.append(str(err))
    for node_id, info in (body.get("node_errors") or {}).items():
        cls = info.get("class_type", "?") if isinstance(info, dict) else "?"
        errs = info.get("errors", []) if isinstance(info, dict) else []
        details = "; ".join(
            (e.get("message", "") + (f": {e['details']}" if e.get("details") else "")).strip()
            for e in errs if isinstance(e, dict)
        )
        parts.append(f"node {node_id} ({cls}): {details or 'error'}")
    return "ComfyUI rejected the workflow: " + (" | ".join(parts) or "unknown error")


def find_video_outputs(outputs: dict[str, Any], preferred_node: str | None) -> list[dict[str, Any]]:
    """Find output file entries (dicts with a video 'filename'), preferring `preferred_node`."""
    def scan(obj: Any, acc: list[dict[str, Any]]) -> None:
        if isinstance(obj, dict):
            fn = obj.get("filename")
            if isinstance(fn, str) and fn.lower().endswith(VIDEO_EXTS):
                acc.append(obj)
                return
            for v in obj.values():
                scan(v, acc)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                scan(v, acc)

    found: list[dict[str, Any]] = []
    if preferred_node is not None and str(preferred_node) in outputs:
        scan(outputs[str(preferred_node)], found)
    if not found:
        scan(outputs, found)
    return found


def extract_text(node_output: Any) -> str | None:
    if not isinstance(node_output, dict):
        return None
    for key in ("text", "string", "STRING", "brief"):
        val = node_output.get(key)
        if isinstance(val, list) and val:
            val = val[0]
            if isinstance(val, list) and val:
                val = val[0]
        if isinstance(val, str) and val.strip():
            return val
    return None


class ComfyClient:
    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")
        self.ws_base = ("wss://" if self.base.startswith("https") else "ws://") + self.base.split("://", 1)[1]
        self.http = httpx.AsyncClient(base_url=self.base, timeout=httpx.Timeout(30.0, connect=5.0))

    async def close(self) -> None:
        await self.http.aclose()

    async def system_stats(self, timeout: float = 3.0) -> dict[str, Any] | None:
        try:
            r = await self.http.get("/system_stats", timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception:
            return None

    async def upload_input(self, path: Path, name: str) -> str:
        """Upload any file into ComfyUI's input dir; returns the name to use in loader nodes."""
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        try:
            with open(path, "rb") as fh:
                r = await self.http.post(
                    "/upload/image",
                    files={"image": (name, fh, mime)},
                    data={"type": "input", "overwrite": "true"},
                    timeout=httpx.Timeout(600.0, connect=5.0),
                )
        except httpx.HTTPError as e:
            raise ComfyError(f"ComfyUI unreachable while uploading {name}: {e}") from e
        if r.status_code != 200:
            raise ComfyError(f"ComfyUI upload of {name} failed: HTTP {r.status_code} {r.text[:300]}")
        info = r.json()
        sub = info.get("subfolder") or ""
        return f"{sub}/{info['name']}" if sub else info["name"]

    async def download(self, entry: dict[str, Any], dest: Path) -> None:
        params = {
            "filename": entry["filename"],
            "subfolder": entry.get("subfolder", ""),
            "type": entry.get("type", "output"),
        }
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            async with self.http.stream("GET", "/view", params=params,
                                        timeout=httpx.Timeout(600.0, connect=5.0)) as r:
                if r.status_code != 200:
                    raise ComfyError(f"ComfyUI /view failed for {entry['filename']}: HTTP {r.status_code}")
                with open(tmp, "wb") as fh:
                    async for chunk in r.aiter_bytes(1 << 20):
                        fh.write(chunk)
        except httpx.HTTPError as e:
            raise ComfyError(f"ComfyUI download failed: {e}") from e
        tmp.replace(dest)

    async def history(self, prompt_id: str) -> dict[str, Any] | None:
        r = await self.http.get(f"/history/{prompt_id}")
        r.raise_for_status()
        return r.json().get(prompt_id)

    async def cancel(self, prompt_id: str) -> None:
        """Remove from queue if pending, and interrupt if it is running (targeted by prompt_id)."""
        for path, body in (("/queue", {"delete": [prompt_id]}), ("/interrupt", {"prompt_id": prompt_id})):
            try:
                await self.http.post(path, json=body, timeout=5.0)
            except Exception as e:
                log.warning("cancel %s %s failed: %s", path, prompt_id, e)

    async def _connect_ws(self, client_id: str):
        return await websockets.connect(
            f"{self.ws_base}/ws?clientId={client_id}", max_size=None, open_timeout=10,
            ping_interval=20, ping_timeout=60,
        )

    async def run(self, api_prompt: dict[str, Any], on_event: EventHandler | None = None) -> dict[str, Any]:
        """Queue a prompt and wait for it. Returns the /history entry.

        Events passed to on_event(kind, data): queued{prompt_id}, start, executing{node},
        progress{value,max,node}, cached{nodes}, executed{node,output}.
        """
        async def emit(kind: str, data: dict[str, Any]) -> None:
            if on_event is None:
                return
            res = on_event(kind, data)
            if asyncio.iscoroutine(res):
                await res

        client_id = uuid.uuid4().hex
        try:
            ws = await self._connect_ws(client_id)
        except Exception as e:
            raise ComfyError(f"ComfyUI unreachable at {self.base}: {e}") from e

        prompt_id: str | None = None
        try:
            try:
                r = await self.http.post("/prompt", json={"prompt": api_prompt, "client_id": client_id})
            except httpx.HTTPError as e:
                raise ComfyError(f"ComfyUI unreachable at {self.base}: {e}") from e
            if r.status_code != 200:
                try:
                    body = r.json()
                except json.JSONDecodeError:
                    body = r.text
                raise ComfyError(format_prompt_error(body))
            prompt_id = r.json()["prompt_id"]
            log.info("queued ComfyUI prompt %s", prompt_id)
            await emit("queued", {"prompt_id": prompt_id})

            last_poll = time.monotonic()
            last_reconnect = 0.0
            while True:
                msg = None
                if ws is not None:
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                    except asyncio.TimeoutError:
                        pass
                    except websockets.ConnectionClosed:
                        log.warning("ComfyUI websocket closed; falling back to polling")
                        ws = None
                else:
                    await asyncio.sleep(2.0)
                    if time.monotonic() - last_reconnect > 10:
                        last_reconnect = time.monotonic()
                        try:
                            ws = await self._connect_ws(client_id)
                        except Exception:
                            ws = None

                if isinstance(msg, str):
                    try:
                        m = json.loads(msg)
                    except json.JSONDecodeError:
                        m = {}
                    mtype, data = m.get("type"), m.get("data") or {}
                    if data.get("prompt_id") not in (None, prompt_id):
                        continue
                    if mtype == "execution_start":
                        await emit("start", {})
                    elif mtype == "executing":
                        if data.get("node") is None and data.get("prompt_id") == prompt_id:
                            break
                        await emit("executing", {"node": data.get("node")})
                    elif mtype == "progress":
                        await emit("progress", {"value": data.get("value", 0), "max": data.get("max", 1),
                                                "node": data.get("node")})
                    elif mtype == "execution_cached":
                        await emit("cached", {"nodes": data.get("nodes", [])})
                    elif mtype == "executed":
                        await emit("executed", {"node": data.get("node"), "output": data.get("output") or {}})
                    elif mtype == "execution_success":
                        break
                    elif mtype == "execution_error":
                        raise ComfyError(
                            f"ComfyUI error in {data.get('node_type', '?')} (node {data.get('node_id', '?')}): "
                            f"{data.get('exception_type', '')}: {data.get('exception_message', '').strip()}"
                        )
                    elif mtype == "execution_interrupted":
                        raise ComfyInterrupted("Interrupted in ComfyUI")

                if time.monotonic() - last_poll > 5.0:
                    last_poll = time.monotonic()
                    try:
                        entry = await self.history(prompt_id)
                    except Exception:
                        entry = None
                    if entry:
                        status = entry.get("status") or {}
                        if status.get("status_str") == "error":
                            raise ComfyError(_history_error(status))
                        if status.get("completed", True):
                            break

            entry = None
            for _ in range(10):
                entry = await self.history(prompt_id)
                if entry:
                    break
                await asyncio.sleep(0.5)
            if not entry:
                raise ComfyError(f"ComfyUI prompt {prompt_id} finished but has no history entry")
            status = entry.get("status") or {}
            if status.get("status_str") == "error":
                raise ComfyError(_history_error(status))
            return entry
        except asyncio.CancelledError:
            if prompt_id:
                log.info("cancelling ComfyUI prompt %s", prompt_id)
                await asyncio.shield(self.cancel(prompt_id))
            raise
        finally:
            if ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass


def _history_error(status: dict[str, Any]) -> str:
    for item in status.get("messages") or []:
        if isinstance(item, (list, tuple)) and len(item) == 2 and item[0] == "execution_error":
            d = item[1] or {}
            return (f"ComfyUI error in {d.get('node_type', '?')} (node {d.get('node_id', '?')}): "
                    f"{d.get('exception_message', '').strip()}")
        if isinstance(item, (list, tuple)) and len(item) == 2 and item[0] == "execution_interrupted":
            return "Interrupted in ComfyUI"
    return "ComfyUI execution failed"
