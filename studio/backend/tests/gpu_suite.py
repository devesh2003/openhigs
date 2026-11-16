"""Real-render exit tests (cinematic-studios.md milestones 1-3) against a dev studio in real mode.

    venv/bin/python tests/gpu_suite.py [--base http://127.0.0.1:8002] [--phase refs,m1,seam,m2]

Everything runs in its own test projects and assets. The dev studio should run with
STUDIO_YIELD_TO pointing at the main studio so each take waits for that queue to be empty.
Writes a JSON report to /tmp/cine-gpu-report.json and frames to /tmp/cine-gpu/.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

OUT = Path("/tmp/cine-gpu")
REPORT = Path("/tmp/cine-gpu-report.json")


class Studio:
    def __init__(self, base: str):
        self.base = base
        self.c = httpx.Client(base_url=base, timeout=300)

    def req(self, method: str, path: str, expect: int = 200, **kw):
        r = self.c.request(method, path, **kw)
        if r.status_code != expect:
            raise SystemExit(f"{method} {path} -> {r.status_code} {r.text[:500]}")
        return r.json()

    def scene(self, pid: str, sid: str):
        return next(s for s in self.req("GET", f"/api/studio/projects/{pid}")["scenes"] if s["id"] == sid)

    def wait(self, pid: str, sid: str, pred, what: str, timeout: float = 4 * 3600):
        t0, last = time.time(), ""
        while time.time() - t0 < timeout:
            s = self.scene(pid, sid)
            status = " ".join(f"{c['kind'][0]}{c['idx']}:{c['status']}" for c in s["clips"])
            if status != last:
                print(f"  [{time.strftime('%H:%M:%S')}] {what}: {status}", flush=True)
                last = status
            if any(t["status"] == "error" for c in s["clips"] for t in c["takes"]):
                errs = [t["error"] for c in s["clips"] for t in c["takes"] if t["status"] == "error"]
                raise SystemExit(f"{what}: take failed: {errs}")
            if pred(s):
                return s
            time.sleep(10)
        raise SystemExit(f"timed out: {what}")

    def download(self, url: str, dst: Path) -> Path:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with self.c.stream("GET", url) as r:
            r.raise_for_status()
            with open(dst, "wb") as fh:
                for chunk in r.iter_bytes():
                    fh.write(chunk)
        return dst


def all_done(s):
    return s["clips"] and all(c["status"] == "done" for c in s["clips"])


def frame(video: Path, at: float, dst: Path) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.3f}", "-i", str(video), "-frames:v", "1", str(dst)],
                   check=True)
    return dst


def scene_cuts(video: Path, threshold: float = 8.0) -> list[float]:
    p = subprocess.run(["ffmpeg", "-v", "info", "-i", str(video), "-vf",
                        f"scdet=threshold={threshold},metadata=mode=print", "-an", "-f", "null", "-"],
                       capture_output=True, text=True)
    return [round(float(t), 3) for t in re.findall(r"lavfi\.scd\.time=([0-9.]+)", p.stderr)]


def frame_diff(video: Path, at: float) -> float:
    from PIL import Image, ImageChops, ImageStat

    a = frame(video, max(0.0, at - 1 / 24), OUT / "fd_a.png")
    b = frame(video, at + 1 / 24, OUT / "fd_b.png")
    with Image.open(a) as ia, Image.open(b) as ib:
        stat = ImageStat.Stat(ImageChops.difference(ia.convert("RGB"), ib.convert("RGB")))
    return round(sum(stat.mean) / 3, 2)


def stitch(st: Studio, pid: str, sid: str, name: str) -> tuple[dict, Path]:
    st.req("POST", f"/api/studio/scenes/{sid}/stitch", json={"resolution": "draft"})
    s = st.wait(pid, sid, lambda s: (s["cuts"].get("draft") or {}).get("status") in ("done", "error"), "stitch", 900)
    cut = s["cuts"]["draft"]
    if cut["status"] != "done":
        raise SystemExit(f"stitch failed: {cut['error']}")
    return s, st.download(cut["url"], OUT / f"{name}.mp4")


# ---------------------------------------------------------------- phases

REF_PROMPTS = {
    "maya": ("A studio portrait of a young woman with short black hair and a red wool coat standing still, "
             "facing the camera, neutral grey seamless backdrop, soft even key light, sharp focus.", "character"),
    "can": ("A product shot of a single brushed aluminium soda can with a teal wave band, standing upright on a "
            "grey studio sweep, soft reflections, centred, sharp focus.", "product"),
    "roof": ("An empty concrete rooftop at night with a low railing, wet surface reflecting a glowing city skyline, "
             "blue hour light, wide establishing view.", "location"),
}


def phase_refs(st: Studio, report: dict) -> dict:
    """Reference images made by H3 itself: text-only turbo clips, middle frame kept."""
    b = st.req("POST", "/api/studio/projects", json={"name": "GPU test: references"})
    pid = b["project"]["id"]
    st.req("PATCH", f"/api/studio/projects/{pid}", json={
        "config": {"takes": 1, "sampling": {"turbo": True}, "output": {"aspect": "1:1"}},
        "look": {"tempo": "single", "director": "none"}, "audio": {"music": "none"}})
    scenes = {}
    for name, (prompt, _) in REF_PROMPTS.items():
        s = st.req("POST", f"/api/studio/projects/{pid}/scenes", json={"title": name, "prompt": prompt, "durationS": 5.0})
        st.req("POST", f"/api/studio/scenes/{s['id']}/plan", json={"method": "heuristic"})
        scenes[name] = st.req("POST", f"/api/studio/scenes/{s['id']}/render", json={})
    assets = {}
    for name, s in scenes.items():
        s = st.wait(pid, s["id"], all_done, f"ref {name}")
        take = next(t for t in s["clips"][0]["takes"] if t["status"] == "done")
        video = st.download(take["video_url"], OUT / f"ref_{name}.mp4")
        img = frame(video, 2.5, OUT / f"ref_{name}.png")
        assets[name] = st.req("POST", "/api/assets", files={"file": (f"{name}.png", img.read_bytes())},
                              data={"name": f"gputest-{name}"})["id"]
    report["refs"] = {"project": pid, "assets": assets}
    return assets


def voice_asset(st: Studio) -> str:
    wav = OUT / "voice.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=180:duration=4",
                    "-af", "volume=0.3", "-ar", "48000", str(wav)], check=True)
    return st.req("POST", "/api/assets", files={"file": ("voice.wav", wav.read_bytes())},
                  data={"name": "gputest-voice"})["id"]


def cast_project(st: Studio, name: str, assets: dict) -> str:
    b = st.req("POST", "/api/studio/projects", json={"name": name})
    pid = b["project"]["id"]
    st.req("PATCH", f"/api/studio/projects/{pid}", json={"config": {"takes": 1}, "look": {"lens": "anamorphic"}})
    st.req("POST", f"/api/studio/projects/{pid}/subjects", json={
        "handle": "maya", "kind": "character", "descriptor": "a young woman",
        "details": "short black hair, a red wool coat", "assets": [assets["maya"]]})
    st.req("POST", f"/api/studio/projects/{pid}/subjects", json={
        "handle": "can", "kind": "product", "descriptor": "a silver soda can",
        "details": "brushed aluminium, a teal wave band", "assets": [assets["can"]]})
    st.req("POST", f"/api/studio/projects/{pid}/subjects", json={
        "handle": "roof", "kind": "location", "descriptor": "a city rooftop at night", "details": "wet concrete, a low railing",
        "assets": [assets["roof"]]})
    return pid


def phase_m1(st: Studio, report: dict, assets: dict) -> None:
    """25 s scene: LLM plan, 2-3 clips per policy, render under auto, prequel + sequel, stitch, cut check."""
    pid = cast_project(st, "GPU test: M1 + extensions", assets)
    s = st.req("POST", f"/api/studio/projects/{pid}/scenes", json={
        "title": "Rooftop toast", "durationS": 25,
        "prompt": ("On @roof at night, @maya walks to the railing in the rain and looks out over the city. "
                   "She pulls @can from her coat, cracks it open and raises it toward the skyline. "
                   "Close on @can as rain beads run down its side under the neon glow. "
                   "@maya smiles and takes a sip as the rain starts to ease.")})
    sid = s["id"]
    s = st.req("POST", f"/api/studio/scenes/{sid}/plan", json={"method": "llm"})
    shots = [(sh["startS"], sh["framing"], sh["movement"], sh["action"][:70]) for sh in s["shots"]]
    print("  LLM plan:", len(shots), "shots", s["plan"]["tempo"], s["plan"]["resolvedLook"])
    policies = {}
    for policy in ("fixed", "max", "auto"):
        st.req("PATCH", f"/api/studio/scenes/{sid}", json={"configOverrides": {"clip": {"policy": policy}}})
        s = st.req("POST", f"/api/studio/scenes/{sid}/compile", json={})
        policies[policy] = [(c["startS"], c["endS"], c["renderFrames"]) for c in s["clips"]]
    s = st.req("POST", f"/api/studio/scenes/{sid}/render", json={})
    s = st.wait(pid, sid, all_done, "M1 clips")
    first, last = s["clips"][0], s["clips"][-1]
    st.req("POST", f"/api/studio/takes/{first['selectedTake']}/prequel",
           json={"prompt": "@maya climbs the last metal steps onto @roof, rain on her coat.", "seconds": 5})
    st.req("POST", f"/api/studio/takes/{last['selectedTake']}/sequel",
           json={"prompt": "@maya lowers @can and turns to walk away along the railing.", "seconds": 6})
    s = st.wait(pid, sid, all_done, "M1 extensions")
    s, cut = stitch(st, pid, sid, "m1_cut")
    detected = scene_cuts(cut)
    pre = next(c for c in s["clips"] if c["kind"] == "prequel")
    offset = (pre["keepEnd"] - pre["keepStart"]) / 24
    planned = [round(sh["startS"] + offset, 3) for sh in s["shots"][1:]]
    matched = [p for p in planned if any(abs(p - d) <= 0.25 for d in detected)]
    seams = [{"atS": x["atS"], "kind": x["kind"], "diff": frame_diff(cut, x["atS"])} for x in s["cuts"]["draft"]["seams"]]
    for c in s["clips"]:
        t = next(t for t in c["takes"] if t["id"] == c["selectedTake"])
        frame(st.download(t["video_url"], OUT / f"m1_{c['kind']}_{c['idx']}.mp4"), 1.0, OUT / f"m1_{c['kind']}_{c['idx']}.png")
    report["m1"] = {"project": pid, "shots": shots, "policies": policies, "clips": len(s["clips"]),
                    "cut": str(cut), "duration_s": s["cuts"]["draft"]["duration_s"], "planned_cuts": planned,
                    "detected_cuts": detected, "planned_cuts_detected": f"{len(matched)}/{len(planned)}",
                    "seams": seams, "router_logs": [c["routerLog"] for c in s["clips"]],
                    "elapsed": [t["elapsed_s"] for c in s["clips"] for t in c["takes"]]}


def phase_seam(st: Studio, report: dict, assets: dict) -> None:
    """One continuous 20 s shot split by an in-shot seam (AddGuide on the previous take's tail)."""
    pid = cast_project(st, "GPU test: in-shot seam", assets)
    st.req("PATCH", f"/api/studio/projects/{pid}", json={"look": {"tempo": "single"}})
    s = st.req("POST", f"/api/studio/projects/{pid}/scenes", json={
        "title": "Long walk", "durationS": 20,
        "prompt": "@maya walks slowly along the railing of @roof in the rain, the city glittering beside her."})
    sid = s["id"]
    st.req("PATCH", f"/api/studio/scenes/{sid}", json={"configOverrides": {"clip": {"seams": "allow-in-shot"}}})
    s = st.req("POST", f"/api/studio/scenes/{sid}/plan", json={"method": "heuristic"})
    s = st.req("POST", f"/api/studio/scenes/{sid}/compile", json={})
    in_shot = [c for c in s["clips"] if c["startsInShot"]]
    assert in_shot and in_shot[0]["guides"], [(c["startsInShot"], c["guides"]) for c in s["clips"]]
    s = st.req("POST", f"/api/studio/scenes/{sid}/render", json={})
    s = st.wait(pid, sid, all_done, "seam clips")
    s, cut = stitch(st, pid, sid, "seam_cut")
    seams = [{"atS": x["atS"], "kind": x["kind"], "diff": frame_diff(cut, x["atS"])} for x in s["cuts"]["draft"]["seams"]]
    # Reference: frame difference between consecutive frames well inside a clip.
    baseline = frame_diff(cut, 3.0)
    for x in s["cuts"]["draft"]["seams"]:
        frame(cut, x["atS"] - 0.3, OUT / "seam_before.png")
        frame(cut, x["atS"] + 0.3, OUT / "seam_after.png")
    report["seam"] = {"project": pid, "clips": [(c["startS"], c["endS"], c["renderFrames"], c["leadFrames"])
                                                 for c in s["clips"]],
                      "seams": seams, "baseline_diff": baseline, "cut": str(cut)}


def phase_continuous(st: Studio, report: dict, assets: dict) -> None:
    """Continuity 'One take': an LLM-planned 20 s text-only scene of beats joined by camera moves, two
    clips with clip 2 anchored on clip 1's tail. Expect no cuts inside the clips and a seam no rougher
    than ordinary motion."""
    b = st.req("POST", "/api/studio/projects", json={"name": "GPU test: one take"})
    pid = b["project"]["id"]
    st.req("PATCH", f"/api/studio/projects/{pid}", json={"config": {"takes": 1, "sampling": {"quality": "standard"}}})
    st.req("POST", f"/api/studio/projects/{pid}/subjects", json={
        "handle": "ava", "kind": "character", "descriptor": "a young woman", "details": "curly red hair, a yellow raincoat"})
    s = st.req("POST", f"/api/studio/projects/{pid}/scenes", json={
        "title": "Boardwalk", "durationS": 20,
        "prompt": "@ava walks along a sunlit seaside boardwalk holding a paper coffee cup. She stops at the railing "
                  "and looks out at the waves. She takes a slow sip, turns toward the camera and smiles, then "
                  "starts walking again."})
    sid = s["id"]
    st.req("PATCH", f"/api/studio/scenes/{sid}", json={"configOverrides": {"clip": {"continuity": "continuous"}}})
    s = st.req("POST", f"/api/studio/scenes/{sid}/plan", json={"method": "llm", "force": True})
    clips = s["clips"]
    assert len(clips) >= 2 and all(c["guides"] for c in clips[1:]), [(c["startS"], c["guides"]) for c in clips]
    assert all("[Shot 2]" not in c["brief"] for c in clips), "a continuous clip has a cut"
    s = st.req("POST", f"/api/studio/scenes/{sid}/render", json={})
    s = st.wait(pid, sid, all_done, "one-take clips")
    s, cut = stitch(st, pid, sid, "one_take")
    seams = [x["atS"] for x in s["cuts"]["draft"]["seams"]]
    inner = [t for c in s["clips"] for t in (c["startS"] + 2.0, c["startS"] + (c["endS"] - c["startS"]) / 2)]
    baseline = [frame_diff(cut, t) for t in inner]
    for i, at in enumerate(seams):
        for dt in (-0.5, -0.04, 0.04, 0.5):
            frame(cut, at + dt, OUT / f"onetake_seam{i}_{dt:+.2f}.png")
    raw = []
    for c in s["clips"]:
        take = next(t for t in c["takes"] if t["id"] == c["selectedTake"])
        raw.append(st.download(take["video_url"], OUT / f"onetake_clip{c['idx']}.mp4"))
    report["continuous"] = {
        "project": pid, "scene": sid,
        "shots": [(x["startS"], x["framing"], x["movement"], x["action"][:120]) for x in s["shots"]],
        "clips": [(c["startS"], c["endS"], c["renderFrames"], c["leadFrames"], c["keepStart"], c["keepEnd"], c["steps"])
                  for c in s["clips"]],
        "seams": [{"atS": at, "diff": frame_diff(cut, at)} for at in seams],
        "baseline_diffs": baseline,
        "cuts_detected": scene_cuts(cut),
        "cuts_inside_clips": [scene_cuts(p) for p in raw],
        "cut": str(cut),
    }
    print(json.dumps(report["continuous"], indent=1), flush=True)


def phase_m2(st: Studio, report: dict, assets: dict) -> None:
    """The same character and product across three short scenes."""
    pid = cast_project(st, "GPU test: M2 consistency", assets)
    prompts = [("Morning", "@maya leans on the railing of @roof at dawn holding @can, steam rising from the city."),
               ("Noon", "@maya sits on the edge of @roof in bright sun and sets @can down beside her."),
               ("Dusk", "@maya raises @can toward the orange sky on @roof as the city lights flicker on.")]
    sids = []
    for title, prompt in prompts:
        s = st.req("POST", f"/api/studio/projects/{pid}/scenes", json={"title": title, "prompt": prompt, "durationS": 6})
        st.req("POST", f"/api/studio/scenes/{s['id']}/plan", json={"method": "llm"})
        st.req("POST", f"/api/studio/scenes/{s['id']}/render", json={})
        sids.append(s["id"])
    logs, frames = [], []
    for i, sid in enumerate(sids):
        s = st.wait(pid, sid, all_done, f"M2 scene {i + 1}")
        for c in s["clips"]:
            logs.append(c["routerLog"])
            assert any(r["subject"] == "maya" for r in c["refs"]) and any(r["subject"] == "can" for r in c["refs"]), c["refs"]
            t = next(t for t in c["takes"] if t["id"] == c["selectedTake"])
            v = st.download(t["video_url"], OUT / f"m2_{i}.mp4")
            frames.append(str(frame(v, 3.0, OUT / f"m2_{i}.png")))
    report["m2"] = {"project": pid, "router_logs": logs, "frames": frames}


def phase_prequel(st: Studio, report: dict, assets: dict) -> None:
    """Re-render M1's prequel with the arrival-aware brief and measure the join."""
    pid = report["m1"]["project"]
    s = next(iter(st.req("GET", f"/api/studio/projects/{pid}")["scenes"]))
    sid = s["id"]
    for c in s["clips"]:
        if c["kind"] == "prequel":
            st.req("DELETE", f"/api/studio/clips/{c['id']}")
    s = st.scene(pid, sid)
    first = s["clips"][0]
    st.req("POST", f"/api/studio/takes/{first['selectedTake']}/prequel",
           json={"prompt": "@maya climbs the last metal steps onto @roof, rain on her coat.", "seconds": 5})
    s = st.wait(pid, sid, all_done, "prequel v2")
    s, cut = stitch(st, pid, sid, "m1_cut_v2")
    pre = next(c for c in s["clips"] if c["kind"] == "prequel")
    seam = s["cuts"]["draft"]["seams"][0]
    at = seam["atS"]
    frame(cut, max(0.0, at - 0.4), OUT / "pre2_before.png")
    frame(cut, at + 0.4, OUT / "pre2_after.png")
    report["prequel_v2"] = {"seam": seam, "diff": frame_diff(cut, at), "baseline": frame_diff(cut, at / 2),
                            "detected_cuts": scene_cuts(cut), "brief_tail": pre["brief"].split("[Shot 1]")[-1][:400]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8002")
    ap.add_argument("--phase", default="refs,m1,seam,m2")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    st = Studio(args.base)
    report = json.loads(REPORT.read_text()) if REPORT.exists() else {}
    phases = args.phase.split(",")
    assets = report.get("refs", {}).get("assets")
    if "refs" in phases or (not assets and phases != ["continuous"]):
        assets = phase_refs(st, report)
        REPORT.write_text(json.dumps(report, indent=1))
    for name, fn in (("m1", phase_m1), ("seam", phase_seam), ("m2", phase_m2), ("prequel", phase_prequel),
                     ("continuous", phase_continuous)):
        if name in phases:
            print(f"== {name}", flush=True)
            fn(st, report, assets)
            REPORT.write_text(json.dumps(report, indent=1))
    print("GPU SUITE OK")


if __name__ == "__main__":
    sys.exit(main())
