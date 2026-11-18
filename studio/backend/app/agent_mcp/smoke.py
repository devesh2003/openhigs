"""Smoke-test MCP server for the Director's Codex profile (see tests/live_director_smoke.py):
network reach from outside the sandbox, image results, and long-running calls."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import httpx

from .protocol import Image, Server, run

server = Server("studio-smoke", "0")


@server.tool("studio_health", "GET the studio's /api/health and return it.",
             {"type": "object", "properties": {}, "additionalProperties": False})
async def studio_health():
    url = os.environ.get("STUDIO_URL", "http://127.0.0.1:8001")
    async with httpx.AsyncClient(timeout=5) as c:
        r = await c.get(f"{url}/api/health")
    return {"status": r.status_code, "body": r.json()}


@server.tool("wait", "Sleep for `seconds` and return how long it slept.",
             {"type": "object", "properties": {"seconds": {"type": "number"}}, "required": ["seconds"],
              "additionalProperties": False})
async def wait(seconds: float):
    await asyncio.sleep(seconds)
    return f"slept {seconds} s"


@server.tool("show_image", "Return the image file at `path` so you can look at it.",
             {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
              "additionalProperties": False})
async def show_image(path: str):
    return Image(Path(path), "Here is the image.")


if __name__ == "__main__":
    run(server)
