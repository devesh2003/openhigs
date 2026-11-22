"""Pixel and identity metrics for Director evaluations. Runs in a venv with OpenCV, NumPy and
insightface (DIRECTOR_METRICS_PYTHON, default <repo>/director-venv/bin/python):

    python metrics_worker.py < job.json > metrics.json

job: {"takes": [{"id", "video", "keep_start", "keep_end", "chars": {handle: [image paths]}}],
      "pairs": [{"id", "a", "b"}]}   (a/b: the last/first frame images either side of a cut)

Per take (sampled at 4 fps inside the kept window): sharpness (Laplacian variance at a 480 px short
side), motion (mean absolute grey difference between samples), frozen share, black share, flicker
(mean change of mean brightness), hard cuts inside the clip, and per character the ArcFace similarity
of the best face to the character's reference faces. Per pair: HSV histogram correlation, grey
structure correlation at 64x64, and mean Lab colour distance.
"""
from __future__ import annotations

import json
import sys
from functools import lru_cache

import cv2
import numpy as np

FPS = 24
SAMPLE_FPS = 8
FACE_MIN = 0.5


def _short(img: np.ndarray, side: int = 480) -> np.ndarray:
    h, w = img.shape[:2]
    s = side / min(h, w)
    return cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)


def sample(video: str, start: int, end: int) -> tuple[list[np.ndarray], list[int]]:
    cap = cv2.VideoCapture(video)
    step = max(1, FPS // SAMPLE_FPS)
    out, fnums = [], []
    for f in range(start, max(start + 1, end), step):
        cap.set(cv2.CAP_PROP_POS_FRAMES, f)
        ok, img = cap.read()
        if ok:
            out.append(img)
            fnums.append(f)
    cap.release()
    return out, fnums


@lru_cache(maxsize=1)
def _faces_app():
    try:
        from insightface.app import FaceAnalysis
    except ImportError:
        return None
    app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"], allowed_modules=["detection", "recognition"])
    app.prepare(ctx_id=-1, det_size=(640, 640))
    return app


def faces(img: np.ndarray) -> list[np.ndarray]:
    app = _faces_app()
    if app is None:
        return []
    h, w = img.shape[:2]
    if min(h, w) < 720:
        s = 720 / min(h, w)
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_CUBIC)
    return [f.normed_embedding for f in app.get(img) if f.det_score >= FACE_MIN]


def ref_embedding(paths: list[str]) -> np.ndarray | None:
    embs = []
    for p in paths:
        img = cv2.imread(p)
        if img is None:
            continue
        fs = faces(img)
        if fs:
            embs.append(fs[0])
    if not embs:
        return None
    m = np.mean(embs, axis=0)
    return m / np.linalg.norm(m)


