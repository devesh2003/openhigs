"""Director QA: recreate real commercials shot for shot for OAVA, then compare them side by side.

    venv/bin/python tests/qa_ads.py --round ads1 [--only doritos,oldspice] [--parallel 2]
    venv/bin/python tests/qa_ads.py --round ads1 --report      # rebuild the comparison from results.json

Each ad is a library video (uploaded beforehand under the asset name below). Per ad: a fresh project, a
Director run with a plain-language brief ("recreate this ad for OAVA"), native-tier finals pre-approved, a
simulated user for questions, then a comparison against the original: per-shot frame pairs at the original's
shot times rated by the local vision model (does ours recreate that shot, ignoring the brand), cut timing,
speech, and the studio's own scene evaluation. Writes results.json and report.html under $QA_DIR/<round>/.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config  # noqa: E402
from app.cine.evaluate import transcribe  # noqa: E402
from app.cine.frame_routes import scene_cuts, shot_spans  # noqa: E402
from qa_director import QA  # noqa: E402

OUT_ROOT = Path(os.environ.get("QA_DIR", Path.home() / "qa" / "ads"))
PRODUCT = ("OAVA freeze-dried fruit snacks: a cream mango pouch and a burgundy strawberry pouch, product photos in the "
           "library")

ADS: list[dict[str, Any]] = [
    {"id": "doritos", "asset": "ad-doritos-goat-4-sale", "company": "PepsiCo (Frito-Lay)", "brand": "Doritos",
     "title": "Doritos \u201cGoat 4 Sale\u201d (Super Bowl XLVII)", "year": 2013, "swap": "every Doritos bag"},
    {"id": "ipad", "asset": "ad-apple-ipad-apple-pencil", "company": "Apple", "brand": "Apple iPad",
     "title": "Apple \u201ciPad + Apple Pencil\u201d", "year": 2018, "swap": "the iPad and Apple Pencil"},
    {"id": "oldspice", "asset": "ad-old-spice-car-ride", "company": "Procter & Gamble", "brand": "Old Spice",
     "title": "Old Spice \u201cMen Have Skin Too \u2013 Car Ride\u201d", "year": 2023, "swap": "every Old Spice product"},
    {"id": "coke", "asset": "ad-coca-cola-japan-first-movie", "company": "The Coca-Cola Company", "brand": "Coca-Cola",
     "title": "Coca-Cola Japan \u201cFirst time at the movies\u201d", "year": 1992, "swap": "every Coca-Cola cup and logo"},
    {"id": "mcd", "asset": "ad-mcdonalds-the-only", "company": "McDonald's", "brand": "McDonald's",
     "title": "McDonald's \u201cThe Only\u2026\u201d", "year": 1998, "swap": "every McDonald's restaurant, food and logo"},
]


def goal(ad: dict[str, Any], dur: float) -> str:
    return (f"Recreate the {ad['brand']} commercial in my library, \u201c{ad['asset']}\u201d ({dur:.0f} s), shot for shot "
            f"for our product, {PRODUCT}. Keep everything else exactly as in the original: length, every shot and "
            "its timing, framing and camera, the kind of people and their wardrobe, the settings, light and colour, "
            "text cards, the voice-over or dialogue (same lines and language, with the brand swapped), the music "
            f"style and the ending. Only swap the brand: {ad['swap']} becomes OAVA. Draft first; when the drafts "
            "match the original, render the final clips at native tier (approved).")


def budgets(dur: float) -> dict[str, float]:
    return {"gpuMinutes": round(max(75.0, dur * 2.5)), "renders": 30, "iterations": 10}


class AdQA(QA):
    lock = threading.Lock()

    def log(self, sc: dict[str, Any], msg: str) -> None:
        with self.lock:
            super().log(sc, msg)

    def req(self, method: str, path: str, **kw: Any) -> Any:
        """Rides out studio restarts (a deploy during a long round)."""
        for i in range(60):
            try:
                return super().req(method, path, **kw)
            except httpx.TransportError:
                if i == 59:
                    raise
                time.sleep(10)

    def started(self, ad_id: str, entry: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The project and run of an ad in this round (so a restarted harness adopts it)."""
        path = self.out / "runs.json"
        with self.lock:
            runs = json.loads(path.read_text()) if path.exists() else {}
            if entry is not None:
                runs[ad_id] = entry
                path.write_text(json.dumps(runs, indent=1))
            return runs.get(ad_id)

    @staticmethod
    def answer(q: dict[str, Any]) -> tuple[str, bool | None]:
        key = q.get("confirm") or ""
        if key:
            if key == "full_quality" or key.startswith(("delete_", "compile_overwrite", "takes:")):
                return "Approved.", True
            if key.startswith("master"):
                return "No need to master; the native-tier cut is enough for this comparison.", False
            return "Approved if it gets us closer to the original.", True
        if q.get("wantsUpload"):
            return ("I don't have other files: use the original ad in the library and the OAVA product photos, or "
                    "stills from your own renders."), None
        stay = "Keep recreating the original ad shot for shot; do not switch to a different concept."
        opts = q.get("options") or []
        if opts:
            keep = [o for o in opts if re.search(r"shot.for.shot|recreat|remake|match|exact|continue|keep", o, re.I)
                    and not re.search(r"instead|distinct|new concept|original OAVA|own concept|different", o, re.I)]
            pick = keep[0] if keep else opts[0]
            return f"{pick}. {stay} Use your judgement for the rest.", None
        return f"{stay} Use your judgement and match the original as closely as you can.", None

    def asset(self, name: str) -> dict[str, Any]:
        found = [a for a in self.req("GET", "/api/assets", params={"kind": "video"})["assets"] if a["name"] == name]
        if not found:
            raise RuntimeError(f"library video {name!r} not found; upload it first")
        return found[0]

    def run_ad(self, ad: dict[str, Any], cap_min: float, model: str | None) -> dict[str, Any]:
        t0 = time.time()
        a = self.asset(ad["asset"])
        dur = float(a.get("durationS") or a.get("duration_s") or 30)
        sc = {"id": ad["id"], "title": ad["title"], "goal": goal(ad, dur), "budgets": budgets(dur)}
        prev = self.started(ad["id"])
        if prev:
            pid, rid, t0 = prev["project"], prev["run"], prev["t0"]
            self.log(sc, f"adopting project {pid} run {rid}")
            if self.req("GET", f"/api/studio/director/runs/{rid}?after=1000000000")["run"]["status"] == "error":
                self.req("POST", f"/api/studio/director/runs/{rid}/message",
                         json={"text": "Continue where you left off; the goal is unchanged."})
        else:
            pid = self.req("POST", "/api/studio/projects", json={"name": f"qa-ad-{ad['id']}-{int(t0)}"})["project"]["id"]
            rid = self.req("POST", f"/api/studio/projects/{pid}/director/runs", json={
                "goal": sc["goal"], "budgets": sc["budgets"], "approvals": ["full_quality"], "model": model})["id"]
            self.started(ad["id"], {"project": pid, "run": rid, "t0": t0})
            self.log(sc, f"project {pid} run {rid} ({dur:.1f} s original, budgets {sc['budgets']})")
        answers: list[dict[str, Any]] = []
        retries = 0
        while True:
            time.sleep(20)
            run = self.req("GET", f"/api/studio/director/runs/{rid}?after=1000000000")["run"]
            if run["status"] == "needs_user" and len(answers) < 6:
                q = run.get("question") or {}
                text, approve = self.answer(q)
                answers.append({"question": q.get("question"), "confirm": q.get("confirm"), "answer": text, "approve": approve})
                self.log(sc, f"Q: {str(q.get('question'))[:160]} -> A: {text[:80]}")
                self.req("POST", f"/api/studio/director/runs/{rid}/answer", json={"answer": text, "approve": approve})
                continue
            if run["status"] == "error" and retries < 6 and time.time() - t0 < cap_min * 60:
                retries += 1
                err = (run.get("result") or {}).get("summary") or ""
                self.log(sc, f"run error ({err[:160]}); resuming in 2 min (retry {retries})")
                time.sleep(120)
                self.req("POST", f"/api/studio/director/runs/{rid}/message",
                         json={"text": "Continue where you left off; the goal is unchanged."})
                continue
            if run["status"] not in ("starting", "running", "needs_user"):
                break
            if run["status"] == "needs_user" or time.time() - t0 > cap_min * 60:
                self.log(sc, "time or question cap reached; stopping")
                run = self.req("POST", f"/api/studio/director/runs/{rid}/stop")
                break
        wall = time.time() - t0
        self.log(sc, f"run ended {run['status']} after {wall / 60:.1f} min; evaluating")
        out = {"ad": ad, "asset": a, "scenario": sc, "project": pid, "run": run, "answers": answers,
               "wallMin": round(wall / 60, 1), **self.evaluate(sc, pid, run)}
        out["compare"] = compare(self, ad, a, out)
        return out


