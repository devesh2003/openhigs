"""Queue one builder graph on the live ComfyUI and wait for it: python smoke_render.py draft|upscale [json overrides]."""

import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from workflows import builder  # noqa: E402

COMFY = "http://127.0.0.1:8188"


def post(path, payload):
    req = urllib.request.Request(COMFY + path, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def get(path):
    with urllib.request.urlopen(COMFY + path) as r:
        return json.load(r)


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else "draft"
    overrides = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    if kind == "draft":
        p = dict(prompt="A matte black water bottle rotates slowly on a concrete plinth, soft studio rim light, "
                        "macro push-in on the embossed logo, gentle ambient hum.",
                 enhance=False, frames=124, width=1344, height=768, aspect="16:9", steps=20, quality="standard",
                 seed=42, music="auto", creativity="balanced", shots="auto", images=[], videos=[], audios=[],
                 start_frame=None, end_frame=None, output_prefix="smoke/draft")
        p.update(overrides)
        graph, outs = builder.build_draft(p)
    else:
        p = dict(video="smoke_window.mp4", brief="A matte black water bottle on a plinth.", resolution="1080p",
                 width=1344, height=768, seed=42, output_prefix="smoke/upscale")
        p.update(overrides)
        graph, outs = builder.build_upscale(p)

    t0 = time.time()
    res = post("/prompt", {"prompt": graph, "client_id": "smoke"})
    pid = res["prompt_id"]
    print("queued", pid, outs, flush=True)
    while True:
        h = get(f"/history/{pid}")
        if pid in h:
            st = h[pid]["status"]
            print(json.dumps(st)[:2000])
            print(json.dumps(h[pid]["outputs"])[:2000])
            break
        time.sleep(5)
    print(f"elapsed {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
