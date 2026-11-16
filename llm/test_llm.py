"""Acceptance tests for the vLLM endpoint: text, image, 60k needle, >64k rejection. Usage: python test_llm.py [base_url]"""

import base64
import json
import random
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = dict(
    l.strip().split("=", 1) for l in (ROOT / ".env").read_text().splitlines()
    if "=" in l and not l.lstrip().startswith("#")
)
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000/v1"
KEY, MODEL = ENV["LLM_API_KEY"], ENV["LLM_MODEL"]


def chat(messages, max_tokens=200):
    body = {"model": MODEL, "messages": messages, "max_tokens": max_tokens, "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(f"{BASE}/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            d = json.load(r)
        return d["choices"][0]["message"]["content"], d["usage"], time.time() - t0
    except urllib.error.HTTPError as e:
        return None, e.read().decode()[:300], time.time() - t0


def main():
    out, usage, dt = chat([{"role": "user", "content": "In one sentence, what is a dolly zoom?"}])
    print(f"[text] {dt:.1f}s {usage} -> {out!r}")

    ref = Path("/tmp/openhigs_ref.png")
    if not ref.exists():
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=0x1a1a1a:s=1024x1024,drawbox=x=380:y=200:w=264:h=640:color=0xd4af37:t=fill,"
                        "drawtext=text='AURA':fontcolor=black:fontsize=60:x=430:y=480",
                        "-frames:v", "1", str(ref)], check=True)
    img = base64.b64encode(ref.read_bytes()).decode()
    out, usage, dt = chat([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}},
        {"type": "text", "text": "What word is written on the object, and what color is the object?"}]}])
    print(f"[image] {dt:.1f}s {usage} -> {out!r}")

    random.seed(0)
    words = "camera light lens frame shot motion color sound scene cut grade focus orbit macro".split()
    filler = lambda n: " ".join(random.choice(words) for _ in range(n))
    needle = "The secret product code is ZEBRA-4417."
    doc = filler(30000) + " " + needle + " " + filler(30000)
    out, usage, dt = chat([{"role": "user", "content": doc + "\n\nWhat is the secret product code? Answer with the code only."}], 20)
    print(f"[60k needle] {dt:.1f}s {usage} -> {out!r} {'PASS' if out and 'ZEBRA-4417' in out else 'FAIL'}")

    doc = filler(70000)
    out, err, dt = chat([{"role": "user", "content": doc + "\nSummarize."}], 20)
    print(f"[>64k reject] {dt:.1f}s -> {'PASS (rejected)' if out is None else 'FAIL (accepted)'} {str(err)[:200]}")


if __name__ == "__main__":
    main()
