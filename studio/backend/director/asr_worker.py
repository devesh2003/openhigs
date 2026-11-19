"""Speech-to-text for Director evaluations (faster-whisper on CPU, so it never competes with the GPU).
Runs in DIRECTOR_ASR_PYTHON (default <repo>/director-venv/bin/python):

    python asr_worker.py <video> <start_s> <end_s> [--any-language]
        ->   {"segments": [{"start", "end", "text"}], "text", "language"[, "english": [...]]}

--any-language uses the multilingual model (reference videos may be in any language) and, when the speech
is not English, adds an English translation of every segment.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
from faster_whisper import WhisperModel

MODEL = os.environ.get("DIRECTOR_ASR_MODEL", "small.en")
MULTI_MODEL = os.environ.get("DIRECTOR_ASR_MULTI_MODEL", "small")


def _rows(segs) -> list[dict]:
    return [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()} for s in segs]


def main() -> None:
    video, start, end = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
    multi = "--any-language" in sys.argv[4:]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", video, "-vn",
                          "-f", "s16le", "-ac", "1", "-ar", "16000", "-"], capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    if audio.size == 0:
        json.dump({"segments": [], "text": "", "audio": False}, sys.stdout)
        return
    model = WhisperModel(MULTI_MODEL if multi else MODEL, device="cpu", compute_type="int8", cpu_threads=8)
    # References are mostly music under speech, where conditioning on earlier text makes Whisper loop.
    opts = {"vad_filter": True, "beam_size": 5, **({"condition_on_previous_text": False} if multi else {})}
    segs, info = model.transcribe(audio, **opts)
    rows = _rows(segs)
    out = {"segments": rows, "text": " ".join(r["text"] for r in rows), "audio": True,
           "language": info.language if multi else "en"}
    if multi and rows and info.language != "en":
        segs, _ = model.transcribe(audio, task="translate", **opts)
        out["english"] = _rows(segs)
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
