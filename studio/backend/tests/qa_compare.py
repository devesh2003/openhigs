"""Compare Director QA rounds: venv/bin/python tests/qa_compare.py r1/reeval r2 [...] -> $QA_DIR/compare.html (default ~/qa/director)"""
from __future__ import annotations

import html
import json
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("QA_DIR", Path.home() / "qa" / "director"))


def load(name: str) -> dict[str, dict]:
    return {r["scenario"]["id"]: r for r in json.loads((ROOT / name / "results.json").read_text())}


def row(r: dict | None) -> list[str]:
    if not r:
        return ["-"] * 9
    sc = ((r["scenes"][0]["eval"] if r["scenes"] else {}) or {}).get("scores") or {}
    run = r["run"]
    narr = [c["scores"].get("narration") for s in r["scenes"] for c in (s["eval"].get("clips") or [])
            if c["scores"].get("narration") is not None]
    return [run["status"], str(sc.get("overall")), str(sc.get("clips")), str(sc.get("cuts")),
            f"{sum(narr) / len(narr):.0f}" if narr else "-", str(r["wallMin"]), f"{run['used']['gpuS'] / 60:.1f}",
            str(run["used"]["iterations"]), str(len(r["answers"]))]


def main() -> None:
    rounds = sys.argv[1:]
    data = {n: load(n) for n in rounds}
    ids = sorted({i for d in data.values() for i in d})
    cols = ["status", "overall", "clips", "cuts", "narration", "wall min", "GPU min", "reviews", "questions"]
    head = "".join(f"<th colspan={len(cols)}>{html.escape(n)}</th>" for n in rounds)
    sub = "".join(f"<th>{c}</th>" for _ in rounds for c in cols)
    body = ""
    for i in ids:
        title = next(d[i]["scenario"]["title"] for d in data.values() if i in d)
        body += f"<tr><td>{i}</td><td>{html.escape(title)}</td>" + "".join(
            f"<td>{v}</td>" for n in rounds for v in row(data[n].get(i))) + "</tr>"
    page = (f"<!doctype html><meta charset=utf-8><title>Director QA comparison</title><style>body{{font:14px system-ui;"
            f"background:#111;color:#ddd;padding:20px}}td,th{{border:1px solid #333;padding:4px 6px}}table{{border-collapse:"
            f"collapse}}</style><h1>Director QA comparison</h1><table><tr><th></th><th></th>{head}</tr><tr><th>id</th>"
            f"<th>scenario</th>{sub}</tr>{body}</table>")
    (ROOT / "compare.html").write_text(page)
    print(ROOT / "compare.html")


if __name__ == "__main__":
    main()
