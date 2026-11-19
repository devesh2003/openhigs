"""A minimal MCP server over stdio (newline-delimited JSON-RPC 2.0): initialize, tools/list,
tools/call, ping. Each call runs as its own task, so a long `wait_for_jobs` does not block pings
or cancellation."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("studio.mcp")

PROTOCOL_VERSION = "2025-06-18"


class ToolError(Exception):
    """A failure the model should read and act on (returned as isError content, not a crash)."""


@dataclass
class Image:
    path: Path
    caption: str = ""


@dataclass
class Tool:
    name: str
    description: str
    schema: dict[str, Any]
    fn: Callable[..., Awaitable[Any]]
    annotations: dict[str, Any] = field(default_factory=dict)


MODEL_IMAGE_SIDE = 1280


def image_content(img: Image) -> list[dict[str, Any]]:
    """The image for the model, at most MODEL_IMAGE_SIDE on its long side: every image stays in the
    conversation and is re-sent each turn, so size is paid many times (the file keeps full size)."""
    from PIL import Image as PILImage

    with PILImage.open(img.path) as im:
        if max(im.size) > MODEL_IMAGE_SIDE:
            im = im.convert("RGB")
            im.thumbnail((MODEL_IMAGE_SIDE, MODEL_IMAGE_SIDE), PILImage.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
            data, mime = buf.getvalue(), "image/jpeg"
        else:
            data = img.path.read_bytes()
            mime = "image/png" if img.path.suffix.lower() == ".png" else "image/jpeg"
    out = [{"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime}]
    out.append({"type": "text", "text": f"{img.caption + ' ' if img.caption else ''}(saved at {img.path})"})
    return out


def to_content(result: Any) -> list[dict[str, Any]]:
    """Tool results: str, dict/list (JSON), Image, or a list mixing those."""
    items = result if isinstance(result, list) and any(isinstance(r, (Image, str)) for r in result) else [result]
    out: list[dict[str, Any]] = []
    for r in items:
        if isinstance(r, Image):
            out += image_content(r)
        elif isinstance(r, str):
            out.append({"type": "text", "text": r})
        else:
            out.append({"type": "text", "text": json.dumps(r, ensure_ascii=False, indent=1, default=str)})
    return out


class Server:
    def __init__(self, name: str, version: str, instructions: str = "") -> None:
        self.name, self.version, self.instructions = name, version, instructions
        self.tools: dict[str, Tool] = {}
        self._tasks: dict[Any, asyncio.Task] = {}
        self._out_lock = asyncio.Lock()

    def tool(self, name: str, description: str, schema: dict[str, Any], **annotations: Any):
        def deco(fn):
            self.tools[name] = Tool(name, description, schema, fn, annotations)
            return fn
        return deco

    async def _send(self, msg: dict[str, Any]) -> None:
        line = json.dumps(msg, ensure_ascii=False) + "\n"
        async with self._out_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    async def _reply(self, mid: Any, result: Any = None, error: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": mid}
        msg["error" if error else "result"] = error or result
        await self._send(msg)

    async def _call(self, mid: Any, params: dict[str, Any]) -> None:
        tool = self.tools.get(params.get("name") or "")
        if not tool:
            await self._reply(mid, error={"code": -32602, "message": f"unknown tool {params.get('name')!r}"})
            return
        try:
            result = await tool.fn(**(params.get("arguments") or {}))
            await self._reply(mid, {"content": to_content(result), "isError": False})
        except ToolError as e:
            await self._reply(mid, {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True})
        except asyncio.CancelledError:
            raise
        except TypeError as e:
            await self._reply(mid, {"content": [{"type": "text", "text": f"Error: bad arguments ({e})"}],
                                    "isError": True})
        except Exception as e:  # noqa: BLE001 - every failure goes back to the model as text
            log.error("tool %s failed: %s", tool.name, traceback.format_exc())
            await self._reply(mid, {"content": [{"type": "text", "text": f"Error: {e.__class__.__name__}: {e}"}],
                                    "isError": True})
        finally:
            self._tasks.pop(mid, None)

    async def handle(self, msg: dict[str, Any]) -> None:
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method == "initialize":
            await self._reply(mid, {
                "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.name, "version": self.version},
                **({"instructions": self.instructions} if self.instructions else {}),
            })
        elif method == "tools/list":
            await self._reply(mid, {"tools": [
                {"name": t.name, "description": t.description, "inputSchema": t.schema,
                 **({"annotations": t.annotations} if t.annotations else {})} for t in self.tools.values()]})
        elif method == "tools/call":
            self._tasks[mid] = asyncio.create_task(self._call(mid, params))
        elif method == "ping":
            await self._reply(mid, {})
        elif method == "notifications/cancelled":
            task = self._tasks.pop(params.get("requestId"), None)
            if task:
                task.cancel()
        elif mid is not None and method:
            await self._reply(mid, error={"code": -32601, "message": f"method not found: {method}"})

    async def serve(self) -> None:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=64 * 1024 * 1024)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            await self.handle(msg)
        for t in list(self._tasks.values()):
            t.cancel()


def run(server: Server) -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    asyncio.run(server.serve())
