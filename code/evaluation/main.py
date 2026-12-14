"""Evaluator for the campaign agent.

    python3 code/evaluation/main.py            # evaluates ./output.csv + code/traces/scored
    python3 code/evaluation/main.py --skip-sample

It checks three things per case, from retrieval to decision:

* Evidence - the brief and the case's scopes were retrieved, post-cutoff
  records were hidden, and every cited source exists and is dated on or
  before the cutoff.
* Reasoning - each reported metric is recomputed here with independent SQL
  (latest snapshot at the cutoff, pooled per ad and scope) and compared.
  Proposed tests are checked for cost fields when the request prices them.
* Decision - allocations use eligible scopes and ads that ran there, respect
  the scope cap and the latest effective ad limit, fund only pairs whose
  recomputed secondary metric meets the limit, and reconcile to the budget.

It also replays the sample requests against the worked plans, and reports
which cases still need a language or vision model (from the traces).
Outputs: evaluation/evaluation.md, evaluation/usage_report.md,
evaluation/benchmark_summary.json.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from agent import paths  # noqa: E402
from agent.output import check_row, read_csv  # noqa: E402
from agent.store import EvidenceStore, load_requests  # noqa: E402
import checks  # noqa: E402  (independent checks; no agent decision modules)
import model_checks  # noqa: E402  (independent checks of model-derived content)

TOL = 0.011


# -- independent recomputation -------------------------------------------------
class Recompute:
    def __init__(self, store: EvidenceStore):
        self.s = store

    def pair(self, req: dict, ad_id: str, scope_id: str) -> dict:
        as_of = req["as_of"]
        ds = self.s.q("SELECT delivery_id, spend_usd FROM delivery_report.delivery_report "
                      "WHERE ad_id=? AND scope_id=? AND delivery_date<=?", (ad_id, scope_id, as_of))
        spend = sum(d["spend_usd"] for d in ds)
        outcomes, o_pending = 0, False
        num = den = 0
        s_status = "confirmed"
        for d in ds:
            # Operational exports (rolling, repeated submissions) are not qualifying counts.
            o = self.s.q("SELECT count FROM outcome_reports.outcome_reports WHERE delivery_id=? AND event=? AND reported_on<=? "
                         "AND NOT (lower(ifnull(measurement_definition,'')) LIKE '%operational dashboard%' "
                         "OR lower(ifnull(measurement_definition,'')) LIKE '%includes repeated%') "
                         "ORDER BY reported_on DESC, report_id DESC LIMIT 1", (d["delivery_id"], req["success_event"], as_of))
            if not o or o[0]["count"] is None:
                o_pending = True
            else:
                outcomes += o[0]["count"]
            sec = self.s.q("SELECT metric, numerator, denominator FROM secondary_reports.secondary_reports WHERE delivery_id=? "
                           "AND metric=? AND reported_on<=? ORDER BY reported_on DESC, report_id DESC LIMIT 1",
                           (d["delivery_id"], req["secondary_metric"], as_of))
            if not sec or sec[0]["numerator"] is None:
                if s_status != "unavailable":
                    s_status = "pending" if sec else "unavailable"
                continue
            num += sec[0]["numerator"]
            den += sec[0]["denominator"]
        rate = None
        if s_status == "confirmed" and den:
            rate = 100.0 * num / den
        lim = float(req["secondary_limit_pct"])
        meets = None if rate is None else (rate <= lim + 1e-9 if req["secondary_operator"] == "<=" else rate >= lim - 1e-9)
        return {"spend": spend, "outcomes": None if o_pending else outcomes, "rate": rate, "meets": meets, "n": len(ds)}

    def ad_cap(self, req: dict, ad_id: str, scope_id: str) -> float | None:
        rows = self.s.q("SELECT max_spend_usd FROM ad_limits.ad_limits WHERE ad_id=? AND scope_id=? AND reported_on<=? "
                        "AND effective_on<=? ORDER BY effective_on DESC, reported_on DESC, limit_id DESC LIMIT 1",
                        (ad_id, scope_id, req["as_of"], req["as_of"]))
        return rows[0]["max_spend_usd"] if rows else None


def _close(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= TOL


# -- per-case review -------------------------------------------------------------
def review_case(req: dict, raw: dict, trace: dict | None, store: EvidenceStore, rc: Recompute) -> dict:
    findings = {"evidence": [], "reasoning": [], "decision": [], "semantic": [], "gaps": []}
    contract = check_row(raw, req, store)
    for p in contract:
        bucket = "evidence" if p.startswith("evidence") else "decision"
        findings[bucket].append(p)

    # Evidence retrieval from the trace
    if trace is None:
        findings["evidence"].append("no trace")
    else:
        tools = [t["tool"] for t in trace.get("retrieval", [])]
        for needed in ("get_brief", "get_case_scopes", "get_deliveries", "get_outcome_reports", "get_secondary_reports"):
            if needed not in tools:
                findings["evidence"].append(f"trace lacks {needed}")
        if trace.get("brief") is None:
            findings["evidence"].append("campaign brief not found")

    # Reasoning: recompute every reported metric
    dm = json.loads(raw["decision_metrics_json"])
    mismatches = 0
    for e in dm:
        ad, sid = e["ad_variant_id"], e["scope"]["scope_id"]
        x = rc.pair(req, ad, sid)
        if x["n"] == 0:
            findings["reasoning"].append(f"{ad}/{sid}: metric reported but no visible delivery")
            continue
        if not _close(e.get("spend_usd"), x["spend"]):
            mismatches += 1
            findings["reasoning"].append(f"{ad}/{sid}: spend {e.get('spend_usd')} vs {x['spend']}")
        if e.get("qualifying_outcomes") != x["outcomes"]:
            mismatches += 1
            findings["reasoning"].append(f"{ad}/{sid}: outcomes {e.get('qualifying_outcomes')} vs {x['outcomes']}")
        if req["objective"] == "cost_per_outcome" and x["outcomes"]:
            if not _close(e["primary"]["value"], x["spend"] / x["outcomes"]):
                mismatches += 1
                findings["reasoning"].append(f"{ad}/{sid}: cost per outcome {e['primary']['value']} vs {x['spend'] / x['outcomes']:.2f}")
        sec = e["secondary"]
        if sec.get("status") == "worst_case_bound":
            wc = checks.worst_case(store, req, e)
            if wc != "ok":
                mismatches += 1
                findings["reasoning"].append(wc or f"{ad}/{sid}: worst-case status without a worst-case rule in the request")
            continue
        # the reported rate is a 2-dp rounding of the exact rate: it must lie within half a unit of the last place
        if x["rate"] is not None and (sec.get("value") is None or abs(float(sec["value"]) - x["rate"]) > 0.005 + 1e-9):
            mismatches += 1
            findings["reasoning"].append(f"{ad}/{sid}: secondary {sec['value']} vs {x['rate']:.2f}")
        if sec["meets_limit"] != x["meets"] and sec["status"] != "partial_window":
            mismatches += 1
            findings["reasoning"].append(f"{ad}/{sid}: meets_limit {sec['meets_limit']} vs {x['meets']}")
    cmps = json.loads(raw["comparisons_json"])
    for c in cmps:
        if c.get("status") == "proposed" and trace and trace["constraints"].get("test_min_media_per_arm_usd") is not None:
            for k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget"):
                if k not in c:
                    findings["reasoning"].append(f"proposed test lacks {k}")
    unalloc_f = float(raw["unallocated_budget_usd"]) if raw.get("unallocated_budget_usd") not in (None, "") else 0.0
    n, s = checks.test_checks(store, req, cmps, unalloc_f)
    findings["reasoning"] += n
    findings["semantic"] += s
    n, s = checks.comparison_checks(store, req, cmps)
    findings["reasoning"] += n
    findings["semantic"] += s
    findings["semantic"] += checks.asked_items(req, raw, store)

    # Decision: every funded pair must be supported
    allocs_all = json.loads(raw["allocations_json"])
    n, s = checks.creative_checks(store, req, allocs_all, trace)
    findings["decision"] += n
    findings["semantic"] += s
    findings["decision"] += checks.shared_cap_violation(store, req, allocs_all)
    findings["decision"] += checks.block_net_value(store, req, allocs_all)
    findings["evidence"] += checks.citation_scope(store, req, json.loads(raw["evidence_refs_json"]))
    mc = model_checks.review(store, req, raw, trace)  # model-derived content must trace to the evidence
    findings["decision"] += mc["decision"]
    findings["semantic"] += mc["semantic"]
    bound_ok = {e["ad_variant_id"] + "/" + e["scope"]["scope_id"] for e in dm
                if e["secondary"].get("status") == "worst_case_bound" and checks.worst_case(store, req, e) == "ok"
                and e["secondary"].get("meets_limit")}
    for a in allocs_all:
        ad, sid, amt = a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])
        x = rc.pair(req, ad, sid)
        if f"{ad}/{sid}" in bound_ok:
            pass
        elif x["meets"] is not True:
            findings["decision"].append(f"{ad}/{sid} funded but its secondary metric is {x['rate']} ({x['meets']})")
        if x["outcomes"] in (None, 0):
            findings["decision"].append(f"{ad}/{sid} funded without settled qualifying outcomes")
        cap = rc.ad_cap(req, ad, sid)
        if cap is not None and amt > cap + 1e-6:
            findings["decision"].append(f"{ad}/{sid} ${amt} above ad limit ${cap}")
        if trace and trace["constraints"].get("min_confirmed_outcomes") and (x["outcomes"] or 0) < trace["constraints"]["min_confirmed_outcomes"]:
            findings["decision"].append(f"{ad}/{sid} funded below the requested minimum outcomes")

    # Single-block requests: at most one allocation, at exactly a signed block price.
    if trace and any("block $" in " ".join(c.get("cap_sources") or []) for c in trace.get("candidates", [])):
        allocs = json.loads(raw["allocations_json"])
        if len(allocs) > 1:
            findings["decision"].append("more than one block booked")
        for a in allocs:
            price = rc.ad_cap(req, a["ad_variant_id"], a["scope"]["scope_id"])
            if price is None or abs(float(a["allocation_usd"]) - price) > 0.005:
                findings["decision"].append(f"block allocation ${a['allocation_usd']} differs from the signed block price {price}")

    # Capability gaps (what the deterministic run could not settle)
    if trace:
        caps = trace.get("capabilities", {})
        findings["gaps"] = caps.get("llm_reasons", []) + caps.get("vision_reasons", [])
        tier = caps.get("tier", "unknown")
    else:
        tier = "unknown"
    if trace:
        un_alloc = [i for i in trace.get("manifest", []) if i["status"] == "unresolved" and i["affects"] == "allocation"]
        un_other = [i for i in trace.get("manifest", []) if i["status"] == "unresolved" and i["affects"] != "allocation"]
    else:
        un_alloc, un_other = [], []
    hard = findings["evidence"] + findings["reasoning"] + findings["decision"]
    numerical = "FAIL" if hard else "PASS"
    if findings["semantic"]:
        semantic = "FAIL"
    elif un_alloc:
        semantic = "OPEN_ALLOCATION"      # an unresolved requirement could still change the allocation
    elif un_other:
        semantic = "OPEN_EXPLANATION"     # allocation settled; wording/creative/test design still open
    else:
        semantic = "COMPLETE"
    verdict = "FAIL" if hard or findings["semantic"] else ("PASS" if semantic == "COMPLETE" else "PASS_WITH_GAPS")
    return {"case_id": req["case_id"], "verdict": verdict, "numerical": numerical, "semantic": semantic,
            "open_allocation_items": len(un_alloc), "open_other_items": len(un_other), "tier": tier, "findings": findings,
            "allocated": round(sum(float(a["allocation_usd"]) for a in json.loads(raw["allocations_json"])), 2),
            "unallocated": raw["unallocated_budget_usd"], "metric_mismatches": mismatches}


# -- sample regression -------------------------------------------------------------
def sample_regression(store: EvidenceStore, out: Path | None = None) -> dict:
    """Compare a sample-split output with the worked plans; regenerate the deterministic one when no file is given."""
    if out is None:
        out = paths.CODE_DIR / "runs" / "sample_output.csv"
        subprocess.run([sys.executable, str(paths.CODE_DIR / "main.py"), "--split", "sample", "--out", str(out)],
                       check=True, stdout=subprocess.DEVNULL)
    _, ours = read_csv(out)
    _, gold = read_csv(paths.SAMPLE_OUTPUT)
    ours_by = {r["case_id"]: r for r in ours}
    res = Counter()
    details = []
    for g in gold:
        o = ours_by.get(g["case_id"])
        if o is None:
            details.append({"case_id": g["case_id"], "missing": True})
            continue
        ga = sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(g["allocations_json"]))
        oa = sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(o["allocations_json"]))
        res["cases"] += 1
        res["alloc_exact"] += ga == oa
        res["unalloc_exact"] += abs(float(g["unallocated_budget_usd"]) - float(o["unallocated_budget_usd"])) < 0.005
        gdm = {(e["ad_variant_id"], e["scope"]["scope_id"]): e for e in json.loads(g["decision_metrics_json"])}
        odm = {(e["ad_variant_id"], e["scope"]["scope_id"]): e for e in json.loads(o["decision_metrics_json"])}
        for k, ge in gdm.items():
            res["dm_gold"] += 1
            oe = odm.get(k)
            if not oe:
                continue
            res["dm_found"] += 1
            res["dm_primary_ok"] += _close(ge["primary"]["value"], oe["primary"]["value"]) and ge["primary"]["status"] == oe["primary"]["status"]
            res["dm_secondary_ok"] += (_close(ge["secondary"]["value"], oe["secondary"]["value"])
                                       and ge["secondary"]["status"] == oe["secondary"]["status"]
                                       and ge["secondary"]["meets_limit"] == oe["secondary"]["meets_limit"])
        res["dm_extra"] += len(set(odm) - set(gdm))
        gev = {e["source_id"] for e in json.loads(g["evidence_refs_json"])}
        oev = {e["source_id"] for e in json.loads(o["evidence_refs_json"])}
        res["ev_gold"] += len(gev)
        res["ev_recalled"] += len(gev & oev)
        gc = json.loads(g["comparisons_json"])
        oc = json.loads(o["comparisons_json"])
        for st in ("analyzed", "proposed"):
            gn = sum(1 for c in gc if c["status"] == st)
            on = sum(1 for c in oc if c["status"] == st)
            res[f"cmp_{st}_gold"] += gn
            res[f"cmp_{st}_hit"] += min(gn, on)
            res[f"cmp_{st}_extra"] += max(on - gn, 0)
        res["creative_gold_cases"] += bool(json.loads(g["creative_recommendations_json"]))
        res["creative_hit_cases"] += bool(json.loads(g["creative_recommendations_json"])) and bool(json.loads(o["creative_recommendations_json"]))
        if ga != oa:
            details.append({"case_id": g["case_id"], "gold": ga, "ours": oa})
    return {"counts": dict(res), "alloc_mismatches": details}


# -- reports --------------------------------------------------------------------------
def usage_report_lines(run_summary: dict) -> list[str]:
    """Usage report from the run summary that produced the CSV: measured server token counts, never estimates."""
    usage = run_summary.get("usage", {})
    n = max(usage.get("requests", 0) or run_summary.get("requests", 0), 1)
    rows = usage.get("rows", [])
    real = [r for r in rows if r.get("real_inference")]
    u = ["# Usage report", "",
         f"Run: `{run_summary.get('output', 'output.csv')}`, split `{run_summary.get('split', '?')}`, {n} requests, "
         f"{run_summary.get('seconds', '?')} s wall clock. Run fingerprint `{run_summary.get('run_fingerprint', 'n/a')}`.", ""]
    resumed = run_summary.get("resumed_cases") or usage.get("resumed") or 0
    if resumed:
        u += [f"{resumed if isinstance(resumed, int) else len(resumed)} cases were reused from an earlier pass with the same "
              "fingerprint (`--resume`). Their calls and tokens, from each case's stored usage delta, are a separate row "
              "and are added to the totals; the per-task table covers only the final pass.", ""]
    ident = run_summary.get("identity") or {}
    if ident:
        u += ["## Models", "", "| role | provider | server | model | digest | quantization | parameters |", "|---|---|---|---|---|---|---|"]
        for role, i in sorted(ident.items()):
            if isinstance(i, dict):
                u.append(f"| {role} | {i.get('provider')} (local, 127.0.0.1) | {i.get('server_version')} | {i.get('model')} | "
                         f"{str(i.get('digest', ''))} | {i.get('quantization')} | {i.get('parameter_size')} |")
        u.append("")
    u += ["## Calls and tokens", "",
          "Token counts are the server's own `prompt_eval_count` (input, images included) and `eval_count` (output) for "
          "every attempt, failed attempts included. Cache hits are answers re-read from the on-disk cache; their tokens "
          "are listed apart and not added to the totals.", "",
          "| role | provider | model | real inference | calls | succeeded | failed | cache hits | images | input tokens | output tokens "
          "| cache-hit tokens (in/out) | wall s | cost (USD) |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    tot = Counter()
    for r in rows:
        u.append(f"| {r['role']} | {r['provider'].split(':')[-1]} | {r['model']} | {'yes' if r.get('real_inference') else 'no'} | "
                 f"{r['calls']} | {r.get('succeeded', '?')} | {r.get('failed', '?')} | {r['cache_hits']} | {r.get('images', 0)} | "
                 f"{r['input_tokens']} | {r['output_tokens']} | {r.get('cache_hit_input_tokens', 0)}/{r.get('cache_hit_output_tokens', 0)} | "
                 f"{r.get('wall_seconds', 0):.0f} | {0.0 if r['cost_usd'] is None else r['cost_usd']:.4f} |")
        if r.get("real_inference"):
            for k in ("calls", "succeeded", "failed", "cache_hits", "images", "input_tokens", "output_tokens"):
                tot[k] += r.get(k, 0) or 0
            tot["cost"] += r["cost_usd"] or 0.0
            tot["wall"] += r.get("wall_seconds", 0) or 0
    prior = usage.get("resumed") or {}
    if prior:
        u.append(f"| all | earlier passes (resumed) | as above | yes | {prior.get('calls', 0):.0f} | "
                 f"{prior.get('calls', 0) - prior.get('failed', 0):.0f} | {prior.get('failed', 0):.0f} | {prior.get('cache_hits', 0):.0f} | "
                 f"{prior.get('images', 'n/a')} | {prior.get('input_tokens', 0):.0f} | {prior.get('output_tokens', 0):.0f} | n/a | {prior.get('wall_seconds', 0):.0f} | 0.0000 |")
        for k_src, k_dst in (("calls", "calls"), ("failed", "failed"), ("cache_hits", "cache_hits"), ("input_tokens", "input_tokens"),
                             ("output_tokens", "output_tokens"), ("wall_seconds", "wall"), ("images", "images")):
            tot[k_dst] += prior.get(k_src, 0) or 0
        tot["succeeded"] += (prior.get("calls", 0) or 0) - (prior.get("failed", 0) or 0)
    if not rows:
        u.append("| - | none | - | - | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0/0 | 0 | 0.0000 |")
    u += ["", f"Cache misses sent for inference in this process: {sum(r['calls'] for r in rows)}. "
          f"Transport retries: {sum(r.get('retries',0) for r in rows)}. Resumed cases: {run_summary.get('resumed_cases',0)}."]
    total = tot["input_tokens"] + tot["output_tokens"]
    u += ["", "## Totals (real local inference only)", "",
          f"- Model calls: {tot['calls']} ({tot['succeeded']} succeeded, {tot['failed']} failed after bounded retries; "
          f"{tot['cache_hits']} further answers served from cache)",
          f"- Total tokens: {total} (input {tot['input_tokens']}, output {tot['output_tokens']}); image inputs on successful fresh calls: {tot['images']}"
          + (" (resumed cases from an older pass did not record images)" if prior.get("calls") and "images" not in prior else ""),
          f"- Average tokens per request: {total / n:.1f} over {n} requests",
          f"- Model time: {tot['wall']:.0f} s ({tot['wall'] / n:.1f} s per request)",
          f"- API cost: ${tot['cost']:.4f} total, ${tot['cost'] / n:.6f} per request. The models run locally through Ollama "
          "with open weights; no API, cloud model or paid service was called and no credential was used.",
          "- Not priced: the local machine's electricity and hardware wear (Apple M2, 8 GB unified memory).", ""]
    bt = usage.get("by_task", {})
    if bt:
        u += ["## By task", "", "| task | role | calls | succeeded | failed | cache hits | images | input tokens | output tokens | wall s |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        for k, v in sorted(bt.items()):
            u.append(f"| {k} | {v.get('role')} | {v.get('calls')} | {v.get('succeeded')} | {v.get('failed')} | {v.get('cache_hits')} | "
                     f"{v.get('images')} | {v.get('input_tokens')} | {v.get('output_tokens')} | {v.get('wall_seconds', 0):.0f} |")
        u.append("")
    mem = usage.get("memory") or {}
    if mem.get("samples"):
        u += ["## Memory", "", f"{mem['samples']} samples during model calls: total {mem.get('total_gb')} GB, minimum available "
              f"{mem.get('min_available_gb')} GB, peak used {mem.get('max_used_pct')}%, peak swap {mem.get('max_swap_used_gb')} GB, "
              f"peak Ollama process RSS {mem.get('max_ollama_rss_gb')} GB.", ""]
    if usage.get("deferred"):
        det = usage.get("deferred_detail", {})
        u += ["## Deferred steps", "", "Requests deferred by the production policy or an unavailable provider. Token figures are estimates "
              "of the requests that would have been sent, not usage.", "",
              "| task | role | calls | unique requests | images | est. input tokens | est. output tokens |", "|---|---|---|---|---|---|---|"]
        for k, v in sorted(usage["deferred"].items()):
            d = det.get(k, {})
            u.append(f"| {k} | {d.get('role', '?')} | {v} | {d.get('unique_requests', '?')} | {d.get('images', '?')} | "
                     f"{d.get('input_tokens_est', '?')} | {d.get('output_tokens_est', '?')} |")
    return u


def write_reports(reviews: list[dict], sample: dict | None, header_ok: bool, coverage: dict, run_summary: dict) -> dict:
    verdicts = Counter(r["verdict"] for r in reviews)
    numerical = Counter(r.get("numerical", "FAIL") for r in reviews)
    semantic = Counter(r.get("semantic", "FAIL") for r in reviews)
    tiers = Counter(r["tier"] for r in reviews)
    gap_kinds = Counter()
    for r in reviews:
        for g in r["findings"]["gaps"]:
            gap_kinds[re.sub(r"ab-test_\d+", "ab-test", g.split(":")[0].split(" (")[0])[:70]] += 1
    lines = ["# Evaluation", "",
             f"Run: `{run_summary.get('output', 'output.csv')}` with inference `{json.dumps(run_summary.get('inference', {}))}`.", "",
             "## Summary", "",
             f"- Header matches the contract: {'yes' if header_ok else 'NO'}",
             f"- Scored case coverage: {coverage['rows']} rows, {coverage['missing']} missing, {coverage['extra']} unexpected, {coverage['duplicates']} duplicated",
             f"- Numerical compliance (contract, cutoff, citations, recomputed metrics, caps, blocks, test cost): "
             + ", ".join(f"{k} {v}" for k, v in sorted(numerical.items())),
             f"- Semantic completeness (creative restrictions verified, asked-for items present, causal claims supported, "
             f"clean pooling, no open requirement): " + ", ".join(f"{k} {v}" for k, v in sorted(semantic.items())),
             f"- Combined verdicts: " + ", ".join(f"{k} {v}" for k, v in sorted(verdicts.items())),
             f"- Capability tier (what the case needs beyond deterministic code): " + ", ".join(f"{k} {v}" for k, v in sorted(tiers.items())),
             "", "Key. Numerical PASS/FAIL: every evidence, recomputation and decision check passes / at least one fails. "
             "Semantic COMPLETE: no open requirement in the case's inference manifest; OPEN_ALLOCATION: an unresolved "
             "requirement could still change the allocation (for example a creative restriction that needs the served media "
             "checked; the plan holds that money); OPEN_EXPLANATION: the allocation is settled but wording, a creative "
             "recommendation or a test design still needs a model; FAIL: an independent completeness check failed. "
             "Combined PASS = numerical PASS and semantic COMPLETE; PASS_WITH_GAPS = numerical PASS with open items; "
             "FAIL otherwise. Mutation tests of these checks: evaluation/mutation_report.md.", ""]
    if gap_kinds:
        lines += ["### Most common gaps", ""] + [f"- {k}: {v} cases" for k, v in gap_kinds.most_common(12)] + [""]
    if sample:
        c = sample["counts"]
        lines += ["## Sample regression (37 worked plans)", "",
                  f"- Allocations exactly equal: {c.get('alloc_exact', 0)}/{c.get('cases', 0)}; unallocated equal: {c.get('unalloc_exact', 0)}/{c.get('cases', 0)}",
                  f"- Decision-metric entries found: {c.get('dm_found', 0)}/{c.get('dm_gold', 0)} (extra entries: {c.get('dm_extra', 0)}); "
                  f"primary value+status equal: {c.get('dm_primary_ok', 0)}; secondary value+status+limit equal: {c.get('dm_secondary_ok', 0)}",
                  f"- Evidence IDs recalled: {c.get('ev_recalled', 0)}/{c.get('ev_gold', 0)}",
                  f"- Completed comparisons reported: {c.get('cmp_analyzed_hit', 0)}/{c.get('cmp_analyzed_gold', 0)} (extra {c.get('cmp_analyzed_extra', 0)}); "
                  f"proposed tests: {c.get('cmp_proposed_hit', 0)}/{c.get('cmp_proposed_gold', 0)} (extra {c.get('cmp_proposed_extra', 0)})",
                  f"- Cases with a creative recommendation where the worked plan has one: {c.get('creative_hit_cases', 0)}/{c.get('creative_gold_cases', 0)}", ""]
        for d in sample["alloc_mismatches"]:
            lines.append(f"  - {d['case_id']}: expected {d.get('gold')} got {d.get('ours')}")
        lines.append("")
    lines += ["## Verdicts per scored case", "",
              "| case_id | verdict | numerical | semantic | open (alloc/other) | needs | allocated | unallocated | findings |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in reviews:
        f = r["findings"]
        hard = f["evidence"] + f["reasoning"] + f["decision"] + f.get("semantic", [])
        note = "; ".join(hard[:3]) if hard else ("; ".join(g[:90] for g in f["gaps"][:2]) if f["gaps"] else "all checks pass")
        note = note.replace("|", "/").replace("\n", " ")
        lines.append(f"| {r['case_id']} | {r['verdict']} | {r.get('numerical', '-')} | {r.get('semantic', '-')} | "
                     f"{r.get('open_allocation_items', 0)}/{r.get('open_other_items', 0)} | {r['tier']} | ${r['allocated']:g} | "
                     f"${r['unallocated']} | {note} |")
    (paths.EVALUATION_DIR / "evaluation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    u = usage_report_lines(run_summary)
    (paths.EVALUATION_DIR / "usage_report.md").write_text("\n".join(u) + "\n", encoding="utf-8")
    summary = {"verdicts": dict(verdicts), "numerical": dict(numerical), "semantic": dict(semantic), "tiers": dict(tiers), "gap_kinds": dict(gap_kinds.most_common()),
               "sample": sample["counts"] if sample else None, "coverage": coverage}
    (paths.EVALUATION_DIR / "benchmark_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", type=Path, default=paths.DEFAULT_OUTPUT)
    ap.add_argument("--traces-dir", type=Path, default=paths.TRACES_DIR / "scored")
    ap.add_argument("--skip-sample", action="store_true")
    a = ap.parse_args()
    store = EvidenceStore()
    rc = Recompute(store)
    requests = load_requests(paths.SCORED_REQUESTS)
    header, rows = read_csv(a.output)
    header_ok = header == paths.OUTPUT_HEADER
    ids = [r["case_id"] for r in rows]
    req_ids = {r["case_id"] for r in requests}
    coverage = {"rows": len(rows), "missing": len(req_ids - set(ids)), "extra": len(set(ids) - req_ids),
                "duplicates": len(ids) - len(set(ids))}
    by_id = {r["case_id"]: r for r in rows}
    reviews = []
    for req in requests:
        raw = by_id.get(req["case_id"])
        if raw is None:
            reviews.append({"case_id": req["case_id"], "verdict": "FAIL", "tier": "unknown", "allocated": 0, "unallocated": "-",
                            "findings": {"evidence": [], "reasoning": [], "decision": ["no output row"], "gaps": []}, "metric_mismatches": 0})
            continue
        tpath = a.traces_dir / f"{req['case_id']}.json"
        trace = json.loads(tpath.read_text(encoding="utf-8")) if tpath.exists() else None
        reviews.append(review_case(req, raw, trace, store, rc))
    summary_path = a.traces_dir / "_run_summary.json"
    run_summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    sample = None if a.skip_sample else sample_regression(store)
    summary = write_reports(reviews, sample, header_ok, coverage, run_summary)
    if run_summary.get("identity",{}).get("vision",{}).get("digest"):
        events = Counter()
        for req in requests:
            for call in json.loads((a.traces_dir / (req["case_id"]+".json")).read_text()).get("inference", []):
                if call.get("status") == "model_failed":
                    events["truncated"] += int("num_predict" in (call.get("error") or ""))
                    events["failed_images"] += call.get("images") or 0
                events["retry"] += int(bool(call.get("recovery")))
                events["policy"] += int(call.get("status") == "deferred_policy")
        report_path=paths.EVALUATION_DIR / "usage_report.md"
        with report_path.open("a",encoding="utf-8") as report:
            report.write(f"\nScored traces record {events['truncated']} truncated responses, {events['retry']} "
                         f"explicit output-cap retries, {events['failed_images']} image inputs on failed tasks, "
                         f"and {events['policy']} deadline-policy deferrals.\n")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
