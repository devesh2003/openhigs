"""End-to-end API walkthrough against a running studio (mock mode by default).

    venv/bin/python tests/walkthrough.py [--base http://127.0.0.1:8002] [--real]

Creates its own test assets and a test project; never touches other projects or uploads.
--real asks the LLM planner and expects real (slow) renders; default uses the heuristic planner.
"""
from __future__ import annotations

import argparse
import io
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from PIL import Image, ImageDraw


def image_bytes(color: tuple[int, int, int], shape: str) -> bytes:
    im = Image.new("RGB", (768, 768), (40, 40, 48))
    d = ImageDraw.Draw(im)
    if shape == "person":
        d.ellipse((284, 120, 484, 320), fill=color)
        d.rectangle((260, 330, 508, 700), fill=color)
    elif shape == "can":
        d.rectangle((300, 160, 468, 640), fill=color)
        d.ellipse((300, 130, 468, 190), fill=(220, 220, 225))
    else:
        d.rectangle((0, 420, 768, 768), fill=color)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def tone_wav(seconds: float) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "v.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
                        "-ar", "48000", str(out)], check=True)
        return out.read_bytes()


class Client:
    def __init__(self, base: str):
        self.c = httpx.Client(base_url=base, timeout=120)

    def req(self, method: str, path: str, expect: int = 200, **kw):
        r = self.c.request(method, path, **kw)
        if r.status_code != expect:
            raise SystemExit(f"{method} {path} -> {r.status_code} {r.text[:400]}")
        return r.json()

    def asset(self, name: str, data: bytes, filename: str):
        return self.req("POST", "/api/assets", files={"file": (filename, data)}, data={"name": name})


