"""Director QA: run natural-language briefs end to end against the live studio, then score the results.

    venv/bin/python tests/qa_director.py --round r1 [--only s1,s3] [--base http://127.0.0.1:8001]

Per scenario: a fresh project (or a clone), a Director run with the brief as the user would write it, a
simulated user who answers questions (keeps draft mode, declines heavier renders, approves edits to its
own scratch project), then an independent evaluation of every scene (Qwen-VL rubric, pixel and identity
metrics, narration coverage, cut continuity). Writes results.json and report.html under
$QA_DIR/<round>/ (default ~/qa/director).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, director_profile  # noqa: E402

OUT_ROOT = Path(os.environ.get("QA_DIR", Path.home() / "qa" / "director"))
BUDGETS = {"gpuMinutes": 40, "renders": 10, "iterations": 4}

SCENARIOS: list[dict[str, Any]] = [
    {"id": "s1", "title": "No references: keep a character consistent across clips",
     "goal": ("Make me a 30 second short for Reels: an old lighthouse keeper climbs the spiral stairs at dusk, lights "
              "the big lamp, then watches a fishing boat fight through the storm below. He has to look like the same "
              "man in every shot, grey beard and a yellow oilskin coat. Moody and cinematic.")},
    {"id": "s2", "title": "Image + video references: two people do the reference dance",
     "goal": ("Use Lena and Tom from my library and have them do the dance from my 6 second kitchen dance video, same "
              "moves and timing, in the same kind of bright kitchen. Keep it short, just that one dance.")},
    {"id": "s3", "title": "Narration required",
     "goal": ("I want a 25 second calm documentary-style piece about how freeze-dried strawberries are made, from "
              "picking to the crunchy finished slices, with a warm narrator explaining each step. Landscape.")},
    {"id": "s4", "title": "Plain-language commercial with product references",
     "goal": ("I need a 20 second Instagram commercial for OAVA freeze-dried mango and strawberry snacks. Premium but "
              "playful, healthy snacking vibe. Show the pouches and the fruit and end on the brand with a short tagline.")},
    {"id": "s5", "title": "Fix a mismatched cut on the commercial (continuity tools)",
     "clone": "p_5265a24fd9", "budgets": {"gpuMinutes": 30, "renders": 6, "iterations": 4},
     "goal": "Clip 1 and 2 don't match at the cut; fix it."},
]


class QA:
    def __init__(self, base: str, out: Path) -> None:
        self.c = httpx.Client(base_url=base, timeout=900)
        self.out = out
        out.mkdir(parents=True, exist_ok=True)

    def req(self, method: str, path: str, **kw: Any) -> Any:
        r = self.c.request(method, path, **kw)
        if r.status_code >= 300:
            raise RuntimeError(f"{method} {path} -> {r.status_code} {r.text[:300]}")
        return r.json()

    def log(self, sc: dict[str, Any], msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} [{sc['id']}] {msg}"
        print(line, flush=True)
        with (self.out / "qa.log").open("a") as f:
            f.write(line + "\n")

    # ------------------------------------------------------------ simulated user

    @staticmethod
    def answer(q: dict[str, Any]) -> tuple[str, bool | None]:
        key = q.get("confirm") or ""
        if key:
            if key.startswith(("delete_", "compile_overwrite")):
                return "Approved, it's a scratch project.", True
            if key.startswith("takes:") and int(key.split(":")[1] or 9) <= 2:
                return "OK, two takes is fine.", True
            return "No, stay in draft mode with one take per clip; do the best you can with drafts.", False
        if q.get("wantsUpload"):
            return ("I don't have any more files. Use what's in the library, or make references from good frames "
                    "of your own renders."), None
        opts = q.get("options") or []
        if opts:
            return f"{opts[0]}. Use your judgement for anything else; I'm not available to answer more.", None
        return "Use your best judgement; I trust your call. Keep it in draft mode.", None

    # ------------------------------------------------------------ one scenario

    def run(self, sc: dict[str, Any], cap_min: float = 100) -> dict[str, Any]:
        t0 = time.time()
        if sc.get("clone"):
            b = self.req("POST", f"/api/studio/projects/{sc['clone']}/clone", json={"name": f"qa-{sc['id']}-{int(t0)}"})
        else:
            b = self.req("POST", "/api/studio/projects", json={"name": f"qa-{sc['id']}-{int(t0)}"})
        pid = b["project"]["id"]
        run = self.req("POST", f"/api/studio/projects/{pid}/director/runs",
                       json={"goal": sc["goal"], "budgets": sc.get("budgets") or BUDGETS})
        rid = run["id"]
        self.log(sc, f"project {pid} run {rid}")
        answers: list[dict[str, Any]] = []
        while True:
            time.sleep(15)
            run = self.req("GET", f"/api/studio/director/runs/{rid}?after=1000000000")["run"]
            if run["status"] == "needs_user" and len(answers) < 5:
                q = run.get("question") or {}
                text, approve = self.answer(q)
                answers.append({"question": q.get("question"), "confirm": q.get("confirm"), "answer": text,
                                "approve": approve})
                self.log(sc, f"Q: {str(q.get('question'))[:160]} -> A: {text[:80]}")
                self.req("POST", f"/api/studio/director/runs/{rid}/answer", json={"answer": text, "approve": approve})
                continue
            if run["status"] not in ("starting", "running", "needs_user"):
                break
            if run["status"] == "needs_user" or time.time() - t0 > cap_min * 60:
                self.log(sc, "time or question cap reached; stopping")
                run = self.req("POST", f"/api/studio/director/runs/{rid}/stop")
                break
        wall = time.time() - t0
        self.log(sc, f"run ended {run['status']} after {wall / 60:.1f} min; evaluating")
        return {"scenario": sc, "project": pid, "run": run, "answers": answers, "wallMin": round(wall / 60, 1),
                **self.evaluate(sc, pid, run)}

    def evaluate(self, sc: dict[str, Any], pid: str, run: dict[str, Any]) -> dict[str, Any]:
        bundle = self.req("GET", f"/api/studio/projects/{pid}")
        scenes = []
        for s in bundle["scenes"]:
            if s["clips"] and all(c.get("selectedTake") for c in s["clips"]) and (s["cuts"].get("draft") or {}).get("status") != "done":
                try:
                    self.req("POST", f"/api/studio/scenes/{s['id']}/stitch", json={"resolution": "draft"})
                    for _ in range(60):
                        time.sleep(5)
                        s2 = next(x for x in self.req("GET", f"/api/studio/projects/{pid}")["scenes"] if x["id"] == s["id"])
                        if (s2["cuts"].get("draft") or {}).get("status") in ("done", "error"):
                            s = s2
                            break
                except RuntimeError as e:
                    self.log(sc, f"stitch failed: {e}")
            try:
                ev = self.req("POST", f"/api/studio/scenes/{s['id']}/evaluate", json={"narration": True})
            except RuntimeError as e:
                ev = {"error": str(e)}
            scenes.append({"scene": s["id"], "title": s["title"], "durationS": s["durationS"],
                           "aspect": (s.get("effective") or {}).get("config", {}).get("output", {}).get("aspect"),
                           "clips": len(s["clips"]), "shots": len(s.get("shots") or []),
                           "cut": (s["cuts"].get("draft") or {}).get("url"),
                           "subjects": [x["handle"] for x in bundle["subjects"]], "eval": ev})
            self.log(sc, f"scene {s['id']} score {(ev.get('scores') or {}).get('overall')}")
        return {"scenes": scenes, "tools": self.tool_stats(run)}

    def tool_stats(self, run: dict[str, Any]) -> dict[str, Any]:
        path = director_profile.WORKSPACES / run["project_id"] / "runs" / run["id"] / "events.jsonl"
        tools, errors, shells = Counter(), Counter(), 0
        usage = Counter()
        try:
            for line in path.read_text().splitlines():
                e = json.loads(line)
                if e.get("kind") == "tool" and e.get("status") in ("completed", "failed"):
                    tools[e["tool"]] += 1
                    if e.get("status") == "failed" or (e.get("result") or "").startswith("Error:"):
                        errors[f"{e['tool']}: {(e.get('result') or e.get('error') or '')[:120]}"] += 1
                elif e.get("kind") == "shell" and e.get("status") == "completed":
                    shells += 1
                elif e.get("kind") == "usage":
                    for k, v in (e.get("usage") or {}).items():
                        usage[k] += int(v or 0)
        except OSError:
            pass
        return {"calls": dict(tools.most_common()), "errors": dict(errors.most_common(20)), "shell": shells,
                "usage": dict(usage)}


# ---------------------------------------------------------------- report

def _img(src: str | None, dst_dir: Path) -> str:
    if not src or not Path(src).exists():
        return ""
    dst = dst_dir / Path(src).name
    if not dst.exists():
        shutil.copy(src, dst)
    return f"img/{dst.name}"


def report(results: list[dict[str, Any]], out: Path) -> None:
    img = out / "img"
    img.mkdir(exist_ok=True)
    rows, body = [], []
    for r in results:
        sc, run = r["scenario"], r["run"]
        best = max(((s.get("eval") or {}).get("scores") or {}).get("overall") or 0 for s in r["scenes"]) if r["scenes"] else 0
        rows.append(f"<tr><td>{sc['id']}</td><td>{html.escape(sc['title'])}</td><td>{run['status']}</td>"
                    f"<td>{best}</td><td>{r['wallMin']}</td><td>{run['used']['gpuS'] / 60:.1f}</td>"
                    f"<td>{run['used']['renders']}</td><td>{run['used']['iterations']}</td><td>{len(r['answers'])}</td></tr>")
        res = run.get("result") or {}
        parts = [f"<h2 id='{sc['id']}'>{sc['id']}: {html.escape(sc['title'])}</h2>",
                 f"<p class='goal'><b>Brief:</b> {html.escape(sc['goal'])}</p>",
                 f"<p><b>Status:</b> {run['status']} &middot; {r['wallMin']} min &middot; project {r['project']} &middot; run {run['id']}</p>",
                 f"<p><b>Agent summary:</b> {html.escape(res.get('summary') or '')}</p>"]
        if res.get("open_issues"):
            parts.append("<p><b>Open issues:</b></p><ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in res["open_issues"]) + "</ul>")
        if r["answers"]:
            parts.append("<details><summary>Questions the agent asked</summary><ul>" + "".join(
                f"<li>{html.escape(str(a['question']))}<br><i>{html.escape(a['answer'])}</i></li>" for a in r["answers"]) + "</ul></details>")
        for s in r["scenes"]:
            ev = s.get("eval") or {}
            sco = ev.get("scores") or {}
            parts.append(f"<h3>Scene {html.escape(s['title'])} &middot; {s['durationS']} s &middot; {s['aspect']} &middot; "
                         f"{s['shots']} shots / {s['clips']} clips &middot; overall {sco.get('overall')} "
                         f"(clips {sco.get('clips')}, cuts {sco.get('cuts')})</h3>")
            parts.append(f"<p>Subjects: {', '.join('@' + h for h in s['subjects']) or 'none'}</p>")
            if s.get("cut"):
                src = config.OUTPUTS_DIR / Path(s["cut"]).name
                if src.exists():
                    shutil.copy(src, img / src.name)
                    parts.append(f"<video controls width='420' src='img/{src.name}'></video>")
            parts.append("<table><tr><th>clip</th><th>overall</th><th>adh</th><th>cons</th><th>art</th><th>aes</th>"
                         "<th>text</th><th>id</th><th>narr</th><th>sharp</th><th>issues</th><th>sheet</th></tr>")
            for c in ev.get("clips") or []:
                s2, tech = c["scores"], c.get("technical") or {}
                issues = "<br>".join(html.escape(i) for i in (c.get("rubric") or {}).get("issues") or [])
                narr = c.get("narration") or {}
                if narr.get("lines"):
                    issues += "<br><i>narration: " + "; ".join(
                        f"{'OK' if ln['heard'] else 'MISSING'} {html.escape(ln['line'])}" for ln in narr["lines"]) + "</i>"
                parts.append(f"<tr><td>{c['n']}</td><td><b>{s2['overall']}</b></td><td>{s2['adherence']}</td>"
                             f"<td>{s2['consistency']}</td><td>{s2['artifacts']}</td><td>{s2['aesthetic']}</td>"
                             f"<td>{s2['text']}</td><td>{s2['identity']}</td><td>{s2['narration']}</td>"
                             f"<td>{tech.get('sharpness')}</td><td class='small'>{issues}</td>"
                             f"<td><img src='{_img(c.get('sheet'), img)}' width='260'></td></tr>")
            parts.append("</table><div class='cuts'>")
            for k in ev.get("cuts") or []:
                diffs = "<br>".join(html.escape(d) for d in (k.get("rating") or {}).get("differences") or [])
                parts.append(f"<figure><img src='{_img(k.get('pair'), img)}' width='380'><figcaption>{k['join']} "
                             f"score {k['score']} {json.dumps(k.get('pixels'))}<br><span class='small'>{diffs}</span>"
                             "</figcaption></figure>")
            parts.append("</div>")
        reviews = run.get("reviews") or []
        if reviews:
            parts.append("<details><summary>Agent reviews</summary>" + "".join(
                f"<p><b>Review {rv['iteration']}</b> {'PASS' if rv['passed'] else 'FAIL'}: {html.escape(rv['summary'])}</p><ul>"
                + "".join(f"<li>{'Pass' if ch['passed'] else 'Fail'} {html.escape(ch['name'])}: {html.escape(ch['evidence'])}</li>"
                          for ch in rv["checks"]) + "</ul>" for rv in reviews) + "</details>")
        tools = r.get("tools") or {}
        parts.append(f"<details><summary>Tool use ({sum(tools.get('calls', {}).values())} calls, {tools.get('shell')} shell)</summary>"
                     f"<pre>{html.escape(json.dumps(tools, indent=1))}</pre></details>")
        body.append("\n".join(parts))
    page = f"""<!doctype html><meta charset=utf-8><title>Director QA {out.name}</title>
