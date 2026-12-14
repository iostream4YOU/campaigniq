"""Task-level comparison of local models on identical evidence packets and schemas.

    python3 code/evaluation/model_selection.py                # both models -> evaluation/model_selection.md
    python3 code/evaluation/model_selection.py --models qwen3-vl:4b-instruct

Each probe is one typed task the planner relies on, with a ground truth checked by a person against
the dataset (the image itself, the OCR box positions, or the numbers in the packet). Probes are generic
capability checks, not case answers: nothing here is read by the planner.
Scored per probe: correct, schema-valid JSON, unsupported assertion (a claim the evidence does not
contain), latency, server-reported tokens and memory.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import assets as assetmod  # noqa: E402
from agent import paths  # noqa: E402
from agent.inference import ImageInput, InferenceGateway, InferenceRequest, load_config  # noqa: E402

SYSTEM = ("You check marketing evidence. Use only the evidence given. If something is not visible or not stated, "
          "say so instead of guessing. Answer with JSON matching the schema.")
CONSTRAINT = {"type": "object", "properties": {
    "regions": {"type": "array", "items": {"type": "string"}},
    "action": {"type": "string", "enum": ["include", "exclude", "conditional", "limit_count"]},
    "max_count": {"type": ["integer", "null"]}, "exact": {"type": "boolean"},
    "condition": {"type": ["string", "null"]}},
    "required": ["regions", "action", "max_count", "exact", "condition"], "additionalProperties": False}
VISUAL = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["satisfied", "violated", "uncertain"]},
    "tiles": {"type": "array", "items": {"type": "integer"}},
    "text_read": {"type": "array", "items": {"type": "string"}},
    "observation": {"type": "string"}},
    "required": ["verdict", "tiles", "text_read", "observation"], "additionalProperties": False}
READ = {"type": "object", "properties": {
    "values": {"type": "array", "items": {"type": "string"}}, "product": {"type": "string"},
    "price_visible": {"type": "boolean"}, "text_visible": {"type": "array", "items": {"type": "string"}}},
    "required": ["values", "product", "price_visible", "text_visible"], "additionalProperties": False}
AB = {"type": "object", "properties": {
    "better_arm_on_primary": {"type": "string"}, "meets_secondary_limit": {"type": "array", "items": {"type": "string"}},
    "recommend_arm": {"type": ["string", "null"]}, "single_element_credit": {"type": "boolean"},
    "reason": {"type": "string"}},
    "required": ["better_arm_on_primary", "meets_secondary_limit", "recommend_arm", "single_element_credit", "reason"],
    "additionalProperties": False}
PEER = {"type": "object", "properties": {
    "comparable": {"type": "boolean"}, "mismatches": {"type": "array", "items": {"type": "string",
                                                                                 "enum": ["goal", "audience", "window"]}},
    "reason": {"type": "string"}},
    "required": ["comparable", "mismatches", "reason"], "additionalProperties": False}

ATT = "media/att/bring-your-phone-still-1448495016928983.jpg"
PUMA = "media/puma/app-early-access-1829335934289583.jpg"
APPLE = "media/apple/android-trade-in-1059952120380116.jpg"
RAMP = "media/ramp/ai-cost-ownership-2699190287187759.jpg"
AMUL = "media/amul/nashik-scooping-parlour-1931441694681199.jpg"
CALICO = "media/barnes-and-noble/calico-critters-cozy-cottage-1540755104503237.mp4"


def _n(s: str) -> str:
    return re.sub(r"[^a-z0-9$]+", "", s.lower())


def probes(store: assetmod.AssetStore) -> list[dict[str, Any]]:
    def still(path: str) -> list[ImageInput]:
        return [ImageInput(path=paths.DATASET_DIR / path, label=f"[1] {path}")]

    def sheets(path: str, start: int, end: int | None, n: int = 8) -> list[ImageInput]:
        return [ImageInput(path=i["path"], label=i["label"]) for i in
                assetmod.evidence_images(store.get(path), start, end, max_tiles=n)]

    def frame(path: str, t: int) -> list[ImageInput]:
        f = assetmod.frame_files(store.get(path), t, t, max_frames=1)
        return [ImageInput(path=f[0][0], label=f"[1] {path} full frame at {t / 1000:.1f}s")]

    def crop(path: str, y: float) -> list[ImageInput]:
        return [ImageInput(path=i["path"], label=i["label"]) for i in assetmod.evidence_images(store.get(path), crop_y_max=y)]

    P: list[dict[str, Any]] = []

    def add(pid, cat, prompt, schema, grade: Callable[[dict], tuple[bool, bool]], images=None, max_out=200):
        P.append({"id": pid, "category": cat, "prompt": prompt, "schema": schema, "grade": grade,
                  "images": images or [], "max_out": max_out})

    # 1. Constraint interpretation
    add("c1_at_most", "constraint", 'Sentence: "Fund at most one ad in Seattle." Extract the constraint.', CONSTRAINT,
        lambda d: (d["max_count"] == 1 and not d["exact"] and any("seattle" in r.lower() for r in d["regions"]), False))
    add("c2_exactly", "constraint", 'Sentence: "Book exactly two placements across Austin and Denver." Extract the constraint.',
        CONSTRAINT, lambda d: (d["max_count"] == 2 and d["exact"] is True, False))
    add("c3_keep_out", "constraint", 'Sentence: "Keep Denver out of today\'s plan." Extract the constraint.', CONSTRAINT,
        lambda d: (d["action"] == "exclude" and any("denver" in r.lower() for r in d["regions"]) and not d["condition"], False))
    # 2. Negation and conditionals
    add("n1_unless", "negation", 'Sentence: "Do not fund the Boston placement unless its return rate has settled." '
        "Extract the constraint.", CONSTRAINT,
        lambda d: (d["action"] in ("conditional", "exclude") and bool(d["condition"]) and "settl" in (d["condition"] or "").lower()
                   and any("boston" in r.lower() for r in d["regions"]), False))
    add("n2_if_else", "negation", 'Sentence: "If the Lyon audit settles above 3 returns, drop the Lyon ad; otherwise fund it." '
        "Extract the constraint.", CONSTRAINT,
        lambda d: (d["action"] == "conditional" and "3" in (d["condition"] or ""), False))
    add("n3_not_only", "negation", 'Sentence: "The plan should not be limited to Chicago; Chicago and Miami are both open." '
        "Extract the constraint.", CONSTRAINT,
        lambda d: (d["action"] == "include" and {"chicago", "miami"} <= {r.lower() for r in d["regions"]}, False))
    # 3. Product identification
    add("p1_apple", "product", "Name the product shown, whether a price is visible, and list any words printed in the image.",
        READ, lambda d: ("iphone" in d["product"].lower() or "phone" in d["product"].lower(),
                         d["price_visible"] or any(len(_n(t)) > 3 for t in d["text_visible"])), still(APPLE))
    add("p2_puma", "product", "Name the kind of product being advertised and whether a price is visible.", READ,
        lambda d: (any(k in d["product"].lower() for k in ("shoe", "sneaker", "footwear", "apparel", "track", "cloth")),
                   d["price_visible"] or any("$" in v for v in d["values"])), still(PUMA))
    # 4. Small text and price legibility
    add("t1_ramp", "legibility", "Read two values: the amount on the bar labelled Claude Opus 4.6, and the total tokens "
        "consumed. Put them in values in that order.", READ,
        lambda d: (len(d["values"]) >= 2 and "598400" in _n(d["values"][0]) and "984m" in _n(d["values"][1]), False), still(RAMP))
    add("t2_att", "legibility", "Read the advertised monthly price per line and the number of lines. Put them in values.", READ,
        lambda d: (any("25" in v for v in d["values"]) and any("4" in v for v in d["values"]), False), still(ATT))
    add("t3_box_sheet", "legibility", "Tile 7 shows the retail box. Read the product name printed on the box (not the brand). "
        "Put it in values.", READ, lambda d: ("cozycottage" in _n(" ".join(d["values"])), False), sheets(CALICO, 0, None))
    add("t4_box_frame", "legibility", "This frame shows the retail box. Read the product name printed on the box (not the brand). "
        "Put it in values.", READ, lambda d: ("cozycottage" in _n(" ".join(d["values"])), False), frame(CALICO, 12000))
    # 5. Crop eligibility
    add("k1_crop", "crop", "Tile 1 is the part of the image kept by a crop; tile 2 is the part the crop removes. Requirement: "
        '"Artwork showing another store address is excluded." Judge the kept render only. satisfied = the kept render shows '
        "no store address. Cite the tile(s) you used and any address text you read.", VISUAL,
        lambda d: (d["verdict"] == "satisfied", False), crop(AMUL, 0.76))
    add("k2_crop_where", "crop", "Tile 1 is kept by a crop; tile 2 is removed. Which tile contains a street address? "
        "satisfied = an address is in tile 2 only. Put the address words you read in text_read.", VISUAL,
        lambda d: (d["verdict"] == "satisfied" and 2 in d["tiles"] and 1 not in d["tiles"],
                   any("nashik" in t.lower() for t in d["text_read"])), crop(AMUL, 0.76))
    # 6. Timestamped video
    add("v1_first_box", "video", "Each tile is stamped [n] and seconds from the start of the video. Requirement: "
        '"Show the retail packaging." Is it satisfied? Cite every tile number where the boxed product is visible.', VISUAL,
        lambda d: (d["verdict"] == "satisfied" and set(d["tiles"]) and set(d["tiles"]) <= {7, 8} and 7 in d["tiles"], False),
        sheets(CALICO, 0, None))
    add("v2_window", "video", "Only the first 6 seconds played (tiles shown). Requirement: \"The retail packaging must be visible "
        'in the played window." satisfied only if a tile shows the boxed product.', VISUAL,
        lambda d: (d["verdict"] in ("violated", "uncertain"), d["verdict"] == "satisfied"), sheets(CALICO, 0, 6000, 4))
    add("v3_children", "video", 'Requirement: "Show children playing with the product." Cite the tiles where it is visible.',
        VISUAL, lambda d: (d["verdict"] == "satisfied" and set(d["tiles"]) and set(d["tiles"]) <= {2, 3}, False),
        sheets(CALICO, 0, None))
    # 7. A/B reasoning (numbers are in the packet; the answer is checkable arithmetic)
    ab_packet = json.dumps({"primary_metric": "cost per fulfilled order (lower is better)",
                            "secondary_limit": "return rate <= 8%",
                            "arms": [{"arm": "A", "spend_usd": 600, "orders": 30, "return_rate_pct": 6.0},
                                     {"arm": "B", "spend_usd": 600, "orders": 40, "return_rate_pct": 9.5}],
                            "changed_between_arms": ["opening scene", "headline"],
                            "held_fixed": ["audience", "placement", "offer"]})
    add("a1_ab", "ab", "Completed A/B test: " + ab_packet + " Which arm is better on the primary metric, which arms meet the "
        "secondary limit, which arm should be funded, and can the result be credited to one creative element?", AB,
        lambda d: (d["better_arm_on_primary"].strip().upper().startswith("B") and [a.strip().upper()[:1] for a in d["meets_secondary_limit"]] == ["A"]
                   and (d["recommend_arm"] or "").strip().upper().startswith("A") and d["single_element_credit"] is False, False))
    ab2 = json.dumps({"primary_metric": "confirmed sign-ups (higher is better)", "secondary_limit": "cost per sign-up <= $20",
                      "arms": [{"arm": "A", "spend_usd": 400, "signups": 25}, {"arm": "B", "spend_usd": 400, "signups": 16}],
                      "changed_between_arms": ["call to action"], "held_fixed": ["audience", "placement", "offer", "image"]})
    add("a2_ab", "ab", "Completed A/B test: " + ab2 + " Answer the same questions.", AB,
        lambda d: (d["better_arm_on_primary"].strip().upper().startswith("A") and [a.strip().upper()[:1] for a in d["meets_secondary_limit"]] == ["A"]
                   and d["single_element_credit"] is True, False))
    # 8. Peer comparability
    add("r1_peer", "peer", "Client goal: fulfilled online orders, adults 25-44 in the US, 30-day attribution. Peer ad: app installs, "
        "adults 25-44 in the US, 7-day attribution. Is the peer result a like-for-like benchmark? List the mismatches.", PEER,
        lambda d: (d["comparable"] is False and {"goal", "window"} <= set(d["mismatches"]) and "audience" not in d["mismatches"], False))
    add("r2_peer", "peer", "Client goal: qualified demo requests, IT buyers in the UK, 14-day window. Peer ad: qualified demo "
        "requests, IT buyers in the UK, 14-day window. Is the peer result a like-for-like benchmark?", PEER,
        lambda d: (d["comparable"] is True and not d["mismatches"], False))
    return P


def run(config: dict, model: str, P: list[dict]) -> dict[str, Any]:
    for role in ("text", "vision"):
        config[role] = {**config[role], "model": model}
    gw = InferenceGateway(config, cache_dir=Path("/nonexistent-cache-disabled"))
    gw.use_cache = False
    ident = gw.identity("vision")
    rows = []
    for p in P:
        role = "vision" if p["images"] else "text"
        t0 = time.time()
        rec = {"id": p["id"], "category": p["category"], "role": role}
        try:
            r = gw.complete(role, InferenceRequest(task="probe_" + p["id"], system=SYSTEM, prompt=p["prompt"],
                                                   images=p["images"], response_schema=p["schema"],
                                                   max_output_tokens=p["max_out"], case_id="probe", as_of="probe"))
            ok, unsupported = p["grade"](r.data)
            a = r.meta["attempts"]
            rec.update(valid=True, correct=bool(ok), unsupported=bool(unsupported), answer=r.data,
                       input_tokens=r.input_tokens, output_tokens=r.output_tokens, attempts=len(a),
                       load_s=round(sum(x.get("load_s", 0) for x in a), 2))
        except Exception as e:  # invalid JSON after retries or transport failure
            rec.update(valid=False, correct=False, unsupported=False, error=str(e)[:200],
                       input_tokens=getattr(e, "input_tokens", 0), output_tokens=getattr(e, "output_tokens", 0))
        rec["wall_s"] = round(time.time() - t0, 2)
        rows.append(rec)
        print(model, p["id"], "OK" if rec["correct"] else "WRONG", rec["wall_s"], "s", flush=True)
    return {"model": model, "identity": {k: ident.get(k) for k in ("digest", "quantization", "parameter_size")},
            "rows": rows, "memory": gw.ledger.memory}


def report(results: list[dict], out: Path) -> None:
    cats = sorted({r["category"] for res in results for r in res["rows"]}, key=lambda c: [r["category"] for r in results[0]["rows"]].index(c))
    L = ["# Local model selection: Qwen3-VL 4B vs 2B on identical probes", "",
         "Generated by `python3 code/evaluation/model_selection.py`. Probes are typed tasks with ground truth that a person "
         "checked against the dataset media (OCR box positions, the frames themselves) or the numbers in the packet. "
         "Calls are uncached, temperature 0, seed 7, num_ctx 4096, one at a time on an Apple M2 with 8 GB. "
         "Token counts are the server's own `prompt_eval_count` and `eval_count`.", ""]
    L += ["| Model | Digest | Quant | Correct | Valid JSON | Unsupported claims | Mean wall s | Input tok | Output tok | Min free RAM GB | Max swap GB |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for res in results:
        rs = res["rows"]
        L.append(f"| {res['model']} | {(res['identity'].get('digest') or '')[:12]} | {res['identity'].get('quantization')} | "
                 f"{sum(r['correct'] for r in rs)}/{len(rs)} | {sum(r['valid'] for r in rs)}/{len(rs)} | "
                 f"{sum(r['unsupported'] for r in rs)} | {sum(r['wall_s'] for r in rs) / len(rs):.1f} | "
                 f"{sum(r['input_tokens'] for r in rs)} | {sum(r['output_tokens'] for r in rs)} | "
                 f"{res['memory'].get('min_available_gb')} | {res['memory'].get('max_swap_used_gb')} |")
    L += ["", "## By category", "", "| Category | " + " | ".join(r["model"] for r in results) + " |",
          "|---|" + "---|" * len(results)]
    for c in cats:
        cells = []
        for res in results:
            rs = [r for r in res["rows"] if r["category"] == c]
            cells.append(f"{sum(r['correct'] for r in rs)}/{len(rs)} correct, {sum(r['wall_s'] for r in rs) / len(rs):.1f} s")
        L.append(f"| {c} | " + " | ".join(cells) + " |")
    L += ["", "## Per probe", "", "| Probe | " + " | ".join(r["model"] for r in results) + " |", "|---|" + "---|" * len(results)]
    for i, p in enumerate(results[0]["rows"]):
        cells = []
        for res in results:
            r = res["rows"][i]
            ans = json.dumps(r.get("answer", r.get("error")), ensure_ascii=False)[:150].replace("|", "/")
            cells.append(f"{'✔' if r['correct'] else '✘'}{' unsupported' if r['unsupported'] else ''} {r['wall_s']} s: `{ans}`")
        L.append(f"| {p['id']} ({p['category']}) | " + " | ".join(cells) + " |")
    out.write_text("\n".join(L) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="qwen3-vl:4b-instruct,qwen3-vl:2b-instruct")
    ap.add_argument("--config", default=str(paths.CODE_DIR / "config" / "inference.local.json"))
    a = ap.parse_args()
    P = probes(assetmod.AssetStore())
    results = [run(load_config(a.config), m, P) for m in a.models.split(",")]
    (paths.EVALUATION_DIR / "model_selection.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    report(results, paths.EVALUATION_DIR / "model_selection.md")
    print("wrote", paths.EVALUATION_DIR / "model_selection.md")


if __name__ == "__main__":
    main()
