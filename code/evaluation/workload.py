"""Inference manifest export and workload estimate.

    python3 code/evaluation/workload.py

Reads the scored and sample traces and run summaries (no model calls) and writes:

* evaluation/inference_manifest.json - every semantic requirement per scored case:
  source, modality, status, whether it can change the allocation, dollars at stake,
  the model task it maps to;
* evaluation/inference_workload.md - the exact requests the deterministic run
  deferred, their estimated tokens, and cost under the configured price scenarios.

Prices are inputs, not facts this script can verify: edit PRICE_SCENARIOS before
relying on the dollar figures.
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from agent import assets as assetmod, paths  # noqa: E402
from agent.inference.gateway import _image_tokens  # noqa: E402

# USD per million tokens (input, output). Anthropic first-party list prices as cached in the
# Claude API reference on 2026-11-03; re-check before any paid run. Batch = 50% of list.
PRICE_SCENARIOS = {
    "A: Claude Sonnet 5.5 for text and vision": {"text": (2.0, 10.0), "vision": (2.0, 10.0)},
    "B: Claude Haiku 5.5 text + Sonnet 5.5 vision": {"text": (0.10, 0.50), "vision": (2.0, 10.0)},
    "C: Claude Opus 5.5 for text and vision": {"text": (4.0, 20.0), "vision": (4.0, 20.0)},
    "D: scenario A through the Batch API (-50%)": {"text": (1.0, 5.0), "vision": (1.0, 5.0)},
    "E: local model on this Mac (no per-token charge)": {"text": (0.0, 0.0), "vision": (0.0, 0.0)},
}


def manifest() -> dict:
    out, agg = {}, Counter()
    by_mod = Counter()
    for f in sorted((paths.TRACES_DIR / "scored").glob("case_*.json")):
        t = json.loads(f.read_text(encoding="utf-8"))
        items = t.get("manifest", [])
        out[t["case_id"]] = {"summary": t.get("manifest_summary"), "held_for_verification_usd": t.get("held_for_verification_usd"),
                             "items": items}
        for i in items:
            agg[(i["category"], i["status"])] += 1
            if i["status"] == "unresolved":
                by_mod[(i["modality"], i["affects"])] += 1
    (paths.EVALUATION_DIR / "inference_manifest.json").write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding="utf-8")
    return {"cases": out, "agg": agg, "by_mod": by_mod}


def asset_pass() -> dict:
    """Cost of describing every media file once (the asset-level cache), from the local analysis cache."""
    store = assetmod.AssetStore()
    seen, frames, tokens = set(), 0, 0
    for p in sorted((paths.DATASET_DIR / "media").rglob("*")):
        if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".mp4"):
            continue
        rec = store.get(assetmod.rel(p))
        if not rec or rec["sha256"] in seen:
            continue
        seen.add(rec["sha256"])
        for fp, _ in assetmod.frame_files(rec, 0, None, max_frames=8):
            frames += 1
            tokens += _image_tokens(fp)
    return {"unique_assets": len(seen), "frames": frames, "image_tokens": tokens, "output_tokens": 600 * len(seen)}


def main() -> None:
    m = manifest()
    runs = {}
    for split in ("scored", "sample"):
        s = paths.TRACES_DIR / split / "_run_summary.json"
        if s.exists():
            runs[split] = json.loads(s.read_text(encoding="utf-8"))["usage"]
    ap = asset_pass()
    L = ["# Inference workload (estimate, no model calls made)", "",
         "Source: the deferral ledger of the deterministic runs (`code/traces/*/_run_summary.json`) and the per-case "
         "inference manifests in the traces. Every deferred request was built in full (prompt, schema, frames) and "
         "measured, then not sent. Token counts are estimates: text at ~3.6 characters per token, images at (w*h)/750 "
         "after fitting to 1568 px / 1.15 MP (Claude's published approximation; other providers count differently), "
         "output at a typical size per task.", ""]
    L += ["## Open requirements in the scored manifest", "", "| modality | affects | unresolved items |", "|---|---|---|"]
    for (mod, aff), n in sorted(m["by_mod"].items(), key=lambda kv: -kv[1]):
        L.append(f"| {mod} | {aff} | {n} |")
    held = sum(c["held_for_verification_usd"] or 0 for c in m["cases"].values())
    held_cases = sum(1 for c in m["cases"].values() if (c["held_for_verification_usd"] or 0) > 0)
    L += ["", f"Budget held until creative restrictions are verified: ${held:,.2f} across {held_cases} cases.", ""]
    for split, u in runs.items():
        det = u.get("deferred_detail", {})
        L += [f"## Deferred requests: {split} run ({u.get('requests', 0)} requests)", "",
              "| task | role | calls | unique | images | est. input tok (all) | est. input tok (unique) | est. output tok (unique) |",
              "|---|---|---|---|---|---|---|---|"]
        tot = defaultdict(int)
        for k, d in sorted(det.items()):
            L.append(f"| {k} | {d['role']} | {d['calls']} | {d['unique_requests']} | {d['images']} | {d['input_tokens_est']:,} | "
                     f"{d['unique_input_tokens_est']:,} | {d['unique_output_tokens_est']:,} |")
            tot[d["role"] + "_in"] += d["unique_input_tokens_est"]
            tot[d["role"] + "_out"] += d["unique_output_tokens_est"]
            tot["calls"] += d["calls"]
            tot["unique"] += d["unique_requests"]
        # check_requirements will also receive the asset descriptions as input.
        if "describe_asset" in det and "check_requirements" in det:
            tot["text_in"] += det["describe_asset"]["unique_output_tokens_est"]
        L += [f"| **total** | | {tot['calls']} | {tot['unique']} | | | "
              f"{tot['text_in'] + tot['vision_in']:,} | {tot['text_out'] + tot['vision_out']:,} |", "",
              "Unique = identical requests sent once (asset descriptions are keyed by file hash + analysis config and "
              "reused across cases). The text input total includes the asset descriptions fed into check_requirements.", "",
              "| price scenario | est. cost (USD) | per request |", "|---|---|---|"]
        n = max(u.get("requests", 1), 1)
        for name, pr in PRICE_SCENARIOS.items():
            cost = (tot["text_in"] * pr["text"][0] + tot["text_out"] * pr["text"][1]
                    + tot["vision_in"] * pr["vision"][0] + tot["vision_out"] * pr["vision"][1]) / 1e6
            L.append(f"| {name} | ${cost:.2f} | ${cost / n:.4f} |")
        L.append("")
    L += ["## Asset-level description pass (optional warm-up)", "",
          f"Describing every unique media file once: {ap['unique_assets']} assets, {ap['frames']} frames, "
          f"~{ap['image_tokens']:,} image tokens in, ~{ap['output_tokens']:,} tokens out. Under scenario A that is "
          f"about ${(ap['image_tokens'] * 2 + ap['output_tokens'] * 10) / 1e6:.2f}. The scored run needs only the assets "
          f"its open requirements touch (see describe_asset above).", "",
          "## Caveats", "",
          "- Estimates exclude retries, schema-repair calls and any rationale rewriting (write_rationale is not called).",
          "- A response can resolve a requirement as failed, which changes the allocation and can open new items "
          "(for example the next-best pair's restriction); the second pass is not counted here.",
          "- Prices are list prices cached on 2026-11-03 and must be confirmed before a paid run; no other provider's "
          "prices are asserted here."]
    (paths.EVALUATION_DIR / "inference_workload.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