def take_metrics(t: dict) -> dict:
    keep_start, keep_end = int(t["keep_start"]), int(t["keep_end"])
    frames, fnums = sample(t["video"], keep_start, keep_end)
    if not frames:
        return {"error": "no frames could be read"}
    grey = [cv2.cvtColor(_short(f), cv2.COLOR_BGR2GRAY).astype(np.float32) for f in frames]
    sharp = [float(cv2.Laplacian(g, cv2.CV_32F).var()) for g in grey]
    means = [float(g.mean()) for g in grey]
    diffs = [float(np.abs(a - b).mean()) for a, b in zip(grey, grey[1:])] or [0.0]

    # Detect brief flash-frame glitches / isolated jump spikes or sudden motion-blur drops inside the clip
    med_sharp = float(np.median(sharp)) or 1.0
    med_diff = float(np.median(diffs)) or 1.0
    spike_candidates: list[tuple[float, float, str]] = []
    for i in range(1, len(frames) - 1):
        # Isolated flash/jump frame: high diff entering AND leaving, or extreme single-step jump
        d_in, d_out = diffs[i - 1], diffs[i]
        t_sec = round((fnums[i] - keep_start) / FPS, 2)
        if d_in > max(32.0, med_diff * 3.5) and d_out > max(32.0, med_diff * 3.5):
            spike_candidates.append((d_in + d_out, t_sec, "flash_jump"))
        elif sharp[i] < med_sharp * 0.25 and sharp[i - 1] > med_sharp * 0.65 and sharp[i + 1] > med_sharp * 0.65:
            spike_candidates.append((med_sharp / max(sharp[i], 1.0), t_sec, "blur_drop"))
    spike_candidates.sort(key=lambda x: x[0], reverse=True)
    spike_times: list[dict] = []
    for _, ts, kind in spike_candidates:
        if all(abs(ts - prev["t"]) >= 0.5 for prev in spike_times):
            spike_times.append({"t": ts, "kind": kind})
        if len(spike_times) >= 4:
            break

    out = {
        "samples": len(frames),
        "sharpness": round(med_sharp, 1),
        "motion": round(float(np.mean(diffs)), 2),
        "frozen": round(sum(d < 0.6 for d in diffs) / len(diffs), 3),
        "black": round(sum(m < 12 for m in means) / len(means), 3),
        "flicker": round(float(np.mean([abs(a - b) for a, b in zip(means, means[1:])] or [0.0])), 2),
        "cutsInside": sum(d > 45 for d in diffs),
        "spikes": spike_times,
    }
    chars = {}
    for handle, paths in (t.get("chars") or {}).items():
        ref = ref_embedding(paths)
        if ref is None:
            chars[handle] = {"refFace": False}
            continue
        per = []
        seen = 0
        for f in frames[::4]:
            fs = faces(f)
            if fs:
                seen += 1
                per.append(max(float(e @ ref) for e in fs))
        chars[handle] = {"refFace": True, "faceRate": round(seen / max(1, len(frames[::4])), 3),
                         "median": round(float(np.median(per)), 3) if per else None,
                         "p75": round(float(np.percentile(per, 75)), 3) if per else None,
                         "max": round(max(per), 3) if per else None}
    if chars:
        out["identity"] = chars
    return out


def pair_metrics(p: dict) -> dict:
    a, b = cv2.imread(p["a"]), cv2.imread(p["b"])
    if a is None or b is None:
        return {"error": "frame missing"}
    b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
    ha = cv2.calcHist([cv2.cvtColor(a, cv2.COLOR_BGR2HSV)], [0, 1, 2], None, [16, 8, 8], [0, 180, 0, 256, 0, 256])
    hb = cv2.calcHist([cv2.cvtColor(b, cv2.COLOR_BGR2HSV)], [0, 1, 2], None, [16, 8, 8], [0, 180, 0, 256, 0, 256])
    cv2.normalize(ha, ha)
    cv2.normalize(hb, hb)
    ga = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), (64, 64)).astype(np.float32).ravel()
    gb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), (64, 64)).astype(np.float32).ravel()
    ga, gb = ga - ga.mean(), gb - gb.mean()
    ncc = float(ga @ gb / (np.linalg.norm(ga) * np.linalg.norm(gb) + 1e-6))
    la = cv2.cvtColor(cv2.resize(a, (64, 64)), cv2.COLOR_BGR2LAB).astype(np.float32).reshape(-1, 3).mean(0)
    lb = cv2.cvtColor(cv2.resize(b, (64, 64)), cv2.COLOR_BGR2LAB).astype(np.float32).reshape(-1, 3).mean(0)
    return {"histCorr": round(float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL)), 3), "structure": round(ncc, 3),
            "colorDelta": round(float(np.linalg.norm(la - lb)), 2)}


def main() -> None:
    job = json.load(sys.stdin)
    out = {"takes": {}, "pairs": {}}
    for t in job.get("takes") or []:
        try:
            out["takes"][t["id"]] = take_metrics(t)
        except Exception as e:  # one bad take must not lose the others
            out["takes"][t["id"]] = {"error": f"{e.__class__.__name__}: {e}"}
    for p in job.get("pairs") or []:
        try:
            out["pairs"][p["id"]] = pair_metrics(p)
        except Exception as e:
            out["pairs"][p["id"]] = {"error": f"{e.__class__.__name__}: {e}"}
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
