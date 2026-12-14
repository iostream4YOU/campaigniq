"""Controlled benchmark: deterministic baseline vs local-model run on the same cases and the same evaluator.

    python3 code/evaluation/local_benchmark.py select                 # write evaluation/hard_cases.json
    python3 code/evaluation/local_benchmark.py run --variant local    # sample split + hard cases with the local model
    python3 code/evaluation/local_benchmark.py run --variant deterministic
    python3 code/evaluation/local_benchmark.py report                 # evaluation/local_benchmark.md

Hard cases are chosen by rules over the deterministic traces (features, not answers): case_32, held
creative sign-off, crop renders, legibility or price wording, video/audio restrictions, conditional
allocation, contaminated A/B pooling, peer benchmarks and priced or dated tests. Outputs and traces go to
``code/runs/bench/<variant>/``; the official traces and reports are not touched.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent import paths  # noqa: E402
from agent.output import read_csv  # noqa: E402
from agent.store import EvidenceStore, load_requests  # noqa: E402

BENCH = paths.CODE_DIR / "runs" / "bench"
HARD = paths.EVALUATION_DIR / "hard_cases.json"
CONFIG = {"local": paths.CODE_DIR / "config" / "inference.local.json", "deterministic": None}

CATEGORIES = [
    ("creative_signoff", lambda t: (t.get("held_for_verification_usd") or 0) > 0),
    ("crop", lambda t: _kinds(t) & {"crop_render"}),
    ("legibility_price", lambda t: any(re.search(r"legib|readab|price|\$\d", r["sentence"], re.I)
                                       for c in t["creative_checks"].values() for r in c["requirements"])),
    ("video_audio", lambda t: _kinds(t) & {"silent_cut", "max_played_ms", "sound_off_comprehension"}),
    ("conditional_allocation", lambda t: bool((t.get("worst_case_bound") or {}).get("applied") or t.get("zero_settled_rule")
                                              or t.get("option_menu"))),
    ("ab_contamination", lambda t: any(c.get("excluded_deliveries") for c in t.get("comparisons_analysis") or [])),
    ("peer_benchmark", lambda t: bool(t.get("peer_checks"))),
    ("test_price_deadline", lambda t: bool(t.get("test_feasibility"))),
]


def _kinds(t: dict) -> set[str]:
    return {r["kind"] for c in t["creative_checks"].values() for r in c["requirements"]}


def select(n: int = 20) -> dict:
    traces = {p.stem: json.loads(p.read_text()) for p in sorted((paths.TRACES_DIR / "scored").glob("case_*.json"))}
    order = sorted(traces, key=lambda c: int(c.split("_")[1]))
    chosen: dict[str, list[str]] = {}  # case_32 is a sample case and is covered by the sample split
    per = {name: [c for c in order if fn(traces[c])] for name, fn in CATEGORIES}
    i = 0
    while len(chosen) < n and any(per.values()):
        name, _ = CATEGORIES[i % len(CATEGORIES)]
        while per[name]:
            c = per[name].pop(0)
            if c not in chosen:
                chosen[c] = [name]
                break
            chosen[c].append(name) if name not in chosen[c] else None
        i += 1
    for c in chosen:
        chosen[c] = sorted({name for name, fn in CATEGORIES if fn(traces[c])})
    out = {"rule": "round-robin over categories, earliest scored case first (case_32 is in the sample split)",
           "counts": {name: sum(1 for c in chosen if name in chosen[c]) for name, _ in CATEGORIES}, "cases": chosen}
    HARD.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def run(variant: str, resume: bool) -> None:
    hard = json.loads(HARD.read_text())["cases"]
    for split, cases in (("sample", None), ("scored", ",".join(hard))):
        d = BENCH / variant
        d.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(paths.CODE_DIR / "main.py"), "--split", split, "--out", str(d / f"{split}.csv"),
               "--traces-dir", str(d / "traces")]
        if cases:
            cmd += ["--cases", cases]
        if CONFIG[variant]:
            cmd += ["--inference-config", str(CONFIG[variant])]
        if resume:
            cmd.append("--resume")
        print("running", variant, split, flush=True)
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)


def _review(variant: str) -> dict:
    import main as evalmain
    import model_checks  # noqa: F401
    store = EvidenceStore()
    rc = evalmain.Recompute(store)
    d = BENCH / variant
    out = {"sample": evalmain.sample_regression(store, d / "sample.csv")}
    reviews = []
    for split, reqfile in (("sample", paths.SAMPLE_REQUESTS), ("scored", paths.SCORED_REQUESTS)):
        _, rows = read_csv(d / f"{split}.csv")
        by = {r["case_id"]: r for r in rows}
        for req in load_requests(reqfile):
            raw = by.get(req["case_id"])
            if raw is None:
                continue
            tp = d / "traces" / split / f"{req['case_id']}.json"
            trace = json.loads(tp.read_text()) if tp.exists() else None
            rv = evalmain.review_case(req, raw, trace, store, rc)
            rv["split"] = split
            rv["allocations"] = sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"]))
                                       for a in json.loads(raw["allocations_json"]))
            rv["trace"] = trace
            reviews.append(rv)
    out["reviews"] = reviews
    out["runs"] = {s: json.loads((d / "traces" / s / "_run_summary.json").read_text()) for s in ("sample", "scored")}
    return out


def _model_stats(reviews: list[dict]) -> Counter:
    c = Counter()
    for r in reviews:
        t = r["trace"] or {}
        for e in t.get("inference", []):
            c[f"{e['task']}|{e['status']}|{e.get('use', '-')}"] += 1
        for chk in (t.get("creative_checks") or {}).values():
            for v in chk["verdicts"]:
                if v.get("evidence", {}).get("model_check") is not None or v.get("method") == "model":
                    c[f"creative_verdict|{v['status']}|{v.get('evidence', {}).get('model_method', '')[:60]}"] += 1
    return c


def report() -> None:
    det, loc = _review("deterministic"), _review("local")
    L = ["# Controlled benchmark: deterministic baseline vs local Qwen3-VL", "",
         "Generated by `python3 code/evaluation/local_benchmark.py report`. Same cases, same evaluator "
         "(`evaluation/main.py` review plus `evaluation/model_checks.py`), same worked-plan comparison for the samples.",
         f"Cases: 37 samples plus {len(json.loads(HARD.read_text())['cases'])} hard scored cases ({HARD.name}).", ""]
    L += ["## Sample accuracy against the worked plans", "", "| Measure | Deterministic | Local model |", "|---|---|---|"]
    dc, lc = det["sample"]["counts"], loc["sample"]["counts"]
    for k, label in (("alloc_exact", "allocations exact"), ("unalloc_exact", "unallocated exact"),
                     ("dm_primary_ok", "primary metric entries"), ("dm_secondary_ok", "secondary metric entries"),
                     ("ev_recalled", "gold evidence refs recalled"), ("cmp_analyzed_hit", "completed comparisons"),
                     ("cmp_proposed_hit", "proposed tests"), ("creative_hit_cases", "creative recommendation cases")):
            denom = {"alloc_exact": "cases", "unalloc_exact": "cases", "dm_primary_ok": "dm_gold", "dm_secondary_ok": "dm_gold",
                     "ev_recalled": "ev_gold", "cmp_analyzed_hit": "cmp_analyzed_gold", "cmp_proposed_hit": "cmp_proposed_gold",
                     "creative_hit_cases": "creative_gold_cases"}[k]
            L.append(f"| {label} | {dc.get(k, 0)}/{dc.get(denom, 0)} | {lc.get(k, 0)}/{lc.get(denom, 0)} |")
    L += ["", "## Evaluator verdicts (same checks for both)", "", "| Split | Measure | Deterministic | Local model |", "|---|---|---|---|"]
    for split in ("sample", "scored"):
        for key in ("verdict", "numerical", "semantic"):
            a = Counter(r[key] for r in det["reviews"] if r["split"] == split)
            b = Counter(r[key] for r in loc["reviews"] if r["split"] == split)
            L.append(f"| {split} | {key} | {', '.join(f'{k} {v}' for k, v in sorted(a.items()))} | "
                     f"{', '.join(f'{k} {v}' for k, v in sorted(b.items()))} |")
    L += ["", "## Allocation changes (local vs deterministic) and why", ""]
    dby = {(r["split"], r["case_id"]): r for r in det["reviews"]}
    changes = 0
    for r in loc["reviews"]:
        d = dby.get((r["split"], r["case_id"]))
        if d and d["allocations"] != r["allocations"]:
            changes += 1
            t = r["trace"] or {}
            unlocked = [f"{k}: {v['req_id']} {v.get('evidence', {}).get('model_method', '')}" for k, c in (t.get("creative_checks") or {}).items()
                        for v in c["verdicts"] if v.get("method") == "model"]
            L.append(f"- **{r['case_id']}** ({r['split']}): deterministic {d['allocations']} → local {r['allocations']}. "
                     f"Evaluator: {d['verdict']} → {r['verdict']}. Model verdicts: {'; '.join(unlocked)[:400] or 'none'}. "
                     f"Exclusions from interpretation: {json.dumps(((t.get('interpretation') or {}).get('model_interpretation') or {}).get('items', []))[:300]}")
    if not changes:
        L.append("No allocation changed.")
    L += ["", "## Findings introduced or removed by the local run", ""]
    for r in loc["reviews"]:
        d = dby.get((r["split"], r["case_id"]))
        if not d:
            continue
        fl = {x for k in ("evidence", "reasoning", "decision", "semantic") for x in r["findings"].get(k, [])}
        fd = {x for k in ("evidence", "reasoning", "decision", "semantic") for x in d["findings"].get(k, [])}
        if fl != fd:
            L.append(f"- {r['case_id']}: new {sorted(fl - fd)[:3]}; resolved {sorted(fd - fl)[:3]}")
    L += ["", "## Model task outcomes (local run)", "", "| Task / status / use | Count |", "|---|---|"]
    for k, v in sorted(_model_stats(loc["reviews"]).items()):
        L.append(f"| {k.replace('|', ' / ')} | {v} |")
    L += ["", "## Usage (server-reported; local run)", ""]
    for split, rs in loc["runs"].items():
        u = rs["usage"]
        for row in u["rows"]:
            L.append(f"- {split} {row['role']} {row['model']} (digest {(row.get('identity') or {}).get('digest', '')[:12]}, "
                     f"{(row.get('identity') or {}).get('quantization')}): calls {row['calls']} (ok {row['succeeded']}, failed {row['failed']}, "
                     f"retries {row['retries']}), cache hits {row['cache_hits']}, input {row['input_tokens']:,}, output {row['output_tokens']:,} tokens, "
                     f"model wall {row['wall_seconds']:.0f} s, max call {row['max_wall_seconds']:.0f} s, API cost $0.")
        L.append(f"- {split} run wall time {rs['seconds']} s for {rs['requests']} requests; memory {json.dumps(u.get('memory'))}.")
    (paths.EVALUATION_DIR / "local_benchmark.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L[:40]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("select", "run", "report"))
    ap.add_argument("--variant", choices=("local", "deterministic"), default="local")
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    if a.cmd == "select":
        print(json.dumps(select(), indent=1))
    elif a.cmd == "run":
        run(a.variant, a.resume)
    else:
        report()


if __name__ == "__main__":
    main()