def wait_scene(cl: Client, pid: str, sid: str, pred, timeout: float, what: str):
    t0 = time.time()
    while time.time() - t0 < timeout:
        scene = next(s for s in cl.req("GET", f"/api/studio/projects/{pid}")["scenes"] if s["id"] == sid)
        if pred(scene):
            return scene
        time.sleep(2)
    raise SystemExit(f"timed out waiting for {what}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8002")
    ap.add_argument("--real", action="store_true")
    args = ap.parse_args()
    cl = Client(args.base)
    timeout = 7200 if args.real else 300

    maya = cl.asset("test-maya", image_bytes((200, 60, 60), "person"), "maya.png")
    maya2 = cl.asset("test-maya-side", image_bytes((190, 70, 70), "person"), "maya2.png")
    can = cl.asset("test-can", image_bytes((170, 180, 190), "can"), "can.png")
    voice = cl.asset("test-voice", tone_wav(4.0), "voice.wav")
    print("assets", maya["id"], can["id"], voice["id"])

    b = cl.req("POST", "/api/studio/projects", json={"name": "Walkthrough test"})
    pid = b["project"]["id"]
    cl.req("PATCH", f"/api/studio/projects/{pid}", json={"config": {"takes": 1}, "look": {"lens": "anamorphic"}})
    s1 = cl.req("POST", f"/api/studio/projects/{pid}/subjects", json={
        "handle": "maya", "kind": "character", "descriptor": "a young woman",
        "details": "short black hair, a red wool coat", "assets": [maya["id"], maya2["id"]], "voice": voice["id"]})
    cl.req("POST", f"/api/studio/projects/{pid}/subjects", json={
        "handle": "can", "kind": "product", "descriptor": "a silver soda can",
        "details": "brushed aluminium, a teal wave band", "assets": [can["id"]]})
    assert s1["assetInfo"] and s1["voiceInfo"], s1

    scene = cl.req("POST", f"/api/studio/projects/{pid}/scenes", json={
        "title": "Rooftop", "durationS": 25,
        "prompt": ('@maya walks across a rain-soaked rooftop at night, city lights below. '
                   'She pulls @can from her coat and lifts it toward the skyline. '
                   '@maya smiles: @speaks("We only get one shot.") '
                   'Rain beads on @can as it catches the neon. The city hums.')})
    sid = scene["id"]
    scene = cl.req("POST", f"/api/studio/scenes/{sid}/plan", json={"method": "llm" if args.real else "heuristic"})
    print("plan:", len(scene["shots"]), "shots;", scene["plan"]["method"], scene["plan"]["warnings"])
    lines = [d["line"] for s in scene["shots"] for d in s["dialogue"]]
    assert lines == ["We only get one shot."], lines

    counts = {}
    for policy in ("fixed", "max", "auto"):
        cl.req("PATCH", f"/api/studio/scenes/{sid}", json={"configOverrides": {"clip": {"policy": policy}}})
        scene = cl.req("POST", f"/api/studio/scenes/{sid}/compile", json={})
        counts[policy] = [(c["startS"], c["endS"], c["renderFrames"], c["startsInShot"]) for c in scene["clips"]]
        # max packs whole shots under the target, so it can need one clip per shot
        assert 2 <= len(scene["clips"]) <= (4 if policy == "max" else 3), (policy, counts[policy])
    print("clips per policy:", {k: len(v) for k, v in counts.items()})
    heads = []
    for c in scene["clips"]:
        assert c["brief"].startswith("subject_definitions:"), c["brief"][:80]
        heads.append("\n".join(ln for ln in c["brief"].split("summary:")[0].splitlines() if ln.startswith("<Subject")))
        assert c["refs"], "every clip carries the cast"
    # each clip numbers its own cast from Subject 1 (clip isolation), so definitions may differ between clips
    assert all(h.startswith("<Subject 1") for h in heads), heads
    print("subject definitions:", len(set(heads)), "distinct across", len(heads), "clips")
    print(scene["clips"][0]["brief"])
    print("router log:", scene["clips"][0]["routerLog"])

    est = cl.req("GET", f"/api/studio/scenes/{sid}/estimate")
    print("estimate:", round(est["totalS"] / 60, 1), "min, queue ahead", est["queueAhead"])

    scene = cl.req("POST", f"/api/studio/scenes/{sid}/render", json={})
    scene = wait_scene(cl, pid, sid, lambda s: all(c["status"] == "done" for c in s["clips"]), timeout, "renders")
    print("rendered:", [(c["id"], c["selectedTake"]) for c in scene["clips"]])

    first = scene["clips"][0]
    scene = cl.req("POST", f"/api/studio/takes/{first['selectedTake']}/prequel",
                   json={"prompt": "@maya climbs the last steps onto the roof.", "seconds": 5})
    last = scene["clips"][-1]
    scene = cl.req("POST", f"/api/studio/takes/{last['selectedTake']}/sequel",
                   json={"prompt": "@maya drinks from @can as the rain eases.", "seconds": 6})
    kinds = [c["kind"] for c in scene["clips"]]
    assert kinds[0] == "prequel" and kinds[-1] == "sequel", kinds
    pre_take = next(t["id"] for c in scene["clips"] if c["kind"] == "prequel" for t in c["takes"])
    cl.req("POST", f"/api/studio/takes/{last['selectedTake']}/sequel", json={"seconds": 5}, expect=400)
    print("second sequel on the same clip refused")
    scene = wait_scene(cl, pid, sid, lambda s: all(c["status"] == "done" for c in s["clips"]), timeout, "extensions")
    seq = next(c for c in scene["clips"] if c["kind"] == "sequel")
    assert seq["guides"] and seq["guides"][0]["kind"] == "tail", seq["guides"]
    print("extensions done; sequel brief:\n", seq["brief"])

    scene = cl.req("POST", f"/api/studio/scenes/{sid}/stitch", json={"resolution": "draft"})
    scene = wait_scene(cl, pid, sid, lambda s: (s["cuts"].get("draft") or {}).get("status") in ("done", "error"),
                       600, "stitch")
    cut = scene["cuts"]["draft"]
    assert cut["status"] == "done", cut
    kept = sum(c["keepEnd"] - c["keepStart"] for c in scene["clips"])
    print("cut:", cut["url"], cut["duration_s"], "s; expected", round(kept / 24, 3), "s; seams", cut["seams"])
    assert abs(cut["duration_s"] - kept / 24) < 0.1, (cut["duration_s"], kept / 24)

    if not args.real:
        take = scene["clips"][1]["selectedTake"]
        scene = cl.req("POST", f"/api/studio/takes/{take}/master", json={"resolution": "1080p"})
        scene = wait_scene(cl, pid, sid, lambda s: any(u["status"] == "done" for c in s["clips"] for t in c["takes"]
                                                      for u in t.get("upscales") or []), timeout, "master")
        print("master done")
    print("WALKTHROUGH OK", pid)


if __name__ == "__main__":
    sys.exit(main())