# ---------------------------------------------------------------- comparison

def ffmpeg(*args: str) -> None:
    subprocess.run([config.FFMPEG, "-v", "error", "-y", *args], check=True)


def duration(path: Path) -> float:
    out = subprocess.run([config.FFPROBE, "-v", "error", "-show_entries",
                          "format=duration", "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return float(out.strip() or 0)


def shots(video: Path, dur: float) -> list[tuple[float, float]]:
    """Shot spans; dark or low-resolution footage needs a lower cut threshold (fewer than one cut per 8 s)."""
    spans = shot_spans(asyncio.run(scene_cuts(video, 0.3)), dur, 0.4)
    return spans if len(spans) >= dur / 8 else shot_spans(asyncio.run(scene_cuts(video, 0.15)), dur, 0.4)


def final_cut(qa: AdQA, pid: str, dst: Path) -> Path | None:
    """Our film: the scenes' draft cuts in order (concatenated when the agent made several scenes)."""
    bundle = qa.req("GET", f"/api/studio/projects/{pid}")
    cuts = [config.OUTPUTS_DIR / Path((s["cuts"].get("draft") or {}).get("url") or "").name
            for s in bundle["scenes"] if (s["cuts"].get("draft") or {}).get("status") == "done"]
    cuts = [c for c in cuts if c.is_file()]
    if not cuts:
        return None
    if len(cuts) == 1:
        shutil.copy(cuts[0], dst)
        return dst
    lst = dst.with_suffix(".txt")
    lst.write_text("".join(f"file '{c}'\n" for c in cuts))
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-crf", "20", "-c:a", "aac", str(dst))
    return dst


def frame(video: Path, t: float, dst: Path, width: int = 640) -> Path:
    ffmpeg("-ss", f"{max(0.0, t):.3f}", "-i", str(video), "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "3", str(dst))
    return dst


def _data_url(path: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()


RATE_PROMPT = (
    "Image A is a frame from an original TV commercial. Image B is the frame at the same moment of a remake made "
    "for a different product (OAVA fruit snacks), so brand, packaging and logos are SUPPOSED to differ. Rate how "
    "closely B recreates A's shot, ignoring the brand swap: framing and camera angle, subject and action, number "
    "and kind of people, wardrobe, setting, lighting and colour, on-screen text layout. Reply with JSON only: "
    '{"score": 0-10, "same": ["what matches"], "differences": ["what differs, besides the brand"]}')


def rate_pair(a: Path, b: Path) -> dict[str, Any]:
    body = {"model": config.LLM_MODEL, "temperature": 0.0, "seed": 7, "max_tokens": 500,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "Image A (original):"}, {"type": "image_url", "image_url": {"url": _data_url(a)}},
                {"type": "text", "text": "Image B (remake):"}, {"type": "image_url", "image_url": {"url": _data_url(b)}},
                {"type": "text", "text": RATE_PROMPT}]}],
            "chat_template_kwargs": {"enable_thinking": False}}
    try:
        r = httpx.post(f"{config.LLM_BASE_URL}/chat/completions", json=body, timeout=180,
                       headers={"Authorization": f"Bearer {config.LLM_API_KEY}"})
        text = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", text, re.S)
        out = json.loads(m.group(0)) if m else {"score": None, "raw": text[:300]}
        out["score"] = None if out.get("score") is None else max(0.0, min(10.0, float(out["score"])))
        return out
    except Exception as e:  # the comparison is best effort; a failed rating is reported, not fatal
        return {"score": None, "error": str(e)[:200]}


