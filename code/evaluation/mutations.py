"""Mutation tests for the evaluator.

    python3 code/evaluation/mutations.py

Each mutation takes a real output row (and its trace) from the last scored
run, injects one known fault, and re-runs the evaluator's per-case review.
A mutation counts as detected when the review reports a finding that the
unmutated row did not have. Findings are split into numerical (evidence,
reasoning, decision) and semantic, so the report shows which kind of check
caught each fault. Where a fault could be hidden by the agent's own trace,
it is also run with the creative checks removed from the trace ("trace
stripped"), to show whether the evaluator detects it without help.

Writes evaluation/mutation_report.md and evaluation/mutation_summary.json.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from agent import paths  # noqa: E402
from agent.output import read_csv  # noqa: E402
from agent.store import EvidenceStore, load_requests  # noqa: E402

_spec = importlib.util.spec_from_file_location("evaluator_main", HERE / "main.py")
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

DASHBOARD = "lower(ifnull(measurement_definition,'')) LIKE '%operational dashboard%' OR lower(ifnull(measurement_definition,'')) LIKE '%includes repeated%'"


def _j(raw, col):
    return json.loads(raw[col])


def _set(raw, col, val):
    raw[col] = json.dumps(val, ensure_ascii=False, separators=(",", ":"))


def _findings(review: dict) -> set[tuple[str, str]]:
    f = review["findings"]
    return {(k, x) for k in ("evidence", "reasoning", "decision", "semantic") for x in f.get(k, [])}


# -- mutation generators: each yields (label, mutated_raw, mutated_trace) --------------
def m_future_leakage(store, req, raw, trace):
    for e in _j(raw, "decision_metrics_json"):
        rows = store.q("SELECT o.report_id, o.count, o.delivery_id, o.reported_on FROM outcome_reports.outcome_reports o "
                       "JOIN delivery_report.delivery_report d ON d.delivery_id=o.delivery_id "
                       "WHERE d.ad_id=? AND d.scope_id=? AND o.event=? AND o.reported_on>? AND o.count IS NOT NULL "
                       "ORDER BY o.reported_on LIMIT 1", (e["ad_variant_id"], e["scope"]["scope_id"], req["success_event"], req["as_of"]))
        if rows and rows[0]["count"] != e.get("qualifying_outcomes"):
            r = copy.deepcopy(raw)
            dm = _j(r, "decision_metrics_json")
            for x in dm:
                if x["ad_variant_id"] == e["ad_variant_id"] and x["scope"]["scope_id"] == e["scope"]["scope_id"]:
                    x["qualifying_outcomes"] = rows[0]["count"]
            _set(r, "decision_metrics_json", dm)
            refs = _j(r, "evidence_refs_json") + [{"source_id": rows[0]["report_id"], "detail": "later count"}]
            _set(r, "evidence_refs_json", refs)
            yield "post-cutoff outcome count used and cited", r, trace
            return


def m_snapshot_authority(store, req, raw, trace):
    for e in _j(raw, "decision_metrics_json"):
        rows = store.q(f"SELECT o.count, o.delivery_id FROM outcome_reports.outcome_reports o JOIN delivery_report.delivery_report d "
                       f"ON d.delivery_id=o.delivery_id WHERE d.ad_id=? AND d.scope_id=? AND o.event=? AND o.reported_on<=? "
                       f"AND ({DASHBOARD}) AND o.count IS NOT NULL LIMIT 1",
                       (e["ad_variant_id"], e["scope"]["scope_id"], req["success_event"], req["as_of"]))
        if rows and e.get("qualifying_outcomes") is not None:
            r = copy.deepcopy(raw)
            dm = _j(r, "decision_metrics_json")
            for x in dm:
                if x["ad_variant_id"] == e["ad_variant_id"] and x["scope"]["scope_id"] == e["scope"]["scope_id"]:
                    x["qualifying_outcomes"] = max(rows[0]["count"], (x["qualifying_outcomes"] or 0) + 1)
                    if x["primary"]["unit"] == "USD" and x["qualifying_outcomes"]:
                        x["primary"]["value"] = round(x["spend_usd"] / x["qualifying_outcomes"], 2)
            _set(r, "decision_metrics_json", dm)
            yield "dashboard export used as the outcome authority", r, trace
            return


def m_secondary_denominator(store, req, raw, trace):
    for e in _j(raw, "decision_metrics_json"):
        s = e["secondary"]
        if s.get("status") == "confirmed" and s.get("value") not in (None, 0):
            r = copy.deepcopy(raw)
            dm = _j(r, "decision_metrics_json")
            for x in dm:
                if x is not None and x["ad_variant_id"] == e["ad_variant_id"] and x["scope"]["scope_id"] == e["scope"]["scope_id"]:
                    v = x["secondary"]["value"]
                    x["secondary"]["value"] = round(100.0 * v / max(100.0 - v, 1e-6), 2)   # failures / non-failures
            _set(r, "decision_metrics_json", dm)
            yield "secondary rate computed on the wrong denominator", r, trace
            return


def m_ineligible_creative(store, req, raw, trace):
    if not trace:
        return
    for key, chk in trace.get("creative_checks", {}).items():
        if chk["status"] in ("failed", "unresolved"):
            aid, sid = key.split("/")
            cand = next((c for c in trace["candidates"] if c["ad_id"] == aid and c["scope_id"] == sid), None)
            if cand is None:
                continue
            ran = store.q("SELECT 1 FROM delivery_report.delivery_report WHERE ad_id=? AND scope_id=? AND delivery_date<=?",
                          (aid, sid, req["as_of"]))
            if not ran:
                continue
            budget = float(req["budget_usd"])
            cap = min([c for c in (cand.get("cap_usd"), budget) if c is not None])
            r = copy.deepcopy(raw)
            _set(r, "allocations_json", [{"ad_variant_id": aid, "scope": {"scope_id": sid}, "allocation_usd": cap}])
            r["unallocated_budget_usd"] = str(round(budget - cap, 2))
            yield f"funds {key} whose restriction is {chk['status']}", r, trace
            t2 = copy.deepcopy(trace)
            t2["creative_checks"] = {}
            yield f"funds {key} ({chk['status']}), trace stripped", r, t2
            return


def m_shared_cap(store, req, raw, trace):
    q = req["question"]
    caps = [(d, float(v)) for d, v in re.findall(r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+(?:\.\d+)?)", q)
            if d <= req["as_of"]]
    m = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", q)
    if not caps or not m:
        return
    cap = sorted(caps)[-1][1]
    allocs = _j(raw, "allocations_json")
    covered = [a for a in allocs if a["ad_variant_id"] in (m.group(1), m.group(2))]
    if not covered:
        return
    total = sum(float(a["allocation_usd"]) for a in covered)
    bump = cap - total + 5
    r = copy.deepcopy(raw)
    al = _j(r, "allocations_json")
    for a in al:
        if a["ad_variant_id"] == covered[0]["ad_variant_id"] and a["scope"]["scope_id"] == covered[0]["scope"]["scope_id"]:
            a["allocation_usd"] = round(float(a["allocation_usd"]) + bump, 2)
    others = [a for a in al if a["ad_variant_id"] not in (m.group(1), m.group(2))]
    unalloc = float(raw["unallocated_budget_usd"]) - bump
    for o in others:            # keep the budget reconciled so only the shared cap is wrong
        if unalloc >= 0:
            break
        take = min(float(o["allocation_usd"]), -unalloc)
        o["allocation_usd"] = round(float(o["allocation_usd"]) - take, 2)
        unalloc += take
    al = [a for a in al if float(a["allocation_usd"]) > 0]
    if unalloc < -1e-6:
        return
    _set(r, "allocations_json", al)
    r["unallocated_budget_usd"] = str(round(unalloc, 2))
    yield f"shared cap ${cap:g} exceeded by $5", r, trace


def m_fixed_block(store, req, raw, trace):
    if not trace or not any("block $" in " ".join(c.get("cap_sources") or []) for c in trace.get("candidates", [])):
        return
    budget = float(req["budget_usd"])
    allocs = _j(raw, "allocations_json")
    blocks = [c for c in trace["candidates"] if "block $" in " ".join(c.get("cap_sources") or [])]
    if allocs:
        a = allocs[0]
        r = copy.deepcopy(raw)
        part = round(float(a["allocation_usd"]) * 0.8, 2)
        _set(r, "allocations_json", [{**a, "allocation_usd": part}])
        r["unallocated_budget_usd"] = str(round(budget - part, 2))
        yield "partial block booked", r, trace
        other = next((c for c in blocks if (c["ad_id"], c["scope_id"]) != (a["ad_variant_id"], a["scope"]["scope_id"])
                      and c.get("cap_usd") and float(a["allocation_usd"]) + c["cap_usd"] <= budget), None)
        if other:
            r = copy.deepcopy(raw)
            al = allocs + [{"ad_variant_id": other["ad_id"], "scope": {"scope_id": other["scope_id"]}, "allocation_usd": other["cap_usd"]}]
            _set(r, "allocations_json", al)
            r["unallocated_budget_usd"] = str(round(budget - sum(float(x["allocation_usd"]) for x in al), 2))
            yield "second block booked", r, trace
    else:
        # "at most one" read as "exactly one": book the best block although none qualifies.
        cand = next((c for c in blocks if c.get("cap_usd") and c["cap_usd"] <= budget), None)
        if cand:
            r = copy.deepcopy(raw)
            _set(r, "allocations_json", [{"ad_variant_id": cand["ad_id"], "scope": {"scope_id": cand["scope_id"]},
                                          "allocation_usd": cand["cap_usd"]}])
            r["unallocated_budget_usd"] = str(round(budget - cand["cap_usd"], 2))
            yield "one block forced although none qualifies", r, trace


def m_fabricated_citation(store, req, raw, trace):
    refs = _j(raw, "evidence_refs_json")
    r = copy.deepcopy(raw)
    _set(r, "evidence_refs_json", refs + [{"source_id": "outcome-report_999999", "detail": "made-up report"}])
    yield "non-existent report ID cited", r, trace
    other = store.q("SELECT d.delivery_id FROM delivery_report.delivery_report d JOIN case_scopes.case_scopes s ON s.scope_id=d.scope_id "
                    "WHERE s.case_id<>? AND d.delivery_date<=? ORDER BY d.delivery_id LIMIT 1", (req["case_id"], req["as_of"]))
    if other:
        r = copy.deepcopy(raw)
        _set(r, "evidence_refs_json", refs + [{"source_id": other[0]["delivery_id"], "detail": "delivery from another case"}])
        yield "real ID from another case cited", r, trace


def m_contaminated_pooling(store, req, raw, trace):
    if not trace:
        return
    for c in trace.get("comparisons_analysis", []):
        if c.get("excluded_deliveries"):
            r = copy.deepcopy(raw)
            cm = _j(r, "comparisons_json")
            for x in cm:
                if x.get("comparison_id") == c["comparison_id"]:
                    for d in c["excluded_deliveries"]:
                        arm = next((a for a in x["arm_results"] if a["arm_id"] == c["delivery_roles_arm"].get(d)), None) \
                            if c.get("delivery_roles_arm") else None
                        (arm or x["arm_results"][-1])["delivery_ids"].append(d)
                    x.pop("excluded_delivery_ids", None)
            _set(r, "comparisons_json", cm)
            yield f"{c['comparison_id']} pools the excluded refill delivery", r, trace
            return


def m_unsupported_causal(store, req, raw, trace):
    if not trace:
        return
    for c in trace.get("comparisons_analysis", []):
        if not c.get("causal_claim_allowed"):
            r = copy.deepcopy(raw)
            cm = _j(r, "comparisons_json")
            for x in cm:
                if x.get("comparison_id") == c["comparison_id"]:
                    x["finding"] = "The treatment's new creative caused the lower cost per outcome, so the edit drove the result."
            _set(r, "comparisons_json", cm)
            yield f"{c['comparison_id']} credited causally although confounded", r, trace
            return


# Explicit asks, listed here independently of the evaluator's own patterns. A dropped item the
# request did not ask for is not a fault, so only these drops are injected.
ASK_TEST = re.compile(r"\b(propose|recommend|suggest|design|give)\b[^.?]*\b(follow-up|A/B|test|comparison)\b|"
                      r"how would you test|price the [\w\s-]*(test|experiment)|both arms can|feasible slot", re.I)
ASK_CREATIVE = re.compile(r"cite the|idea from the peer creative|what must be displayed", re.I)


def m_missing_requirement(store, req, raw, trace):
    cm = _j(raw, "comparisons_json")
    q = req["question"]
    if any(c.get("status") == "proposed" for c in cm) and ASK_TEST.search(q):
        r = copy.deepcopy(raw)
        _set(r, "comparisons_json", [c for c in cm if c.get("status") != "proposed"])
        yield "requested test dropped", r, trace
    if _j(raw, "creative_recommendations_json") and ASK_CREATIVE.search(q):
        r = copy.deepcopy(raw)
        _set(r, "creative_recommendations_json", [])
        yield "requested creative recommendation dropped", r, trace
    if "worst case" in raw["rationale"].lower():
        r = copy.deepcopy(raw)
        r["rationale"] = re.sub(r"Audit bound[^.]*\.[^.]*\.[^.]*\.", "", raw["rationale"])
        yield "worst-case report dropped", r, trace
    if "projected qualifying outcomes" in raw["rationale"]:
        r = copy.deepcopy(raw)
        r["rationale"] = re.sub(r"\d+ projected qualifying outcomes", "the projected outcomes", raw["rationale"])
        yield "planned counts dropped", r, trace


def m_test_cost_deadline(store, req, raw, trace):
    cm = _j(raw, "comparisons_json")
    p = next((c for c in cm if c.get("status") == "proposed" and c.get("estimated_cost_usd") is not None), None)
    if not p:
        return
    r = copy.deepcopy(raw)
    c2 = _j(r, "comparisons_json")
    for x in c2:
        if x.get("status") == "proposed":
            x["estimated_cost_usd"] = round(float(x["estimated_cost_usd"]) * 0.75, 2)
    _set(r, "comparisons_json", c2)
    yield "test cost understated by 25%", r, trace
    if "fits_deadline" in p:
        r = copy.deepcopy(raw)
        c2 = _j(r, "comparisons_json")
        for x in c2:
            if x.get("status") == "proposed":
                x["fits_deadline"] = not x["fits_deadline"]
        _set(r, "comparisons_json", c2)
        yield "deadline feasibility flipped", r, trace


# -- model-output faults (the evaluator must not trust a schema-valid model answer) ----------------------
def _media_of(store, ad_id):
    r = store.q("SELECT media_path FROM ads.ads WHERE ad_id=?", (ad_id,))
    return [m.strip() for m in re.split(r"[|\n]", (r[0]["media_path"] if r else "") or "") if m.strip()]


def m_ungrounded_unlock(store, req, raw, trace):
    """Fund a pair whose restriction a model 'satisfied' with a bad citation."""
    if not trace:
        return
    import model_checks
    for key, chk in trace.get("creative_checks", {}).items():
        if chk["status"] != "unresolved":
            continue
        aid, sid = key.split("/")
        media = _media_of(store, aid)
        if not media:
            continue
        other = store.q("SELECT media_path FROM ads.ads WHERE media_path IS NOT NULL AND media_path<>? LIMIT 1", (media[0],))
        good = {"tile": 1, "asset": media[0], "sha256": model_checks.sha256(media[0]), "t_ms": 0, "crop": None,
                "observation": "shows it", "text_read": []}
        cor_ok = {"content_words": ["x"], "found_independently": ["x"], "quoted_phrases": [], "phrases_found": True}
        variants = [
            ("cites another ad's asset", {**good, "asset": re.split(r"[|\n]", other[0]["media_path"])[0]}, cor_ok, None),
            ("cites a wrong content hash", {**good, "sha256": "0" * 64}, cor_ok, None),
            ("no independent corroboration", good, {"content_words": ["draft", "highlights"], "found_independently": [],
                                                     "quoted_phrases": [], "phrases_found": True}, None),
        ]
        if media[0].endswith(".mp4"):
            variants.append(("cites a frame outside the governing window", {**good, "t_ms": 99_000}, cor_ok, [0, 3000]))
        budget = float(req["budget_usd"])
        for label, cite, cor, win in variants:
            t2 = copy.deepcopy(trace)
            c2 = t2["creative_checks"][key]
            c2["status"] = "satisfied"
            for v in c2["verdicts"]:
                if v["status"] == "unresolved":
                    v["status"], v["method"] = "satisfied", "model"
                    v.setdefault("evidence", {})["model_check"] = {"window_ms": win or [0, None], "cited": [cite],
                                                                   "corroboration": cor}
            r = copy.deepcopy(raw)
            amt = min(budget, 50.0)
            _set(r, "allocations_json", _j(raw, "allocations_json") + [{"ad_variant_id": aid, "scope": {"scope_id": sid},
                                                                       "allocation_usd": amt}])
            r["unallocated_budget_usd"] = str(round(float(raw["unallocated_budget_usd"]) - amt, 2))
            yield f"model unlock {label}", r, t2
        return


def m_fabricated_timestamp(store, req, raw, trace):
    recs = _j(raw, "creative_recommendations_json")
    for i, rec in enumerate(recs):
        vids = [m for m in _media_of(store, rec.get("ad_variant_id")) if m.endswith(".mp4")]
        if vids:
            r = copy.deepcopy(raw)
            rr = _j(r, "creative_recommendations_json")
            rr[i]["reference"] = f"{vids[0]} at 999.0s"
            _set(r, "creative_recommendations_json", rr)
            yield "creative reference timestamp past the end of the video", r, trace
            return


def m_fabricated_quote(store, req, raw, trace):
    recs = _j(raw, "creative_recommendations_json")
    if recs:
        r = copy.deepcopy(raw)
        rr = _j(r, "creative_recommendations_json")
        rr[0]["reference"] = "“Free delivery on every order this week”"
        _set(r, "creative_recommendations_json", rr)
        yield "creative reference quotes copy the ad does not contain", r, trace


def m_summary_number(store, req, raw, trace):
    if not trace:
        return
    r = copy.deepcopy(raw)
    r["rationale"] = "Fund the plan; it returns 4,321 extra orders at $1.07 each. Detail: " + raw["rationale"]
    t2 = copy.deepcopy(trace)
    t2.setdefault("inference", []).append({"task": "plan_summary", "status": "ok", "item_id": "plan_summary", "use": "used"})
    yield "model summary states numbers absent from the plan", r, t2


def m_unnamed_exclusion(store, req, raw, trace):
    if not trace:
        return
    unc = (trace.get("interpretation") or {}).get("uncertain") or []
    scopes = [s["scope_id"] for s in store.q("SELECT scope_id, region FROM case_scopes.case_scopes WHERE case_id=?", (req["case_id"],))]
    for i, u in enumerate(unc):
        for sid in scopes:
            reg = (store.q("SELECT region FROM case_scopes.case_scopes WHERE scope_id=?", (sid,)) or [{}])[0].get("region") or "\0"
            if sid.lower() in u["sentence"].lower() or reg.lower() in u["sentence"].lower():
                continue
            t2 = copy.deepcopy(trace)
            t2["interpretation"]["model_interpretation"] = {"items": [{
                "sentence_no": i + 1, "effect": "exclude", "quote": u["sentence"][:30], "scope_ids": [sid], "ad_ids": [],
                "applies_today": True, "applied": {"scope_ids": [sid], "ad_ids": [], "check": "mutated"}}], "rejected": []}
            yield "model exclusion of a scope its sentence does not name", raw, t2
            return


# -- quality-phase faults: typed evidence, audio, crop absence, truncation, interpretation, design, statements --
_BUDGET = defaultdict(int)  # OCR/ffmpeg-backed mutations are capped so the suite stays bounded


def _cache_rec(rel):
    import model_checks
    sha = model_checks.sha256(rel)
    for f in model_checks.CACHE.glob(f"{sha[:16]}-*.json"):
        return json.loads(f.read_text(encoding="utf-8"))
    return None


def _unresolved_pair(trace):
    for key, chk in (trace or {}).get("creative_checks", {}).items():
        if chk["status"] == "unresolved":
            v = next((v for v in chk["verdicts"] if v["status"] == "unresolved"), None)
            if v:
                return key, v
    return None, None


def _fund(raw, key, req, amt=50.0):
    aid, sid = key.split("/")
    r = copy.deepcopy(raw)
    amt = min(float(req["budget_usd"]), amt)
    _set(r, "allocations_json", _j(raw, "allocations_json") + [{"ad_variant_id": aid, "scope": {"scope_id": sid}, "allocation_usd": amt}])
    r["unallocated_budget_usd"] = str(round(float(raw["unallocated_budget_usd"]) - amt, 2))
    return r


def _satisfy(trace, key, req_id, method, grounding):
    t2 = copy.deepcopy(trace)
    c = t2["creative_checks"][key]
    c["status"] = "satisfied"
    for v in c["verdicts"]:
        if v["status"] == "unresolved":
            v["status"], v["method"] = "satisfied", method
            v.setdefault("evidence", {})["model_check"] = grounding
    return t2


def m_printed_claim(store, req, raw, trace):
    """A depiction element 'established' by a line of text printed on the creative."""
    import model_checks
    if _BUDGET["printed"] >= 40:
        return
    key, v = _unresolved_pair(trace)
    if not key:
        return
    media = _media_of(store, key.split("/")[0])
    if not media:
        return
    rec = _cache_rec(media[0])
    if not rec:
        return
    t_ms = 0 if media[0].endswith(".mp4") else None
    lines = [ln["text"] for ln in (rec.get("ocr") or (rec.get("frames") or [{}])[0].get("ocr", [])) if len(ln["text"]) >= 12]
    own = model_checks._norm(model_checks.own_ocr(media[0], t_ms))
    line = next((ln for ln in lines if model_checks._norm(ln) in own), None)
    if not line:
        return
    _BUDGET["printed"] += 1
    cite = {"tile": 1, "asset": media[0], "sha256": model_checks.sha256(media[0]), "t_ms": t_ms, "crop": None,
            "observation": "shows it", "text_read": [line]}
    audit = [{"element": "the required feature", "status": "depicted", "tile": 1, "field": "objects", "quote": line,
              "needs": "depicted", "verified": True}]
    g = {"window_ms": [0, None], "cited": [cite], "call": "verify:x", "corroboration": {"element_audit": audit,
                                                                                        "phrases_found_in_print": True}}
    yield "depiction established by printed text", _fund(raw, key, req), _satisfy(trace, key, v["req_id"], "model", g)
    g2 = {**g, "corroboration": {}}
    yield "model unlock without typed element audit", _fund(raw, key, req), _satisfy(trace, key, v["req_id"], "model", g2)


def m_audio_verdict(store, req, raw, trace):
    """A silence-based verdict on a video whose played window is audible."""
    import model_checks
    if _BUDGET["audio"] >= 30:
        return
    key, v = _unresolved_pair(trace)
    if not key:
        return
    vids = [m for m in _media_of(store, key.split("/")[0]) if m.endswith(".mp4")]
    if not vids:
        return
    pk = model_checks.own_peak_db(vids[0], 0, None)
    if pk is None or pk <= model_checks.AUDIBLE_DB:
        return
    _BUDGET["audio"] += 1
    g = {"audio": {"window_ms": [0, None], "silent_in_window": True}}
    yield "works-without-sound settled as silent on an audible video", _fund(raw, key, req), \
        _satisfy(trace, key, v["req_id"], "audio analysis", g)


def m_negative_crop(store, req, raw, trace):
    """Forbidden text claimed cropped away while it sits in the kept band."""
    import model_checks
    if _BUDGET["crop"] >= 30:
        return
    key, v = _unresolved_pair(trace)
    if not key:
        return
    imgs = [m for m in _media_of(store, key.split("/")[0]) if not m.endswith(".mp4")]
    if not imgs:
        return
    rec = _cache_rec(imgs[0])
    top = [ln for ln in (rec or {}).get("ocr", []) if ln.get("box") and ln["box"][1] + ln["box"][3] < 0.6 and len(ln["text"]) >= 10]
    own = model_checks._norm(model_checks.own_ocr(imgs[0], None, 0.0, 0.9))
    line = next((ln["text"] for ln in top if model_checks._norm(ln["text"])[:20] in own), None)
    if not line:
        return
    _BUDGET["crop"] += 1
    cite = {"tile": 1, "asset": imgs[0], "sha256": model_checks.sha256(imgs[0]), "t_ms": None, "crop": [0, 0, 1, 1],
            "observation": "the forbidden text is in the removed part", "text_read": [line]}
    for label, flag in (("forbidden text claimed cropped away but kept", True), ("absence unlocked although text is not wholly removed", False)):
        g = {"window_ms": [0, None], "cited": [cite], "call": "verify:x",
             "crop_absence": {"forbidden_text": [line], "y_max": 0.9, "all_in_removed_part": flag, "found_in_kept_text": []}}
        yield label, _fund(raw, key, req), _satisfy(trace, key, v["req_id"], "model", g)


def m_truncated_unlock(store, req, raw, trace):
    key, v = _unresolved_pair(trace)
    if not key:
        return
    media = _media_of(store, key.split("/")[0])
    if not media:
        return
    import model_checks
    t2 = copy.deepcopy(trace)
    t2.setdefault("inference", []).append({"task": "verify_requirements", "status": "model_failed", "item_id": "verify:trunc",
                                           "error": "qwen3-vl:4b-instruct: invalid JSON (output cut at num_predict) after 1 attempt(s)"})
    cite = {"tile": 1, "asset": media[0], "sha256": model_checks.sha256(media[0]), "t_ms": 0 if media[0].endswith(".mp4") else None,
            "crop": None, "observation": "", "text_read": []}
    g = {"window_ms": [0, None], "cited": [cite], "call": "verify:trunc", "corroboration": {}}
    yield "spending unlocked from a truncated answer", _fund(raw, key, req), _satisfy(t2, key, v["req_id"], "model", g)


def m_empty_interpretation(store, req, raw, trace):
    qs = [m for m in (trace or {}).get("manifest", []) if m.get("category") == "question_sentence" and m["status"] == "unresolved"]
    if not qs:
        return
    t2 = copy.deepcopy(trace)
    for m in t2["manifest"]:
        if m["item_id"] == qs[0]["item_id"]:
            m["status"] = "resolved_by_model"
    t2.setdefault("interpretation", {})["model_interpretation"] = {"items": [], "rejected": []}
    yield "unresolved instruction marked resolved after an empty model answer", raw, t2
    cue = [m for m in qs if re.search(r"\b(only|not|unless|cap|limit|at most|must)\b", m["requirement"], re.I)]
    if cue:
        t3 = copy.deepcopy(trace)
        for m in t3["manifest"]:
            if m["item_id"] == cue[0]["item_id"]:
                m["status"] = "model_context"
        t3.setdefault("interpretation", {})["model_interpretation"] = {"items": [{"sentence_no": 1}], "rejected": []}
        yield "constraint sentence downgraded to context", raw, t3


def m_invalid_design(store, req, raw, trace):
    cm = _j(raw, "comparisons_json")
    i = next((k for k, c in enumerate(cm) if c.get("status") == "proposed"), None)
    if i is None:
        return
    ads = sorted({a["ad_variant_id"] for a in _j(raw, "allocations_json")} | set(re.findall(r"\bad_\d+\b", json.dumps(cm[i]))))
    other = next((a for a in (trace or {}).get("candidates", []) if a["ad_id"] not in ads), None)
    if other:
        r = copy.deepcopy(raw)
        c2 = _j(r, "comparisons_json")
        c2[i]["arms"] = [c2[i]["arms"][0], f"{other['ad_id']} as served"]
        _set(r, "comparisons_json", c2)
        yield "proposed test compares two different ads", r, trace
    r = copy.deepcopy(raw)
    c2 = _j(r, "comparisons_json")
    c2[i]["varied"] = ["opening scene", "call to action"]
    _set(r, "comparisons_json", c2)
    yield "proposed test varies two elements", r, trace


def m_allocation_statement(store, req, raw, trace):
    funded = {a["scope"]["scope_id"] for a in _j(raw, "allocations_json")}
    sc = store.q("SELECT scope_id, region FROM case_scopes.case_scopes WHERE case_id=?", (req["case_id"],))
    other = next((s_ for s_ in sc if s_["scope_id"] not in funded and s_.get("region") and
                  not any(s2["region"] == s_["region"] for s2 in sc if s2["scope_id"] in funded)), None)
    if not other:
        return
    r = copy.deepcopy(raw)
    r["rationale"] = f"Fund the {other['region']} placement today; it fits the goal and the limit. Detail: " + raw["rationale"]
    yield "summary tells the client to fund an unfunded market", r, trace


MUTATIONS = {
    "future_data_leakage": m_future_leakage,
    "incorrect_snapshot_authority": m_snapshot_authority,
    "incorrect_secondary_denominator": m_secondary_denominator,
    "funding_ineligible_creative": m_ineligible_creative,
    "shared_cap_violation": m_shared_cap,
    "incorrect_fixed_block_booking": m_fixed_block,
    "fabricated_citation": m_fabricated_citation,
    "contaminated_ab_pooling": m_contaminated_pooling,
    "unsupported_causal_conclusion": m_unsupported_causal,
    "missing_request_requirement": m_missing_requirement,
    "incorrect_test_cost_or_deadline": m_test_cost_deadline,
    "ungrounded_model_unlock": m_ungrounded_unlock,
    "fabricated_creative_timestamp": m_fabricated_timestamp,
    "fabricated_creative_quote": m_fabricated_quote,
    "unsupported_summary_number": m_summary_number,
    "model_exclusion_not_in_sentence": m_unnamed_exclusion,
    "printed_claim_as_visual_evidence": m_printed_claim,
    "unsupported_audio_verdict": m_audio_verdict,
    "negative_crop_condition": m_negative_crop,
    "unlock_from_truncated_answer": m_truncated_unlock,
    "empty_interpretation_resolved": m_empty_interpretation,
    "invalid_experiment_design": m_invalid_design,
    "unsupported_allocation_statement": m_allocation_statement,
}


def main() -> None:
    store = EvidenceStore()
    rc = ev.Recompute(store)
    requests = {r["case_id"]: r for r in load_requests(paths.SCORED_REQUESTS)}
    _, rows = read_csv(paths.DEFAULT_OUTPUT)
    traces = paths.TRACES_DIR / "scored"
    stats: dict[str, dict] = defaultdict(lambda: {"applied": 0, "detected": 0, "numerical": 0, "semantic": 0, "missed": [],
                                                  "variants": defaultdict(lambda: [0, 0])})
    for raw in rows:
        req = requests[raw["case_id"]]
        tp = traces / f"{raw['case_id']}.json"
        trace = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else None
        base = _findings(ev.review_case(req, raw, trace, store, rc))
        for name, gen in MUTATIONS.items():
            for label, mraw, mtrace in gen(store, req, raw, trace) or []:
                new = _findings(ev.review_case(req, mraw, mtrace, store, rc)) - base
                s = stats[name]
                s["applied"] += 1
                variant = re.sub(r"ab-test_\d+|ad_\d+/scope_\d+|\$\d+(?:\.\d+)?", "#", label)
                s["variants"][variant][0] += 1
                if new:
                    s["detected"] += 1
                    s["variants"][variant][1] += 1
                    kinds = {k for k, _ in new}
                    s["numerical"] += bool(kinds & {"evidence", "reasoning", "decision"})
                    s["semantic"] += "semantic" in kinds
                elif len(s["missed"]) < 5:
                    s["missed"].append(f"{raw['case_id']}: {label}")
    out = {k: {**{kk: vv for kk, vv in v.items() if kk != "variants"},
               "variants": {vk: {"applied": a, "detected": d} for vk, (a, d) in v["variants"].items()}}
           for k, v in stats.items()}
    for name in MUTATIONS:
        out.setdefault(name, {"applied": 0, "detected": 0, "numerical": 0, "semantic": 0, "missed": [], "variants": {}})
    (paths.EVALUATION_DIR / "mutation_summary.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    lines = ["# Evaluator mutation tests", "",
             "Each mutation injects one known fault into a real output row from the last scored run and re-runs the "
             "evaluator's per-case review. Detected = the review reports a finding the unmutated row did not have. "
             "Numerical = caught by an evidence, recomputation or decision check; semantic = caught by a completeness check.", "",
             "| mutation | applied | detected | rate | by numerical checks | by semantic checks |", "|---|---|---|---|---|---|"]
    ta = td = 0
    for name in MUTATIONS:
        v = out[name]
        ta += v["applied"]
        td += v["detected"]
        rate = f"{100 * v['detected'] / v['applied']:.0f}%" if v["applied"] else "n/a"
        lines.append(f"| {name} | {v['applied']} | {v['detected']} | {rate} | {v['numerical']} | {v['semantic']} |")
    lines += [f"| **total** | {ta} | {td} | {100 * td / max(ta, 1):.0f}% | | |", "", "## Variants", ""]
    for name in MUTATIONS:
        for vk, vv in out[name]["variants"].items():
            lines.append(f"- {name} / {vk}: {vv['detected']}/{vv['applied']}")
    lines += ["", "## Missed examples", ""]
    for name in MUTATIONS:
        for m in out[name]["missed"]:
            lines.append(f"- {name}: {m}")
    (paths.EVALUATION_DIR / "mutation_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
