"""Builds the README figures in docs/assets/ from verified numbers and a live run of the example.

    python3 docs/assets/build_assets.py            # writes ablation.svg, demo.svg, social-preview.svg
    rsvg-convert -w 1280 -h 640 docs/assets/social-preview.svg -o docs/assets/social-preview.png

* ablation.svg: semantic verdicts of the submitted code under the submitted evaluator, run with no model and
  with the local model (docs/EVALUATION.md, "With and without the model").
* demo.svg: an excerpt of the actual output of examples/illustrative_allocation.py, captured when this script runs.
* social-preview.svg: repository card; every metric on it is an internal result listed in docs/EVALUATION.md.

Each figure draws its own background, so it reads the same in GitHub's light and dark themes.
"""
from __future__ import annotations

import html
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

# Verified: submitted evaluator on the no-model run (2026-12-14) and on the submitted production output.
ABLATION = {
    "Deterministic core only": {"COMPLETE": 312, "OPEN_ALLOCATION": 92, "OPEN_EXPLANATION": 96},
    "Hybrid: core + local Qwen3-VL 4B": {"COMPLETE": 363, "OPEN_ALLOCATION": 115, "OPEN_EXPLANATION": 22},
}
COLORS = {"COMPLETE": "#0F766E", "OPEN_ALLOCATION": "#B45309", "OPEN_EXPLANATION": "#6D28D9"}
LABELS = {"COMPLETE": "Complete", "OPEN_ALLOCATION": "Open: allocation", "OPEN_EXPLANATION": "Open: explanation"}


def esc(s: str) -> str:
    return html.escape(s, quote=True)


def ablation() -> str:
    w, h, x0, bw = 880, 360, 250, 560
    scale = bw / 500
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" '
           f'aria-labelledby="t d"><title id="t">Ablation: semantic completeness with and without the local model</title>'
           f'<desc id="d">Same code and evaluator. Deterministic only: 312 complete, 92 open allocation, 96 open explanation. '
           f'Hybrid: 363 complete, 115 open allocation, 22 open explanation. Numerical PASS 500 in both.</desc>',
           f'<rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="12" fill="#FFFFFF" stroke="#D0D7DE"/>',
           f'<text x="28" y="42" font-family="{SANS}" font-size="19" font-weight="600" fill="#0F172A">'
           f'Same code, same evaluator: what the local model adds</text>',
           f'<text x="28" y="66" font-family="{SANS}" font-size="13" fill="#475569">Semantic verdicts for 500 scored '
           f'requests. Both runs pass all 500 numerical checks.</text>']
    # axis
    ax_y = 222
    for t in range(0, 501, 100):
        x = x0 + t * scale
        out.append(f'<line x1="{x}" y1="92" x2="{x}" y2="{ax_y}" stroke="#E2E8F0"/>')
        out.append(f'<text x="{x}" y="{ax_y + 18}" text-anchor="middle" font-family="{SANS}" font-size="11" fill="#64748B">{t}</text>')
    out.append(f'<text x="{x0 + bw / 2}" y="{ax_y + 36}" text-anchor="middle" font-family="{SANS}" font-size="11" fill="#64748B">cases</text>')
    for i, (name, parts) in enumerate(ABLATION.items()):
        y = 104 + i * 56
        complete = parts["COMPLETE"]
        out.append(f'<text x="{x0 - 14}" y="{y + 18}" text-anchor="end" font-family="{SANS}" font-size="13" '
                   f'font-weight="600" fill="#0F172A">{esc(name)}</text>')
        out.append(f'<text x="{x0 - 14}" y="{y + 35}" text-anchor="end" font-family="{SANS}" font-size="12" '
                   f'fill="#475569">{complete / 5:.1f}% complete</text>')
        x = x0
        for key in ("COMPLETE", "OPEN_ALLOCATION", "OPEN_EXPLANATION"):
            n = parts[key]
            seg = n * scale
            out.append(f'<rect x="{x:.1f}" y="{y}" width="{seg:.1f}" height="36" fill="{COLORS[key]}"/>')
            out.append(f'<text x="{x + seg / 2:.1f}" y="{y + 23}" text-anchor="middle" font-family="{SANS}" '
                       f'font-size="12" font-weight="600" fill="#FFFFFF">{n}</text>')
            x += seg
    # legend
    lx = x0
    for key in ("COMPLETE", "OPEN_ALLOCATION", "OPEN_EXPLANATION"):
        out.append(f'<rect x="{lx}" y="272" width="12" height="12" rx="2" fill="{COLORS[key]}"/>')
        out.append(f'<text x="{lx + 18}" y="282" font-family="{SANS}" font-size="12" fill="#334155">{LABELS[key]}</text>')
        lx += 150
    out.append(f'<text x="28" y="318" font-family="{SANS}" font-size="13" fill="#0F172A"><tspan font-weight="600">'
               f'+51 complete cases</tspan> (62.4% to 72.6%, +10.2 points, 16.3% relative). Open explanations 96 to 22.</text>')
    out.append(f'<text x="28" y="340" font-family="{SANS}" font-size="13" fill="#0F172A">Money changed in '
               f'<tspan font-weight="600">3 of 500 cases</tspan>: +$150 and +$130 released by vision checks, '
               f'-$116 withdrawn by a probable model over-exclusion.</text>')
    out.append("</svg>")
    return "\n".join(out)