def compare(qa: AdQA, ad: dict[str, Any], asset: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    out = qa.out / "media"
    out.mkdir(parents=True, exist_ok=True)
    orig_src = next(config.UPLOADS_DIR.glob(f"{asset['id']}.*"))
    orig = out / f"{ad['id']}_original.mp4"
    shutil.copy(orig_src, orig)
    ours = final_cut(qa, result["project"], out / f"{ad['id']}_oava.mp4")
    od = duration(orig)
    spans = shots(orig, od)
    cmp: dict[str, Any] = {"original": orig.name, "originalS": round(od, 2), "originalShots": len(spans)}
    if not ours:
        return {**cmp, "error": "no finished cut"}
    ud = duration(ours)
    our_spans = shots(ours, ud)
    o_cuts, u_cuts = [s for s, _ in spans[1:]], [s for s, _ in our_spans[1:]]
    offs = [min(abs(c - u) for u in u_cuts) for c in o_cuts] if u_cuts else []
    pairs = []
    for i, (s, e) in enumerate(spans):
        t = (s + e) / 2
        fo = frame(orig, t, out / f"{ad['id']}_s{i + 1}_orig.jpg")
        fu = frame(ours, min(t, ud - 0.05), out / f"{ad['id']}_s{i + 1}_oava.jpg")
        pairs.append({"n": i + 1, "start": round(s, 2), "end": round(e, 2), "t": round(t, 2),
                      "orig": fo.name, "ours": fu.name, "rating": rate_pair(fo, fu)})
        qa.log({"id": ad["id"]}, f"shot {i + 1}/{len(spans)} score {pairs[-1]['rating'].get('score')}")
    scores = [x["rating"]["score"] for x in pairs if x["rating"].get("score") is not None]
    speech_o = asyncio.run(transcribe(orig, 0, od, any_language=True))
    speech_u = asyncio.run(transcribe(ours, 0, ud, any_language=True))
    return {**cmp, "ours": ours.name, "oursS": round(ud, 2), "oursShots": len(our_spans),
            "cutOffsetS": round(sum(offs) / len(offs), 2) if offs else None,
            "cutsWithinHalfS": round(sum(o <= 0.5 for o in offs) / len(offs), 2) if offs else None,
            "replication": round(10 * sum(scores) / len(scores), 1) if scores else None,
            "shots": pairs, "speechOriginal": speech_o, "speechOurs": speech_u}


# ---------------------------------------------------------------- report

def _speech(sp: dict[str, Any]) -> str:
    if not sp or sp.get("error"):
        return f"<i>{html.escape((sp or {}).get('error') or 'none')}</i>"
    rows = sp.get("english") or sp.get("segments") or []
    if not rows:
        return "<i>no speech</i>"
    lang = sp.get("language")
    tag = f" <span class='small'>({lang}, English translation)</span>" if sp.get("english") else ""
    return tag + "<br>".join(f"<span class='small'>{r['start']:.1f}s</span> {html.escape(r['text'])}" for r in rows)


def report(results: list[dict[str, Any]], out: Path) -> Path:
    rows, body = [], []
    for r in results:
        ad, run, c = r["ad"], r["run"], r.get("compare") or {}
        ev = max(((s.get("eval") or {}).get("scores") or {}).get("overall") or 0 for s in r["scenes"]) if r["scenes"] else None
        u = run.get("used") or {}
        rows.append(
            f"<tr><td><a href='#{ad['id']}'>{html.escape(ad['title'])}</a></td><td>{html.escape(ad['company'])}</td>"
            f"<td>{c.get('originalS')} / {c.get('oursS', '-')}</td><td>{c.get('originalShots')} / {c.get('oursShots', '-')}</td>"
            f"<td><b>{c.get('replication', '-')}</b></td><td>{c.get('cutsWithinHalfS', '-')}</td><td>{ev}</td>"
            f"<td>{run['status']}</td><td>{r['wallMin']}</td><td>{(u.get('gpuS') or 0) / 60:.0f}</td><td>{u.get('renders')}</td></tr>")
        res = run.get("result") or {}
        p = [f"<section id='{ad['id']}'><h2>{html.escape(ad['title'])} <span class='small'>{html.escape(ad['company'])}, "
             f"{ad['year']}</span></h2>",
             f"<p class='goal'><b>Brief given to the Director:</b> {html.escape(r['scenario']['goal'])}</p>"]
        if c.get("ours"):
            p.append(f"<div class='pair'><figure><figcaption>Original ({c['originalS']} s, {c['originalShots']} shots)"
                     f"</figcaption><video id='{ad['id']}_a' controls preload='metadata' src='media/{c['original']}#t=1'></video></figure>"
                     f"<figure><figcaption>Ours, OAVA ({c['oursS']} s, {c['oursShots']} shots)</figcaption>"
                     f"<video id='{ad['id']}_b' controls preload='metadata' src='media/{c['ours']}#t=1'></video></figure></div>"
                     f"<p><button onclick=\"both('{ad['id']}')\">&#9654; Play both in sync</button> "
                     f"<button onclick=\"stop('{ad['id']}')\">&#9632; Stop</button> &middot; replication <b>{c.get('replication')}</b>/100 "
                     f"&middot; cuts within 0.5 s of the original: {c.get('cutsWithinHalfS')} (mean offset {c.get('cutOffsetS')} s) "
                     f"&middot; studio evaluation {ev}</p>")
        else:
            p.append(f"<p class='bad'>No finished cut: {html.escape(c.get('error') or run['status'])}</p>")
        p.append(f"<p><b>Agent summary:</b> {html.escape(res.get('summary') or '')}</p>")
        if res.get("open_issues"):
            p.append("<p><b>Open issues (agent):</b></p><ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in res["open_issues"]) + "</ul>")
        if c.get("shots"):
            p.append("<details open><summary>Shot by shot (frame at the middle of each original shot)</summary><table class='shots'>"
                     "<tr><th>#</th><th>time</th><th>original</th><th>ours</th><th>score</th><th>notes (local vision model)</th></tr>")
            for s in c["shots"]:
                rt = s["rating"]
                notes = "".join(f"<div class='small'>&minus; {html.escape(str(d))}</div>" for d in (rt.get("differences") or [])[:4])
                notes = "".join(f"<div class='small ok'>+ {html.escape(str(d))}</div>" for d in (rt.get("same") or [])[:3]) + notes
                p.append(f"<tr><td>{s['n']}</td><td>{s['start']}-{s['end']} s</td><td><img src='media/{s['orig']}'></td>"
                         f"<td><img src='media/{s['ours']}'></td><td><b>{rt.get('score')}</b></td><td>{notes or html.escape(rt.get('error') or '')}</td></tr>")
            p.append("</table></details>")
            p.append(f"<div class='pair text'><div><b>Speech in the original</b><br>{_speech(c.get('speechOriginal'))}</div>"
                     f"<div><b>Speech in ours</b><br>{_speech(c.get('speechOurs'))}</div></div>")
        if r["answers"]:
            p.append("<details><summary>Questions the agent asked</summary><ul>" + "".join(
                f"<li>{html.escape(str(a['question']))}<br><i>{html.escape(a['answer'])}</i></li>" for a in r["answers"]) + "</ul></details>")
        reviews = run.get("reviews") or []
        if reviews:
            p.append("<details><summary>Agent reviews</summary>" + "".join(
                f"<p><b>Review {rv['iteration']}</b> {'PASS' if rv['passed'] else 'FAIL'}: {html.escape(rv['summary'])}</p><ul>"
                + "".join(f"<li>{'Pass' if ch['passed'] else 'Fail'} {html.escape(ch['name'])}: {html.escape(ch['evidence'])}</li>"
                          for ch in rv["checks"]) + "</ul>" for rv in reviews) + "</details>")
        tools = r.get("tools") or {}
        p.append(f"<details><summary>Run details (project {r['project']}, run {run['id']}, {r['wallMin']} min, "
                 f"{sum(tools.get('calls', {}).values())} tool calls)</summary><pre>{html.escape(json.dumps(tools, indent=1))}</pre></details></section>")
        body.append("\n".join(p))
    page = f"""<!doctype html><meta charset=utf-8><title>Director ad remakes: {out.name}</title>
<style>body{{font:14px system-ui;background:#0f0f10;color:#ddd;max-width:1500px;margin:auto;padding:20px}}
table{{border-collapse:collapse;margin:8px 0}}td,th{{border:1px solid #333;padding:4px 6px;vertical-align:top}}
.small{{font-size:12px;color:#aaa}}.ok{{color:#9c9}}.bad{{color:#f88}}.goal{{background:#1b1b1b;padding:8px}}
a{{color:#c6ff3d}}section{{border-top:1px solid #333;padding-top:12px;margin-top:24px}}
.pair{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}.pair video{{width:100%;background:#000}}
figure{{margin:0}}figcaption{{margin-bottom:4px;color:#aaa}}.shots img{{width:300px}}.text>div{{background:#161616;padding:8px}}
button{{background:#c6ff3d;border:0;padding:6px 12px;border-radius:4px;cursor:pointer}}</style>
<script>
function both(id){{const a=document.getElementById(id+'_a'),b=document.getElementById(id+'_b');a.currentTime=0;b.currentTime=0;
b.muted=false;a.muted=false;a.play();b.play();}}
function stop(id){{for(const k of ['_a','_b'])document.getElementById(id+k).pause();}}
</script>
<h1>Director agent: Fortune 500 ads remade for OAVA</h1>
<p>{time.strftime('%Y-%m-%d %H:%M')}. Each original is a library video; the Director got the plain-language brief shown
under each ad and worked on its own (a scripted user answered its questions). <b>Replication</b> is the mean of the local
vision model's 0-10 rating of our frame against the original's at the middle of every original shot (brand differences
ignored), times 10. <b>Cuts</b> is the share of the original's cuts that ours matches within 0.5 s. <b>Eval</b> is the
studio's own scene evaluation (0-100).</p>
<table><tr><th>ad</th><th>company</th><th>length s (orig / ours)</th><th>shots (orig / ours)</th><th>replication</th>
<th>cuts &le;0.5 s</th><th>eval</th><th>run</th><th>wall min</th><th>GPU min</th><th>renders</th></tr>{''.join(rows)}</table>
{''.join(body)}"""
    path = out / "report.html"
    path.write_text(page)
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", default=time.strftime("ads%m%d-%H%M"))
    ap.add_argument("--only", default="")
    ap.add_argument("--base", default=f"http://127.0.0.1:{config.STUDIO_PORT}")
    ap.add_argument("--cap", type=float, default=300, help="minutes per ad before stopping the run")
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--model", default=None)
    ap.add_argument("--report", action="store_true", help="only rebuild report.html from results.json")
    ap.add_argument("--recompare", action="store_true", help="redo the comparisons of finished runs, then report")
    args = ap.parse_args()
    out = OUT_ROOT / args.round
    qa = AdQA(args.base, out)
    path = out / "results.json"
    results: list[dict[str, Any]] = json.loads(path.read_text()) if path.exists() else []
    if args.report or args.recompare:
        if args.recompare:
            for r in results:
                r.update(qa.evaluate(r["scenario"], r["project"], r["run"]))
                r["compare"] = compare(qa, r["ad"], r["asset"], r)
            path.write_text(json.dumps(results, indent=1, default=str))
        print("report:", report(results, out))
        return 0
    only = set(filter(None, args.only.split(",")))
    done = {r["ad"]["id"] for r in results}
    todo = [ad for ad in ADS if (not only or ad["id"] in only) and ad["id"] not in done]
    order = {ad["id"]: i for i, ad in enumerate(ADS)}

    def one(ad: dict[str, Any]) -> None:
        try:
            r = qa.run_ad(ad, args.cap, args.model)
        except Exception as e:  # keep going with the other ads
            qa.log({"id": ad["id"]}, f"FAILED: {e.__class__.__name__}: {e}")
            return
        with qa.lock:
            results.append(r)
            results.sort(key=lambda x: order[x["ad"]["id"]])
            path.write_text(json.dumps(results, indent=1, default=str))
            try:
                report(results, out)
            except Exception as e:  # the results are saved; the report can be rebuilt with --report
                print("report failed:", e)

    with ThreadPoolExecutor(max(1, args.parallel)) as ex:
        list(ex.map(one, todo))
    print("report:", report(results, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
