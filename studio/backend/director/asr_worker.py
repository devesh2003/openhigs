"""Speech-to-text for Director evaluations (faster-whisper on CPU, so it never competes with the GPU).
Runs in DIRECTOR_ASR_PYTHON (default /home/ubuntu/openhigs/asr-venv/bin/python):

    python asr_worker.py <video> <start_s> <end_s>   ->   {"segments": [{"start", "end", "text"}], "text"}
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
from faster_whisper import WhisperModel

MODEL = os.environ.get("DIRECTOR_ASR_MODEL", "small.en")


def main() -> None:
    video, start, end = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", video, "-vn",
                          "-f", "s16le", "-ac", "1", "-ar", "16000", "-"], capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    if audio.size == 0:
        json.dump({"segments": [], "text": "", "audio": False}, sys.stdout)
        return
    model = WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=8)
    segs, _ = model.transcribe(audio, vad_filter=True, beam_size=5)
    rows = [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()} for s in segs]
    json.dump({"segments": rows, "text": " ".join(r["text"] for r in rows), "audio": True}, sys.stdout)


if __name__ == "__main__":
    main()
