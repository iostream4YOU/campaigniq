"""Generate campaign plans for every request and write output.csv.

    python3 code/main.py                       # scored requests -> ./output.csv
    python3 code/main.py --split sample --out /tmp/sample_output.csv
    python3 code/main.py --inference-config code/config/inference.json

With no inference configuration the run is fully deterministic and needs no
credentials; steps that would use a model are recorded as deferred.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent import paths  # noqa: E402
from agent.assets import AssetStore  # noqa: E402
from agent.inference import InferenceGateway, load_config  # noqa: E402
from agent.output import check_row, serialize, write_csv  # noqa: E402
from agent.planner import plan_case  # noqa: E402
from agent.store import EvidenceStore, load_requests  # noqa: E402


def fingerprint(gw: InferenceGateway) -> str:
    """Identity of a run: agent code, inference configuration and model digests. Resume only within one fingerprint."""
    h = hashlib.sha256()
    for f in sorted((paths.CODE_DIR / "agent").rglob("*.py")):
        h.update(f.read_bytes())
    h.update(json.dumps({r: {"cfg": gw.config.get(r), "digest": gw.identity(r).get("digest")} for r in ("text", "vision")},
                        sort_keys=True, default=str).encode())
    h.update(json.dumps(gw.config, sort_keys=True).encode())
    h.update(Path(__file__).read_bytes())
    return h.hexdigest()[:16]


def run(split: str, out: Path, traces_dir: Path, config_path: str | None, cases: set[str] | None = None,
        resume: bool = False) -> dict:
    requests_path = paths.SCORED_REQUESTS if split == "scored" else paths.SAMPLE_REQUESTS
    requests = load_requests(requests_path)
    if cases:
        requests = [r for r in requests if r["case_id"] in cases]
    store = EvidenceStore()
    gw = InferenceGateway(load_config(config_path))
    original_order = {r["case_id"]: i for i, r in enumerate(requests)}
    if gw.config.get("case_order"):
        if not all(gw.identity(role).get("digest") for role in ("vision", "text")):
            raise RuntimeError("Production requires verified live local model identities")
        order = {cid: i for i, cid in enumerate(gw.config["case_order"])}
        requests.sort(key=lambda r: order.get(r["case_id"], len(order)))
    assets = AssetStore()
    split_dir = traces_dir / split
    split_dir.mkdir(parents=True, exist_ok=True)
    rows, problems = [], {}
    started = time.time()
    fp = fingerprint(gw)
    resumed = 0
    for req in requests:
        gw.ledger.requests += 1
        tp = split_dir / f"{req['case_id']}.json"
        if resume and tp.exists():
            old = json.loads(tp.read_text(encoding="utf-8"))
            if old.get("run_fingerprint") == fp and "output_row" in old:
                rows.append(old["output_row"])
                resumed += 1
                for k, v in (old.get("usage_delta") or {}).items():
                    gw.ledger.resumed[k] = gw.ledger.resumed.get(k, 0) + v
                if old.get("validation"):
                    problems[req["case_id"]] = old["validation"]
                continue
        before = _usage_totals(gw)
        row, trace = plan_case(store, gw, req, asset_store=assets)
        trace["run_fingerprint"] = fp
        trace["output_row"] = row
        after = _usage_totals(gw)
        trace["usage_delta"] = {k: after[k] - before[k] for k in after}
        issues = check_row(serialize(row), req, store)
        trace["validation"] = issues
        if issues:
            problems[req["case_id"]] = issues
        rows.append(row)
        temp = tp.with_suffix(".tmp")
        temp.write_text(
            json.dumps(trace, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        temp.replace(tp)
        print(f"{gw.ledger.requests}/{len(requests)} {req['case_id']} {trace['usage_delta']}", file=sys.stderr, flush=True)
    rows.sort(key=lambda r: original_order[r["case_id"]])
    write_csv(rows, out)
    summary = {
        "split": split, "requests": len(requests), "output": _rel(out), "seconds": round(time.time() - started, 2),
        "inference": gw.describe(), "identity": {r: gw.identity(r) for r in ("text", "vision")},
        "run_fingerprint": fp, "resumed_cases": resumed,
        "usage": gw.ledger.to_dict(), "cases_with_validation_problems": len(problems),
    }
    (split_dir / "_run_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def _usage_totals(gw: InferenceGateway) -> dict[str, float]:
    rows = gw.ledger.rows.values()
    return {"calls": sum(r.calls for r in rows), "input_tokens": sum(r.input_tokens for r in rows),
            "output_tokens": sum(r.output_tokens for r in rows), "cache_hits": sum(r.cache_hits for r in rows),
            "failed": sum(r.failed for r in rows), "images": sum(r.images for r in rows),
            "wall_seconds": round(sum(r.wall_seconds for r in rows), 2)}


def _rel(p: Path) -> str:
    """Repo-relative path, so traces and reports carry no local directory names."""
    try:
        return str(Path(p).resolve().relative_to(paths.REPO_ROOT))
    except ValueError:
        return Path(p).name


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", choices=("scored", "sample"), default="scored")
    ap.add_argument("--out", type=Path, default=None, help="default: ./output.csv for scored, code/runs/sample_output.csv for sample")
    ap.add_argument("--traces-dir", type=Path, default=paths.TRACES_DIR)
    ap.add_argument("--inference-config", default=None, help="JSON config (see code/config/inference.example.json)")
    ap.add_argument("--cases", default=None, help="comma-separated case IDs to run")
    ap.add_argument("--resume", action="store_true",
                    help="reuse finished cases from the traces directory when the run fingerprint matches")
    a = ap.parse_args()
    out = a.out or (paths.DEFAULT_OUTPUT if a.split == "scored" else paths.CODE_DIR / "runs" / "sample_output.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    cases = set(a.cases.split(",")) if a.cases else None
    summary = run(a.split, out, a.traces_dir, a.inference_config, cases, a.resume)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