<style>body{{font:14px system-ui;background:#111;color:#ddd;max-width:1400px;margin:auto;padding:20px}}
table{{border-collapse:collapse;margin:8px 0}}td,th{{border:1px solid #333;padding:4px 6px;vertical-align:top}}
.small{{font-size:12px;color:#aaa}}.goal{{background:#1b1b1b;padding:8px}}figure{{display:inline-block;margin:6px}}
a{{color:#c6ff3d}}h2{{border-top:1px solid #333;padding-top:16px}}</style>
<h1>Director QA {out.name}</h1><p>{time.strftime('%Y-%m-%d %H:%M')}</p>
<table><tr><th>id</th><th>scenario</th><th>status</th><th>score</th><th>wall min</th><th>GPU min</th><th>renders</th><th>reviews</th><th>questions</th></tr>
{''.join(rows)}</table>
{''.join(body)}"""
    (out / "report.html").write_text(page)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", default=time.strftime("r%m%d-%H%M"))
    ap.add_argument("--only", default="")
    ap.add_argument("--base", default=f"http://127.0.0.1:{config.STUDIO_PORT}")
    ap.add_argument("--cap", type=float, default=100, help="minutes per scenario before stopping the run")
    ap.add_argument("--reeval", action="store_true", help="re-score an existing round with the current evaluator")
    args = ap.parse_args()
    out = OUT_ROOT / args.round
    qa = QA(args.base, out)
    if args.reeval:
        results = json.loads((out / "results.json").read_text())
        for r in results:
            r.update(qa.evaluate(r["scenario"], r["project"], r["run"]))
        rout = out / "reeval"
        rout.mkdir(exist_ok=True)
        (rout / "results.json").write_text(json.dumps(results, indent=1, default=str))
        report(results, rout)
        print("report:", rout / "report.html")
        return 0
    only = set(filter(None, args.only.split(",")))
    results: list[dict[str, Any]] = []
    path = out / "results.json"
    if path.exists():
        results = json.loads(path.read_text())
    done = {r["scenario"]["id"] for r in results}
    for sc in SCENARIOS:
        if (only and sc["id"] not in only) or sc["id"] in done:
            continue
        try:
            results.append(qa.run(sc, args.cap))
        except Exception as e:  # keep going with the other scenarios
            qa.log(sc, f"FAILED: {e.__class__.__name__}: {e}")
            continue
        path.write_text(json.dumps(results, indent=1, default=str))
        try:
            report(results, out)
        except Exception as e:  # the results are saved; the report can be rebuilt
            qa.log(sc, f"report failed: {e}")
    report(results, out)
    print("report:", out / "report.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
