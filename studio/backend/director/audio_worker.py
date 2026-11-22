"""Deterministic local audio analyzer & visual timeline renderer for Director QA.

Runs in director-venv (numpy + cv2 + PIL) — zero external API or flash-model dependencies:

    python audio_worker.py < job.json > result.json

job: {
  "video": "/path/to/clip.mp4",
  "start": 0.0,
  "end": 12.0,
  "cutTimes": [2.5, 5.0, 8.5],          # optional shot cut timestamps (seconds into window)
  "segments": [{"start": 0.2, "end": 3.1, "text": "..."}],  # optional faster-whisper segments
  "outImage": "/path/to/audio_timeline.png"                  # optional visual plot path
}
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
SR = 16000
HALLUCINATION_RE = re.compile(
    r"\b(?:thanks for watching|thank you for watching|subscribe to my channel|like and subscribe|see you in the next video)\b",
    re.I,
)


def decode_pcm(video: str, start: float, end: float) -> np.ndarray | None:
    dur = max(0.1, end - start)
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}",
        "-i", video, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if proc.returncode != 0 or not proc.stdout:
        return None
    raw = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    return raw if raw.size > 0 else None


def _db(rms: float) -> float:
    return round(20.0 * math.log10(max(rms, 1e-6)), 1)


def analyze(job: dict[str, Any]) -> dict[str, Any]:
    video = job["video"]
    start = float(job.get("start") or 0.0)
    end = float(job.get("end") or 0.0)
    cut_times = [float(t) for t in (job.get("cutTimes") or []) if 0.2 < float(t) < max(0.0, end - start) - 0.2]
    segments = job.get("segments") or []

    pcm = decode_pcm(video, start, end)
    if pcm is None or pcm.size < SR // 10:
        return {"hasAudio": False, "silent": True, "warnings": ["No readable audio track found in take."]}

    dur = pcm.size / SR
    rms_all = float(np.sqrt(np.mean(pcm * pcm)))
    peak_all = float(np.max(np.abs(pcm)))
    clipping = float(np.mean(np.abs(pcm) >= 0.985))
    mean_db = _db(rms_all)
    peak_db = _db(peak_all)
    silent = mean_db < -48.0

    # Short-time energy + spectral flux onset detection (20 ms hop, 40 ms window)
    hop = int(0.02 * SR)  # 320 samples (50 Hz)
    win = int(0.04 * SR)  # 640 samples
    n_frames = max(1, (pcm.size - win) // hop + 1)
    hann = np.hanning(win).astype(np.float32)
    rms_curve = np.zeros(n_frames, dtype=np.float32)
    flux = np.zeros(n_frames, dtype=np.float32)
    prev_mag: np.ndarray | None = None
    for i in range(n_frames):
        seg = pcm[i * hop: i * hop + win]
        if seg.size < win:
            seg = np.pad(seg, (0, win - seg.size))
        rms_curve[i] = float(np.sqrt(np.mean(seg * seg)))
        mag = np.abs(np.fft.rfft(seg * hann))
        if prev_mag is not None:
            diff = mag - prev_mag
            flux[i] = float(np.sum(diff[diff > 0]))
        prev_mag = mag

    # Local adaptive peak picking for percussive / foley onsets
    f_med = float(np.median(flux))
    f_std = float(np.std(flux))
    thresh = f_med + max(1.6 * f_std, 1e-4)
    onset_times: list[float] = []
    min_gap = 7  # >= 140ms between distinct onsets
    last_idx = -min_gap
    for i in range(1, n_frames - 1):
        if flux[i] > thresh and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1] and (i - last_idx) >= min_gap:
            onset_times.append(round(i * hop / SR, 2))
            last_idx = i

    # High-frequency transient ratio (proxy for crisp foley/crunch vs dull rumble)
    spec_all = np.abs(np.fft.rfft(pcm[:min(pcm.size, SR * 30)]))
    freqs = np.fft.rfftfreq(min(pcm.size, SR * 30), d=1.0 / SR)
    hi_energy = float(np.sum(spec_all[(freqs >= 2000) & (freqs <= 7500)] ** 2))
    lo_energy = float(np.sum(spec_all[(freqs >= 60) & (freqs < 2000)] ** 2)) + 1e-9
    crispness = round(10.0 * math.log10((hi_energy + 1e-9) / lo_energy), 1)

    # Dead-silence dropout windows (> 0.6s below -46 dB)
    quiet_mask = rms_curve < 0.005  # ~ -46 dB
    dropouts: list[list[float]] = []
    run_start: int | None = None
    for i, q in enumerate(quiet_mask):
        if q and run_start is None:
            run_start = i
        elif not q and run_start is not None:
            if (i - run_start) * hop / SR >= 0.6:
                dropouts.append([round(run_start * hop / SR, 2), round(i * hop / SR, 2)])
            run_start = None
    if run_start is not None and (n_frames - run_start) * hop / SR >= 0.6:
        dropouts.append([round(run_start * hop / SR, 2), round(dur, 2)])

    # Speech timing, speech-vs-music balance, and hallucination checks
    speech_mask = np.zeros(n_frames, dtype=bool)
    hallucinations: list[str] = []
    speech_end = 0.0
    for s in segments:
        st, en = float(s.get("start") or 0.0), float(s.get("end") or 0.0)
        txt = str(s.get("text") or "").strip()
        if HALLUCINATION_RE.search(txt):
            hallucinations.append(txt)
        if en > st:
            speech_end = max(speech_end, en)
            i0 = max(0, int(st * SR / hop))
            i1 = min(n_frames, int(math.ceil(en * SR / hop)))
            speech_mask[i0:i1] = True

    speech_db = _db(float(np.mean(rms_curve[speech_mask]))) if np.any(speech_mask) else None
    bg_mask = (~speech_mask) & (~quiet_mask)
    bg_db = _db(float(np.mean(rms_curve[bg_mask]))) if np.any(bg_mask) else None
    snr_db = round(speech_db - bg_db, 1) if (speech_db is not None and bg_db is not None) else None
    tail_quiet_s = round(max(0.0, dur - speech_end), 2) if speech_end > 0 else round(dur, 2)

    # Cut-to-onset alignment (how tightly audio beats/foley land near visual cuts)
    cut_sync = []
    for ct in cut_times:
        if onset_times:
            nearest = min(onset_times, key=lambda o: abs(o - ct))
            delta_ms = round((nearest - ct) * 1000)
            cut_sync.append({"cutS": round(ct, 2), "nearestOnsetS": nearest, "deltaMs": delta_ms,
                             "tight": abs(delta_ms) <= 180})
        else:
            cut_sync.append({"cutS": round(ct, 2), "nearestOnsetS": None, "deltaMs": None, "tight": False})

    # Actionable warnings
    warnings: list[str] = []
    if silent:
        warnings.append("Audio track is effectively silent (mean loudness < -48 dB).")
    if clipping > 0.01:
        warnings.append(f"Audio clipping detected on {clipping * 100:.1f}% of samples (peak {peak_db} dB).")
    if hallucinations:
        warnings.append(f"Unwanted hallucinated speech detected: {hallucinations}")
    if speech_end > 0 and tail_quiet_s < 1.2:
        warnings.append(f"Speech runs until {speech_end:.2f}s of {dur:.2f}s (only {tail_quiet_s:.2f}s quiet tail — risk of cutoff).")
    if snr_db is not None and snr_db < 1.0:
        warnings.append(f"Background music/noise ({bg_db} dB) is nearly as loud as speech ({speech_db} dB, SNR {snr_db} dB).")

    out_image = job.get("outImage")
    if out_image:
        render_timeline(Path(out_image), pcm, dur, rms_curve, flux, onset_times, cut_times, segments,
                        mean_db, peak_db, snr_db, tail_quiet_s)

    return {
        "hasAudio": True,
        "durationS": round(dur, 2),
        "meanDb": mean_db,
        "peakDb": peak_db,
        "silent": silent,
        "clippingShare": round(clipping, 4),
        "crispnessDb": crispness,
        "onsetCount": len(onset_times),
        "onsetDensityPerSec": round(len(onset_times) / max(dur, 0.1), 2),
        "onsetTimes": onset_times[:40],
        "cutSync": cut_sync,
        "quietWindows": dropouts,
        "speechEndS": round(speech_end, 2) if speech_end > 0 else None,
        "tailQuietS": tail_quiet_s,
        "speechDb": speech_db,
        "nonSpeechDb": bg_db,
        "speechToMusicDb": snr_db,
        "hallucinations": hallucinations,
        "warnings": warnings,
        "timelineImage": str(out_image) if out_image else None,
    }


def render_timeline(
    dst: Path,
    pcm: np.ndarray,
    dur: float,
    rms_curve: np.ndarray,
    flux: np.ndarray,
    onset_times: list[float],
    cut_times: list[float],
    segments: list[dict[str, Any]],
    mean_db: float,
    peak_db: float,
    snr_db: float | None,
    tail_quiet_s: float,
) -> None:
    W, H = 960, 320
    img = np.full((H, W, 3), (18, 16, 15), dtype=np.uint8)
    pad_l, pad_r = 44, 18
    plot_w = W - pad_l - pad_r

    def x_at(t: float) -> int:
        return pad_l + int(round(max(0.0, min(1.0, t / max(dur, 0.1))) * plot_w))

    # Header bar
    hdr = f"AUDIO TIMELINE ({dur:.2f}s) | mean {mean_db} dB | peak {peak_db} dB | onsets {len(onset_times)} | tail quiet {tail_quiet_s:.2f}s"
    if snr_db is not None:
        hdr += f" | speech/bg {snr_db:+.1f} dB"
    cv2.putText(img, hdr, (12, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (235, 225, 210), 1, cv2.LINE_AA)

    # Time grid lines every 1s
    step_s = 1 if dur <= 16 else 2
    for t in range(0, int(math.ceil(dur)) + 1, step_s):
        x = x_at(float(t))
        cv2.line(img, (x, 34), (x, H - 24), (42, 38, 35), 1)
        cv2.putText(img, f"{t}s", (x - 8, H - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (150, 142, 134), 1, cv2.LINE_AA)

    # Band 1: Waveform (y=38..148)
    y_mid = 93
    cv2.putText(img, "WAVE", (4, 96), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (160, 150, 140), 1, cv2.LINE_AA)
    bins = plot_w
    chunk = max(1, pcm.size // bins)
    for bx in range(bins):
        s0 = bx * chunk
        seg = pcm[s0: s0 + chunk]
        if seg.size == 0:
            continue
        mn, mx = float(seg.min()), float(seg.max())
        y0 = y_mid - int(mx * 50)
        y1 = y_mid - int(mn * 50)
        cv2.line(img, (pad_l + bx, y0), (pad_l + bx, y1), (195, 165, 115), 1)

    # Band 2: Onset / Beat & Foley Flux (y=158..226)
    cv2.putText(img, "BEAT", (4, 196), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (160, 150, 140), 1, cv2.LINE_AA)
    f_max = float(np.max(flux)) + 1e-6
    for i in range(flux.size):
        x = x_at(i * 0.02)
        h_bar = int((flux[i] / f_max) * 60)
        cv2.line(img, (x, 224), (x, 224 - h_bar), (90, 145, 220), 1)
    for ot in onset_times:
        x = x_at(ot)
        cv2.circle(img, (x, 164), 3, (110, 210, 255), -1)

    # Band 3: Speech / Dialogue intervals (y=236..292)
    cv2.putText(img, "VOX", (6, 268), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (160, 150, 140), 1, cv2.LINE_AA)
    for seg in segments:
        st, en = float(seg.get("start") or 0.0), float(seg.get("end") or 0.0)
        txt = str(seg.get("text") or "").strip()
        x0, x1 = x_at(st), max(x_at(en), x_at(st) + 4)
        cv2.rectangle(img, (x0, 240), (x1, 286), (45, 110, 68), -1)
        cv2.rectangle(img, (x0, 240), (x1, 286), (130, 220, 150), 1)
        if txt:
            cv2.putText(img, txt[:28], (x0 + 4, 268), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (240, 250, 240), 1, cv2.LINE_AA)

    # Planned shot cut lines (cyan vertical markers)
    for ct in cut_times:
        x = x_at(ct)
        cv2.line(img, (x, 34), (x, 290), (240, 210, 70), 1)
        cv2.putText(img, f"cut {ct:.1f}s", (x + 2, 46), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (240, 210, 70), 1, cv2.LINE_AA)

    # Final 1.8s quiet-tail marker (red line)
    if dur > 2.2:
        x_tail = x_at(dur - 1.8)
        cv2.line(img, (x_tail, 234), (x_tail, 292), (90, 90, 235), 1)

    dst.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dst), img)


def main() -> None:
    job = json.load(sys.stdin)
    try:
        res = analyze(job)
    except Exception as e:
        res = {"hasAudio": None, "error": f"{e.__class__.__name__}: {e}"}
    json.dump(res, sys.stdout)


if __name__ == "__main__":
    main()