def demo() -> str:
    run = subprocess.run([sys.executable, str(ROOT / "examples/illustrative_allocation.py")],
                         capture_output=True, text=True, check=True)
    lines = run.stdout.strip("\n").splitlines()
    keep: list[str] = []
    scenario = 0
    for ln in lines:
        if not ln.strip():
            continue
        if ln.startswith("## "):
            scenario += 1
            if keep:
                keep.append("")
            keep.append(ln)
        elif scenario == 1 or "candidate" in ln or "allocations_json" in ln or "unallocated" in ln \
                or (scenario == 3 and "pending" in ln and ln.strip().startswith("ad_B")):
            keep.append(ln)
    keep = ["$ python3 examples/illustrative_allocation.py", ""] + keep
    lh, w = 19, 980
    h = 56 + lh * len(keep) + 20
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" '
           f'aria-labelledby="t"><title id="t">Output of examples/illustrative_allocation.py (excerpt)</title>',
           f'<rect x="0" y="0" width="{w}" height="{h}" rx="12" fill="#0F172A"/>',
           f'<rect x="0" y="0" width="{w}" height="34" rx="12" fill="#1E293B"/><rect x="0" y="22" width="{w}" height="12" fill="#1E293B"/>',
           '<circle cx="22" cy="17" r="6" fill="#F87171"/><circle cx="42" cy="17" r="6" fill="#FBBF24"/><circle cx="62" cy="17" r="6" fill="#34D399"/>',
           f'<text x="{w / 2}" y="22" text-anchor="middle" font-family="{SANS}" font-size="12" fill="#94A3B8">'
           f'synthetic example, unchanged allocator (excerpt of real output)</text>']
    y = 56
    for ln in keep:
        color = "#E2E8F0"
        if ln.startswith("$"):
            color = "#7DD3FC"
        elif ln.startswith("##"):
            color = "#C4B5FD"
        elif "fundable=False" in ln:
            color = "#FCA5A5"
        elif "fundable=True" in ln:
            color = "#86EFAC"
        elif "unallocated_budget_usd" in ln:
            color = "#FCD34D"
        elif "allocations_json" in ln:
            color = "#5EEAD4"
        if ln:
            out.append(f'<text x="22" y="{y}" font-family="{MONO}" font-size="13" fill="{color}" '
                       f'xml:space="preserve">{esc(ln)}</text>')
        y += lh
    out.append("</svg>")
    return "\n".join(out)


def social() -> str:
    w, h = 1280, 640
    blocks = [("Deterministic core", "evidence, metrics, caps", "#2563EB", "#DBEAFE"),
              ("Local Qwen3-VL 4B", "text and media reading", "#7C3AED", "#EDE9FE"),
              ("Grounding", "validate and corroborate", "#0D9488", "#CCFBF1"),
              ("Independent evaluator", "recompute and mutate", "#16A34A", "#DCFCE7")]
    stats = [("500", "scored marketing requests"), ("500/500", "internal numerical checks passed"),
             ("500/500", "rows replayed byte-identically"), ("$0", "paid inference API spend")]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
           '<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0B1220"/>'
           '<stop offset="1" stop-color="#111C33"/></linearGradient>'
           '<pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" '
           'stroke="#FFFFFF" stroke-opacity="0.04"/></pattern></defs>',
           f'<rect width="{w}" height="{h}" fill="url(#bg)"/><rect width="{w}" height="{h}" fill="url(#grid)"/>',
           f'<text x="80" y="140" font-family="{SANS}" font-size="76" font-weight="700" fill="#F8FAFC">Campaign'
           f'<tspan fill="#5EEAD4">IQ</tspan></text>',
           f'<text x="80" y="190" font-family="{SANS}" font-size="27" fill="#CBD5E1">Evidence-grounded marketing '
           f'intelligence. Deterministic decisions.</text>',
           f'<text x="80" y="226" font-family="{SANS}" font-size="27" fill="#CBD5E1">Local multimodal reasoning.</text>']
    bx, by, bwid, bh, gap = 80, 282, 252, 96, 30
    for i, (title, sub, stroke, fill) in enumerate(blocks):
        x = bx + i * (bwid + gap)
        out.append(f'<rect x="{x}" y="{by}" width="{bwid}" height="{bh}" rx="14" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')
        out.append(f'<text x="{x + 20}" y="{by + 42}" font-family="{SANS}" font-size="20" font-weight="600" fill="#0F172A">{esc(title)}</text>')
        out.append(f'<text x="{x + 20}" y="{by + 70}" font-family="{SANS}" font-size="16" fill="#334155">{esc(sub)}</text>')
        if i < len(blocks) - 1:
            ax = x + bwid + 4
            out.append(f'<path d="M{ax} {by + bh / 2}h{gap - 12}" stroke="#94A3B8" stroke-width="2.5"/>'
                       f'<path d="M{ax + gap - 14} {by + bh / 2 - 6}l8 6l-8 6z" fill="#94A3B8"/>')
    sx, sy, sw = 80, 432, 270
    for i, (big, small) in enumerate(stats):
        x = sx + i * (sw + 12)
        out.append(f'<text x="{x}" y="{sy + 52}" font-family="{SANS}" font-size="46" font-weight="700" fill="#F8FAFC">{esc(big)}</text>')
        out.append(f'<text x="{x}" y="{sy + 84}" font-family="{SANS}" font-size="18" fill="#94A3B8">{esc(small)}</text>')
    out.append(f'<text x="80" y="590" font-family="{SANS}" font-size="16" fill="#64748B">HackerRank Orchestrate, '
               f'December 2026. Internal evaluation results, not official challenge scores. Apple M2, 8 GB, Qwen3-VL 4B via Ollama.</text>')
    out.append("</svg>")
    return "\n".join(out)


if __name__ == "__main__":
    for name, fn in (("ablation.svg", ablation), ("demo.svg", demo), ("social-preview.svg", social)):
        (HERE / name).write_text(fn() + "\n", encoding="utf-8")
        print("wrote", HERE / name)
