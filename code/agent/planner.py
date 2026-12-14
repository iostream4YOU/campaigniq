"""Builds one campaign plan (an ``output.csv`` row), its trace, and its inference manifest.

The decision runs in three stages:

1. **Candidates.** Cutoff-filtered evidence -> per (ad, scope) metrics -> a
   provisional allocation that ignores creative restrictions. It is kept in
   the trace only, to show which dollars each open question puts at stake.
2. **Verification.** For every eligible pair, the restriction in the ad
   limit that governs it at the cutoff (and any creative condition in the
   question) is split into atomic requirements and checked against the ad
   fields, the played window and the cached asset analysis. Unresolved
   requirements go to the configured model; without one they stay
   unresolved. Question sentences nobody could read are recorded too.
3. **Final allocation.** Pairs whose restriction failed are excluded. Under
   the default ``strict`` policy, pairs with an unresolved restriction are
   excluded as well, so an unverified creative is never funded; the held
   amount and the reason are stated in the rationale and the manifest.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any

from . import assets as assetmod
from . import bounds, comparisons as cmpmod, creative, creative_requirements as crq, interpretation, options as optmod, tasks, test_quotes, vision_checks, grounding
from .allocate import BLOCK_REQUEST, Candidate, allocate, allocate_blocks, contribution_from_limits, money, select_ad_limit
from .capabilities import BOILERPLATE_LIMIT
from .constraints import extract
from .inference import ImageInput, InferenceGateway
from .manifest import Manifest
from .metrics import NON_QUALIFYING_DEFINITION, PairMetrics, compute_pair_metrics, r2
from .store import CaseView, EvidenceStore

OBJECTIVE_TEXT = {
    "cost_per_outcome": "Lower cost per",
    "max_confirmed_outcomes": "Maximize confirmed",
    "net_value": "Maximize net value from",
}
AUTHORITATIVE_DEFINITION = (
    "signed", "final", "reconcil", "replacing the cumulative", "deduplicated", "one eligible", "counts paid",
    "first verified", "first successfully", "attended", "completed after", "per eligible")
PENDING_DEFINITION = ("review still open", "reconciliation pending")


def _human(s: str) -> str:
    return s.replace("_", " ")


def _fmt_date(d: str | None) -> str:
    if not d:
        return "an unstated date"
    x = date.fromisoformat(d)
    return f"{x.strftime('%b')} {x.day}"


def _region(scope: dict | None) -> str:
    if not scope:
        return "an unknown scope"
    return scope.get("region") or scope.get("country") or scope["scope_id"]


def _scope_label(scope: dict) -> str:
    bits = [b for b in (scope.get("audience"), scope.get("platform"), scope.get("channel"), scope.get("os"), scope.get("language")) if b]
    return f"{_region(scope)} ({', '.join(bits)})"


class Evidence:
    def __init__(self) -> None:
        self.refs: list[dict[str, str]] = []
        self._seen: set[str] = set()

    def add(self, source_id: str | None, detail: str) -> None:
        if source_id and source_id not in self._seen:
            self._seen.add(source_id)
            self.refs.append({"source_id": source_id, "detail": detail})


def _metric_entry(req: dict[str, str], p: PairMetrics) -> dict[str, Any]:
    pval = p.primary_value
    if pval is not None and p.primary_unit == "USD":
        pval = r2(pval)
    return {
        "ad_variant_id": p.ad_id,
        "scope": {"scope_id": p.scope_id},
        "spend_usd": money(p.spend),
        "qualifying_outcomes": p.outcomes,
        "primary": {"name": req["objective"], "value": pval, "unit": p.primary_unit, "status": p.primary_status},
        "secondary": {
            "name": req["secondary_metric"], "value": r2(p.secondary_value), "unit": "percent",
            "status": p.secondary_status, "operator": req["secondary_operator"],
            "limit": float(req["secondary_limit_pct"]), "meets_limit": p.meets_limit,
        },
    }


def _secondary_detail(req: dict[str, str], p: PairMetrics) -> str:
    name = _human(req["secondary_metric"]).capitalize()
    if p.secondary_status in ("confirmed", "partial_window") and p.secondary_den:
        base = f"{name} was {p.secondary_num} of {p.secondary_den} over {p.secondary_window_days} days"
        if p.secondary_status == "partial_window":
            base += " (shorter than the metric's window)"
        return base + "."
    if p.secondary_status == "worst_case_bound":
        return (f"{name} audit is still open; worst case {p.secondary_num} of {p.secondary_den} "
                f"({r2(p.secondary_value)}%) counting every unresolved item as a failure.")
    if p.secondary_status == "pending":
        return f"{name} is pending. Expected {_fmt_date(p.secondary_pending_until)}."
    if p.secondary_metric_reported and p.secondary_metric_reported != req["secondary_metric"]:
        return (f"{name} is not reported; only {_human(p.secondary_metric_reported)}, which uses a different "
                f"denominator, so the limit cannot be checked.")
    return f"{name} has no usable value at the cutoff."


def _definition_class(text: str | None) -> str:
    if not text:
        return "none"
    t = text.lower()
    if NON_QUALIFYING_DEFINITION.search(text):
        return "non_qualifying"
    if any(k in t for k in PENDING_DEFINITION):
        return "pending"
    if any(k in t for k in AUTHORITATIVE_DEFINITION):
        return "authoritative"
    return "unknown"


def _key(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:24]


def plan_case(store: EvidenceStore, gw: InferenceGateway, request: dict[str, str],
              asset_store: assetmod.AssetStore | None = None, creative_policy: str = "strict"
              ) -> tuple[dict[str, Any], dict[str, Any]]:
    view = CaseView(store, request)
    infer_log: list[dict] = []
    cid = request["case_id"]
    as_of = request["as_of"]
    budget = float(request["budget_usd"])
    manifest = Manifest(cid)
    asset_store = asset_store or assetmod.AssetStore()

    brief = view.brief()
    scopes = view.scopes()
    scope_by_id = {s["scope_id"]: s for s in scopes}
    scope_ids = [s["scope_id"] for s in scopes]
    deliveries = view.deliveries(scope_ids)
    dmap = {d["delivery_id"]: d for d in deliveries}
    cons = extract(request)
    interp = interpretation.audit(request)
    dids = [d["delivery_id"] for d in deliveries]
    outcome_rows = view.outcome_reports(dids)
    secondary_rows = view.secondary_reports(dids)
    limits = view.ad_limits(scope_ids)
    if request["objective"] == "net_value" and not cons.unit_values:
        cons.unit_values = contribution_from_limits(limits, as_of)
        if cons.unit_values:
            cons.matched_patterns.append("unit_values_from_limits")
    pairs = compute_pair_metrics(request, scopes, deliveries, outcome_rows, secondary_rows, cons.unit_values)
    ads = view.ads(sorted({d["ad_id"] for d in deliveries}))
    ad_by_id = {a["ad_id"]: a for a in ads}
    bound = bounds.apply(bounds.parse(request["question"]), pairs, ad_by_id, secondary_rows) if bounds.parse(request["question"]) else None
    block_mode = bool(BLOCK_REQUEST.search(request["question"]))
    menu = optmod.parse_menu(request["question"])
    menu_detail: dict[str, Any] | None = None

    cta_vocab = store.cta_vocabulary()

    # Played windows (case-time reading of segment reports; never stored with the asset).
    video_dids = [d["delivery_id"] for d in deliveries if creative.media_kind(ad_by_id.get(d["ad_id"], {})) == "video"]
    seg_rows = view.video_segments(video_dids)
    played_by_delivery: dict[str, int] = {}
    for r in seg_rows:
        played_by_delivery[r["delivery_id"]] = max(played_by_delivery.get(r["delivery_id"], 0), r["segment_end_ms"])
    segs = creative.segment_summary(seg_rows)

    def played_for(p: PairMetrics) -> int | None:
        vals = [played_by_delivery[d] for d in p.deliveries if d in played_by_delivery]
        return max(vals) if vals else None

    # Question sentences no handler reads --------------------------------------
    excluded_pairs: dict[tuple[str, str], str] = {}
    uncertain = list(interp["uncertain"])
    figure_only = [s for s in cons.unparsed if not any(s == u["sentence"] for u in uncertain)]

    def consumed(sentence: str) -> str | None:
        """Sentences a deterministic module did read, or that only restate structured fields."""
        if menu and not menu["unparsed"] and (any(sentence in o["text"] or o["text"] in sentence for o in menu["options"])
                                              or re.search(r"bundle projects|overlaps|prorated|combined projected|funded market|"
                                                           r"at most once|SQLite scope|which option", sentence)):
            return "options.parse_menu"
        if bound and bound.get("applied") and re.search(r"cohort|adjudicated|unresolved|worst-case|denominator stays", sentence):
            return "bounds.parse"
        nums = re.findall(r"\$(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)%", sentence)
        known = {float(request["budget_usd"]), float(request["secondary_limit_pct"])}
        if nums and all(float(a or b) in known for a, b in nums) and not re.search(r"\b(not|unless|except|only|if)\b", sentence):
            return "restates structured fields"
        return None
    restated = []
    for u in list(uncertain):
        why = consumed(u["sentence"])
        if why:
            uncertain.remove(u)
            restated.append({"sentence": u["sentence"], "handled_by": why})
    for s in list(figure_only):
        why = consumed(s)
        if why:
            figure_only.remove(s)
            restated.append({"sentence": s, "handled_by": why})
    interp["consumed_by_modules"] = restated
    interp["uncertain"] = [u for u in uncertain]
    for s in figure_only:
        uncertain.append({"index": None, "sentence": s, "status": "uncertain", "cue": "figure or ID",
                          "affects": "allocation" if interpretation.ALLOCATION_WORDS.search(s) else "explanation"})
    if uncertain:
        sents = [u["sentence"] for u in uncertain]
        answer = tasks.run_task(gw, "interpret_sentences", tasks.evidence_block({
            "question": request["question"], "as_of": as_of,
            "sentences": [{"no": i + 1, "text": t} for i, t in enumerate(sents)],
            "scopes": [{k: s[k] for k in ("scope_id", "region", "audience", "platform", "channel", "os", "eligible")} for s in scopes],
            "ads": [{"ad_id": a["ad_id"], "copy": (a["ad_copy"] or "")[:160], "cta": a["cta"]} for a in ads],
            "instruction": ("Return exactly one item for EVERY numbered sentence. kind: booking_constraint = it changes which "
                            "scopes or ads can be funded today or how much; asks_for_output = it asks the answer to compute, "
                            "explain or propose something (output_asked says what, in a few words); context = background "
                            "that changes nothing. quote = the exact words that decide the kind. For booking_constraint give "
                            "effect; exclude = it rules scopes or ads out of today's plan, named by ID from the lists here. "
                            "applies_today is false for a future test or a condition not met by the cutoff. Otherwise "
                            "effect is none."),
        }), infer_log, cid, item_id="question", as_of=as_of, max_output_tokens=110 * len(sents) + 60,
            system=tasks.SYSTEM + " Read negations, 'unless', 'only if' and 'at most' exactly.")
        kept_items, why_rejected = (grounding.interpretation(answer, sents, set(scope_by_id), set(ad_by_id))
                                    if answer else ([], []))
        interp["model_interpretation"] = {"items": kept_items, "rejected": why_rejected} if answer else None
        if answer:
            tasks.note(infer_log, "question", "used" if kept_items else ("empty answer" if not answer.get("items") else "rejected"),
                       f"{len(kept_items)} grounded items; " + "; ".join(why_rejected)[:200])
        by_no = {it["sentence_no"]: it for it in kept_items}
        for i, u in enumerate(uncertain):
            it = by_no.get(i + 1)
            n_applied = 0
            if it and it["kind"] == "booking_constraint" and it["effect"] == "exclude" and it["applies_today"]:
                sids, aids, why = grounding.exclusion(it, u["sentence"], scope_by_id)
                hit = [p for p in pairs if p.scope_id in sids or p.ad_id in aids]
                it["applied"] = {"scope_ids": sids, "ad_ids": aids, "check": why, "pairs_excluded": len(hit)}
                for p in hit:
                    excluded_pairs[(p.ad_id, p.scope_id)] = f"excluded by the question: “{it['quote']}”"
                n_applied = len(hit)
            status, affects = grounding.disposition(it, u["sentence"], n_applied)
            manifest.add("question_sentence", u["sentence"], "question", [cid], "text", status, affects or u["affects"],
                         task="interpret_sentences", cue=u["cue"], model_kind=it and it["kind"],
                         model_effect=it and it["effect"], output_asked=it and it.get("output_asked"),
                         why=("no classification returned for this sentence" if it is None else
                              "constraint wording present; model label not trusted" if status == "unresolved" and
                              it["kind"] != "booking_constraint" and grounding.CONSTRAINT_CUE.search(u["sentence"]) else
                              "booking constraint not applied to any named scope or ad today" if status == "unresolved" and
                              it["kind"] == "booking_constraint" else None))

    def run_allocation(exclude: dict[tuple[str, str], str]):
        nonlocal menu_detail
        use = [p for p in pairs if (p.ad_id, p.scope_id) not in exclude]
        if menu and not menu["unparsed"]:
            a, u, c, menu_detail = optmod.choose(request, menu, scopes, limits, exclude)
            f = {}
        elif block_mode:
            a, u, c, f = allocate_blocks(request, use, scopes, limits, cons)
        else:
            a, u, c = allocate(request, use, scopes, limits, cons)
            f = {}
        for (aid, sid), why in exclude.items():
            c.append(Candidate(ad_id=aid, scope_id=sid, fundable=False, reasons=[why]))
        return a, u, c, f

    # Stage 1: provisional allocation (creative restrictions not applied) ---------
    prov_alloc, prov_unalloc, prov_cands, _ = run_allocation(excluded_pairs)
    prov_amount = {(a["ad_variant_id"], a["scope"]["scope_id"]): float(a["allocation_usd"]) for a in prov_alloc}
    prov_fundable = {(c.ad_id, c.scope_id) for c in prov_cands if c.fundable}

    # Stage 2: creative verification ---------------------------------------------
    q_reqs = crq.question_requirements(request["question"], cid)
    creative_checks: dict[str, Any] = {}
    for p in pairs:
        if not p.eligible:
            continue
        ad = ad_by_id.get(p.ad_id, {"ad_id": p.ad_id})
        lim, _ = select_ad_limit(limits, p.scope_id, p.ad_id, as_of)
        reqs: list[crq.Requirement] = []
        if lim and not BOILERPLATE_LIMIT.search(lim["reason"]):
            reqs = crq.decompose(lim["reason"], "ad_limit", lim["limit_id"], cta_vocab)
        reqs = reqs + q_reqs
        checkable = [r for r in reqs if r.kind not in ("informational", "scope_directive")]
        if not checkable:
            continue
        played = played_for(p)
        verdicts = [crq.verify(r, ad, asset_store, played) for r in reqs]
        open_v = [v for v in verdicts if v.status == "unresolved"]
        key = (p.ad_id, p.scope_id)
        affects = "allocation" if key in prov_fundable else "explanation"
        at_stake = prov_amount.get(key)
        if open_v and not any(v.status == "failed" for v in verdicts):
            recs = [asset_store.get(assetmod.rel(f)) for f in creative.media_files(ad)]
            recs = [r for r in recs if r]
            open_reqs = [r for r in reqs if r.req_id in {v.req_id for v in open_v}]
            results = vision_checks.verify_pair(gw, infer_log, cid, as_of, open_reqs, ad, recs, played,
                                                {v.req_id: v.evidence.get("context") for v in open_v},
                                                {w.lower() for s_ in scopes for f in ("region", "country")
                                                 for w in re.findall(r"[A-Za-z]{4,}", str(s_.get(f) or ""))})
            for v in open_v:
                res = results.get(v.req_id, {"status": "unresolved", "method": "not checked", "grounding": None})
                v.evidence["model_check"] = res.get("grounding")
                v.evidence["model_method"] = res["method"]
                if res["status"] in ("satisfied", "failed"):
                    v.status = res["status"]
                    v.method = "audio analysis" if (res.get("grounding") or {}).get("audio") else "model"
        status = crq.pair_status(verdicts)
        if status == "failed":
            for v in verdicts:
                if v.status == "unresolved":
                    v.status, v.method = "moot", "pair already fails a deterministic check"
        for r, v in zip(reqs, verdicts):
            if v.status == "not_applicable":
                continue
            modality = {"cta": "deterministic", "media_kind": "deterministic", "copy_language": "deterministic",
                        "max_played_ms": "deterministic", "silent_cut": "local_media", "visible_text": "local_media"
                        }.get(r.kind, v.needs or "vision")
            if v.status == "unresolved":
                modality = v.needs or modality
            manifest.add("creative_requirement", r.sentence, r.source, [r.source_id, p.ad_id, p.scope_id], modality,
                         {"satisfied": "resolved", "failed": "failed", "unresolved": "unresolved", "moot": "moot"}[v.status]
                         if v.method != "model" else "resolved_by_model",
                         affects, task=("check_requirements" if v.status == "unresolved" else None),
                         at_stake_usd=at_stake if v.status == "unresolved" else None,
                         kind=r.kind, req_id=r.req_id, method=v.method, evidence=v.evidence.get("ad_cta") or
                         v.evidence.get("ad_media_kind") or v.evidence.get("played_ms") or v.evidence.get("ocr_hits") or
                         v.evidence.get("detected"))
        creative_checks[f"{p.ad_id}/{p.scope_id}"] = {
            "limit_id": lim["limit_id"] if lim else None, "status": status,
            "requirements": [r.to_dict() for r in reqs], "verdicts": [v.to_dict() for v in verdicts]}
        failed = [v for v in verdicts if v.status == "failed"]
        if status == "failed":
            excluded_pairs[key] = "creative restriction fails: " + "; ".join(
                f"{v.kind} ({v.method}: {v.evidence.get('ad_cta') or v.evidence.get('ad_media_kind') or v.evidence.get('played_ms') or v.evidence.get('detected') or v.evidence.get('max_volume_db') or 'see trace'})"
                for v in failed[:2])
        elif status == "unresolved" and creative_policy == "strict":
            kinds = sorted({v.needs or "review" for v in verdicts if v.status == "unresolved"})
            excluded_pairs[key] = f"creative restriction not verified ({'/'.join(kinds)} check pending)"

    # Stage 3: final allocation ------------------------------------------------
    allocations, unallocated, candidates, forecasts = run_allocation(excluded_pairs)
    unverified = {k for k, why in excluded_pairs.items() if why.startswith("creative restriction not verified")}
    permissive_alloc: list[dict] = []
    held_for_verification = 0.0
    if unverified:
        # Counterfactual: what would be funded if every unverified restriction turned out to be satisfied.
        permissive_alloc, _, _, _ = run_allocation({k: v for k, v in excluded_pairs.items() if k not in unverified})
        held_for_verification = round(sum(float(a["allocation_usd"]) for a in permissive_alloc)
                                      - sum(float(a["allocation_usd"]) for a in allocations), 2)
        run_allocation(excluded_pairs)  # restore menu_detail for the final plan
    permissive_amount = {(a["ad_variant_id"], a["scope"]["scope_id"]): float(a["allocation_usd"]) for a in permissive_alloc}
    for it in manifest.items:
        if it.category == "creative_requirement" and it.status == "unresolved":
            key = (it.source_ids[1], it.source_ids[2])
            it.at_stake_usd = permissive_amount.get(key, 0.0)
            it.affects = "allocation" if key in unverified else "explanation"

    # Measurement definitions behind the numbers that drive the decision -----------
    fundable_now = {(c.ad_id, c.scope_id) for c in candidates if c.fundable} | set(prov_fundable)
    seen_defs = set()
    for r in outcome_rows:
        if r["event"] != request["success_event"]:
            continue
        d = dmap.get(r["delivery_id"])
        if not d or not scope_by_id.get(d["scope_id"], {}).get("eligible"):
            continue
        cls = _definition_class(r.get("measurement_definition"))
        if cls != "unknown" or r["measurement_definition"] in seen_defs:
            continue
        seen_defs.add(r["measurement_definition"])
        affects = "allocation" if (d["ad_id"], d["scope_id"]) in fundable_now else "explanation"
        ans = tasks.run_task(gw, "check_measurement_definition", tasks.evidence_block({
            "success_event": request["success_event"], "question": request["question"],
            "definition": r["measurement_definition"], "report_id": r["report_id"]}), infer_log, cid,
            dedup_key="def:" + _key(request["success_event"], r["measurement_definition"]), item_id=r["report_id"], as_of=as_of)
        manifest.add("measurement_definition", r["measurement_definition"], "outcome_report", [r["report_id"]], "text",
                     "resolved_by_model" if ans else "unresolved", affects, task="check_measurement_definition")

    # Completed comparisons ------------------------------------------------------
    ab_rows = view.ab_tests(dids)
    analysis = cmpmod.analyze(request, ab_rows, dmap, scope_by_id, outcome_rows, secondary_rows, cons.unit_values,
                              ads_by_id=ad_by_id, played_by_delivery=played_by_delivery)

    # Reference extracts and peers -----------------------------------------
    ev = Evidence()
    ev.add(cid, f"{OBJECTIVE_TEXT.get(request['objective'], request['objective'])} {_human(request['success_event'])}. "
                f"${money(budget)} to place by {request['decision_deadline']}; {_human(request['secondary_metric'])} "
                f"{request['secondary_operator']} {request['secondary_limit_pct']}%. Evidence cutoff {as_of}.")
    reference_checks = []
    for ref in cons.reference_delivery_ids:
        d = view.delivery(ref)
        if d is None:
            reference_checks.append({"delivery_id": ref, "found": False})
            continue
        sc = view.scope(d["scope_id"]) or {}
        rows = [r for r in view.outcome_reports([ref])]
        events = sorted({r["event"] for r in rows})
        same_case = sc.get("case_id") == cid
        comparable = bool(same_case and sc.get("eligible") and request["success_event"] in events)
        definitions = sorted({r["measurement_definition"] for r in rows if r["measurement_definition"]})
        reference_checks.append({"delivery_id": ref, "found": True, "scope_id": d["scope_id"], "scope_eligible": bool(sc.get("eligible")),
                                 "same_case": same_case, "events": events, "definitions": definitions, "comparable": comparable})
        why = []
        if not sc.get("eligible"):
            why.append("its scope is not bookable for this request" if same_case else "it is outside this request's scopes")
        if request["success_event"] not in events:
            why.append(f"it reports {', '.join(events) or 'no events'}, not {_human(request['success_event'])}")
        ev.add(ref, f"Reference extract: {d['ad_id']} in {_region(sc)} on {d['delivery_date']}, ${money(float(d['spend_usd']))} spend, "
                    f"{d['clicks']:,} clicks. " + ("Usable as a benchmark." if comparable else "Not a usable benchmark: " + "; ".join(why) + "."))
        if d["scope_id"] not in scope_by_id:
            ev.add(d["scope_id"], f"{_scope_label(sc)}; {'eligible' if sc.get('eligible') else 'not eligible'} for this request.")
        for r in rows[:2]:
            if r["measurement_definition"]:
                ev.add(r["report_id"], f"{_human(r['event'])} = {r['count']}: {r['measurement_definition']}")
        manifest.add("reference", f"Is {ref} a like-for-like benchmark?", "question", [ref], "deterministic", "resolved",
                     "explanation", comparable=comparable)
    reference_ok = None if not reference_checks else all(rc.get("comparable") for rc in reference_checks)

    peer_checks = []
    if cons.asks.get("peer_benchmark"):
        peers = view.peer_ads()
        pdel = view.peer_deliveries([p["ad_id"] for p in peers])
        prow = view.outcome_reports([d["delivery_id"] for d in pdel])
        client_defs = sorted({r["measurement_definition"] for r in outcome_rows if r["event"] == request["success_event"] and r["measurement_definition"]})
        for p in peers:
            p_d = [d for d in pdel if d["ad_id"] == p["ad_id"]]
            p_r = [r for r in prow if r["delivery_id"] in {d["delivery_id"] for d in p_d}]
            events = sorted({r["event"] for r in p_r})
            same_event = request["success_event"] in events
            peer_checks.append({"ad_id": p["ad_id"], "brand": p["brand"], "deliveries": [d["delivery_id"] for d in p_d],
                                "events": events, "same_event": same_event, "client_definitions": client_defs})
            ev.add(p["ad_id"], f"Peer {p['brand']} ad: “{(creative.copy_lines(p) or [''])[0]}” CTA {p['cta'] or 'none'}; media {creative.media_kind(p)}.")
            for d in p_d[:1]:
                ev.add(d["delivery_id"], f"Peer delivery in {d['region']} on {d['delivery_date']}; reports {', '.join(events) or 'no outcome events'}"
                                         + ("" if same_event else f", not {_human(request['success_event'])}, so it is not a like-for-like benchmark") + ".")
            manifest.add("peer", f"Peer {p['ad_id']} reports the client's success event", "question", [p["ad_id"]],
                         "deterministic", "resolved", "explanation", same_event=same_event)
            recs = [r for r in (asset_store.get(assetmod.rel(f)) for f in creative.media_files(p)) if r]
            if recs or p.get("ad_copy"):
                items = [it for rec in recs[:1] for it in assetmod.evidence_images(rec, 0, None, max_tiles=4)]
                ptiles = {t["tile"]: t for it in items for t in it["tiles"]}
                ocr = [ln["text"] for rec in recs for ln in assetmod.window_text(rec)][:30]
                ans = tasks.run_task(gw, "peer_idea", tasks.evidence_block({
                    "peer_ad": {k: p.get(k) for k in ("ad_id", "brand", "ad_copy", "cta")}, "peer_ocr": ocr,
                    "client_question": request["question"],
                    "instruction": "Suggest one creative idea the client could test, taken from this peer ad. Cite the tile "
                                   "that shows the detail, or quote the peer copy exactly. Do not judge performance."}),
                    infer_log, cid, images=[ImageInput(path=it["path"], label=it["label"]) for it in items],
                    role="vision" if items else "text", max_output_tokens=300, as_of=as_of,
                    item_id=f"peer:{p['ad_id']}")
                idea, why = grounding.peer_idea(ans, ptiles, [p.get("ad_copy") or "", " / ".join(ocr)]) if ans else (None, "")
                if ans:
                    tasks.note(infer_log, f"peer:{p['ad_id']}", "used" if idea else "rejected", why)
                peer_checks[-1]["model_idea"] = idea
                manifest.add("peer", f"Idea from peer {p['ad_id']} creative and the detail that inspired it", "media",
                             [p["ad_id"]], "vision", "resolved_by_model" if idea else "unresolved",
                             "creative_recommendation", task="peer_idea")

    # Decision metrics (eligible scopes) ------------------------------------
    eligible_pairs = [p for p in pairs if p.eligible]
    eligible_pairs.sort(key=lambda p: (p.scope_id, -(p.efficiency or -1e9), p.ad_id))
    decision_metrics = []
    for p in eligible_pairs:
        entry = _metric_entry(request, p)
        if (p.ad_id, p.scope_id) in forecasts:
            entry["forecast"] = forecasts[(p.ad_id, p.scope_id)]
        if menu_detail and menu_detail.get("chosen"):
            lines = [ln for o in menu["options"] if o["name"] in menu_detail["chosen"]["options"] for ln in o["lines"]
                     if ln["ad_id"] == p.ad_id and ln.get("scope_id") == p.scope_id]
            if lines:
                entry["forecast"] = {"source": "signed fixed booking option", "options": menu_detail["chosen"]["options"],
                                     "projected_outcomes": sum(l["outcomes"] for l in lines),
                                     "projected_installs": sum(l.get("installs") or 0 for l in lines),
                                     "projected_uninstalls": sum(l.get("uninstalls") or 0 for l in lines)}
        decision_metrics.append(entry)

    for s in scopes:
        if s["eligible"]:
            cap = "no scope cap" if s["max_spend_usd"] is None else f"Spend cap ${money(float(s['max_spend_usd']))}"
            ev.add(s["scope_id"], f"Eligible placement: {_scope_label(s)}. {cap}.")
    for p in eligible_pairs:
        for rid in p.outcome_reports:
            if p.outcome_status == "confirmed":
                detail = f"{_region(scope_by_id.get(p.scope_id))} {p.ad_id}: {p.outcomes} qualifying outcomes from ${money(p.spend)} spend"
            else:
                detail = f"{_region(scope_by_id.get(p.scope_id))} {p.ad_id}: qualifying outcomes {p.outcome_status}" + (
                    f", expected {_fmt_date(p.outcome_pending_until)}" if p.outcome_pending_until else "")
            ev.add(rid, detail + ".")
        for rid in p.secondary_reports:
            ev.add(rid, _secondary_detail(request, p))
    lim_by_id = {l["limit_id"]: l for l in limits}
    for c in candidates:
        if c.limit_id and c.limit_id in lim_by_id:
            l = lim_by_id[c.limit_id]
            ev.add(c.limit_id, f"{l['ad_id']} in {_region(scope_by_id.get(l['scope_id']))}: {l['reason']} "
                               f"(max ${money(l['max_spend_usd']) if l['max_spend_usd'] is not None else 'n/a'}"
                               f"{', capacity ' + str(l['remaining_capacity']) if l['remaining_capacity'] is not None else ''}, effective {l['effective_on']}).")
    for k, chk in creative_checks.items():
        if chk["limit_id"] and chk["limit_id"] in lim_by_id:
            vs = [v for v in chk["verdicts"] if v["status"] != "not_applicable"]
            summary = "; ".join(f"{v['kind']} {v['status']}" for v in vs[:4])
            ev.add(chk["limit_id"], f"Restriction for {k} at the cutoff ({chk['status']}): {summary}.")
    for a in allocations:
        aid, sid = a["ad_variant_id"], a["scope"]["scope_id"]
        for did in [d for d in dids if dmap[d]["ad_id"] == aid and dmap[d]["scope_id"] == sid]:
            d = dmap[did]
            ev.add(did, f"{aid} ran in {_region(scope_by_id.get(sid))} on {d['delivery_date']}. ${money(float(d['spend_usd']))} spent, "
                        f"{d['impressions']:,} impressions, {d['clicks']:,} clicks.")

    # Comparisons -------------------------------------------------------------
    comparisons_out: list[dict[str, Any]] = []
    for cmp in analysis:
        entry = {
            "status": "analyzed", "comparison_id": cmp["comparison_id"],
            "arms": [a["arm_id"] for a in cmp["arms"]],
            "varied": cmp["varied"], "held_fixed": cmp["held_fixed"],
            "finding": cmpmod.finding_text(request, cmp),
            "arm_results": [{k: a[k] for k in ("arm_id", "delivery_ids", "ad_ids", "spend_usd", "qualifying_outcomes",
                                                "cost_per_outcome", "secondary_value", "secondary_status", "meets_limit")} for a in cmp["arms"]],
        }
        if cmp["excluded_deliveries"]:
            entry["excluded_delivery_ids"] = sorted(cmp["excluded_deliveries"])
        manifest.add("ab_comparison", f"{cmp['comparison_id']}: pooling, what changed, causal claim", "ab_test",
                     [cmp["comparison_id"]], "deterministic", "resolved", "comparison",
                     excluded=sorted(cmp["excluded_deliveries"]), elements_changed=cmp["elements_changed"],
                     causal_claim_allowed=cmp["causal_claim_allowed"])
        if cmp["needs_vision_to_name_change"]:
            arm_items, arm_tiles, n0 = [], {}, 1
            for a in cmp["arms"]:
                for aid in a["ad_ids"][:1]:
                    for f in creative.media_files(ad_by_id.get(aid, {}))[:1]:
                        rec = asset_store.get(assetmod.rel(f))
                        if rec:
                            its = assetmod.evidence_images(rec, 0, None, max_tiles=4, first_tile=n0)
                            arm_items += [(a["arm_id"], it) for it in its]
                            arm_tiles[a["arm_id"]] = {t["tile"] for it in its for t in it["tiles"]}
                            n0 += sum(len(it["tiles"]) for it in its)
            ans = None
            if len(arm_tiles) >= 2:
                ans = tasks.run_task(gw, "name_arm_difference", tasks.evidence_block({
                    "comparison_id": cmp["comparison_id"],
                    "arms": [{"arm_id": a["arm_id"], "ad_ids": a["ad_ids"], "tiles": sorted(arm_tiles.get(a["arm_id"], []))}
                             for a in cmp["arms"]],
                    "recorded_changes": cmp["stated_changes"],
                    "instruction": "Name each visible difference between the arms' creatives. For every change cite tiles "
                                   "from each arm. single_element is true only if exactly one element differs."}),
                    infer_log, cid, images=[ImageInput(path=it["path"], label=f"arm {arm} {it['label']}") for arm, it in arm_items],
                    max_output_tokens=400, as_of=as_of, item_id=cmp["comparison_id"])
            named, why = grounding.arm_difference(ans, arm_tiles) if ans else (None, "")
            if ans:
                tasks.note(infer_log, cmp["comparison_id"], "used" if named else "rejected", why)
            if named:
                entry["visual_differences"] = named
                # Credit stays with the deterministic rule: the model can only narrow it.
                if not ans["single_element"] and cmp["causal_claim_allowed"]:
                    entry["finding"] += " Visual review found more than one difference, so no single element gets credit."
                    cmp["causal_claim_allowed"] = False
            manifest.add("ab_comparison", f"{cmp['comparison_id']}: name the visual difference between arm assets", "media",
                         [cmp["comparison_id"]], "vision", "resolved_by_model" if named else "unresolved", "comparison",
                         task="name_arm_difference")
        comparisons_out.append(entry)
        ev.add(cmp["comparison_id"], f"Completed comparison of {', '.join(a['arm_id'] + '=' + '/'.join(a['ad_ids']) for a in cmp['arms'])}; "
                                     f"changed: {'; '.join(cmp['varied'])[:160]}.")
        for a in cmp["arms"]:
            for rid in a["outcome_reports"] + a["secondary_reports"]:
                ev.add(rid, f"{a['arm_id']} report for {', '.join(a['delivery_ids'])}.")

    # Base ad for creative work and tests ------------------------------------
    ranked = sorted([p for p in eligible_pairs if p.efficiency is not None], key=lambda p: -p.efficiency)
    base_pair = None
    if allocations:
        a0 = allocations[0]
        base_pair = next((p for p in pairs if p.ad_id == a0["ad_variant_id"] and p.scope_id == a0["scope"]["scope_id"]), None)
    elif ranked:
        base_pair = ranked[0]

    wants_test = cons.asks.get("proposed_test", False) or bool(re.search(
        r"price the [\w\s-]*(test|experiment|trial)|both arms can|feasible slot|meaningful [\w-]+ test|"
        r"signed [\w\s]*quote to price|run a [\w\s-]*test by", request["question"], re.I))
    if re.search(r"clean (?:comparison|test) if needed", request["question"], re.I) and any(
            not c["causal_claim_allowed"] for c in analysis):
        wants_test = True  # the completed comparison cannot credit a single change, so a clean one is needed
    zero_rule = None
    if cons.zero_settled_test_ad:
        rel = [p for p in pairs if p.ad_id == cons.zero_settled_test_ad and p.eligible]
        settled_zero = bool(rel) and all(p.outcome_status == "confirmed" and p.outcomes == 0 for p in rel)
        zero_rule = {"ad_id": cons.zero_settled_test_ad, "settled_zero": settled_zero,
                     "outcomes": [p.outcomes for p in rel], "statuses": [p.outcome_status for p in rel]}
        wants_test = settled_zero
        if settled_zero:
            base_pair = rel[0]

    creative_recs: list[dict[str, Any]] = []
    wants_creative = (cons.asks.get("creative_citation") or cons.asks.get("placement_review") or cons.asks.get("new_creative")
                      or (wants_test and cons.asks.get("creative_review")))
    chosen_reference = None
    if wants_creative and base_pair is not None:
        ad = ad_by_id.get(base_pair.ad_id, {})
        kind = creative.media_kind(ad)
        best = None
        for did in base_pair.deliveries:
            cand = creative.best_cta_segment(segs.get(did, []))
            if cand and (best is None or cand["cta_per_1k_playbacks"] > best["cta_per_1k_playbacks"]):
                best = cand
        if kind == "video" and best:
            chosen_reference = best["window"]
            creative_recs.append({
                "ad_variant_id": base_pair.ad_id, "element": "video opening", "reference": best["window"],
                "proposed_change": f"Test a cut that opens with the {best['window']} moment, the segment with the highest CTA rate "
                                   f"({best['cta_clicks']} clicks from {best['playbacks_at_start']} playbacks).",
                "source_id": best["segment_report_id"],
            })
            ev.add(best["segment_report_id"], f"{base_pair.ad_id} segment {best['window']}: {best['playbacks_at_start']} playbacks at start, "
                                              f"{best['cta_clicks']} CTA clicks.")
        else:
            lines = creative.copy_lines(ad)
            if lines:
                chosen_reference = f"“{lines[0]}”"
                creative_recs.append({
                    "ad_variant_id": base_pair.ad_id, "element": "headline copy" if kind == "text" else f"{kind} with copy",
                    "reference": chosen_reference,
                    "proposed_change": "Keep this line in the funded version; test any edit against it with audience, placement and spend held fixed.",
                    "source_id": base_pair.ad_id,
                })
        ev.add(base_pair.ad_id, f"{base_pair.ad_id} creative: {kind}; copy “{(creative.copy_lines(ad) or [''])[0]}”; CTA {ad.get('cta') or 'none'}.")
        media = [m for m in (asset_store.get(assetmod.rel(f)) for f in creative.media_files(ad)) if m]
        role = "vision" if media else "text"
        items = [it for m in media[:1] for it in assetmod.evidence_images(m, 0, played_for(base_pair), max_tiles=8)]
        rtiles = {t["tile"]: t for it in items for t in it["tiles"]}
        ocr = [ln["text"] for m in media for ln in assetmod.window_text(m, 0, played_for(base_pair))][:30]
        seg_view = [{k: s_.get(k) for k in ("window", "playbacks_at_start", "cta_clicks", "segment_report_id")}
                    for d in base_pair.deliveries for s_ in (segs.get(d) or [])][:12]
        ans = tasks.run_task(gw, "creative_recommendation", tasks.evidence_block({
            "question": request["question"], "ad": {k: ad.get(k) for k in ("ad_id", "ad_copy", "cta")},
            "segment_engagement": seg_view, "played_window_ms": played_for(base_pair), "on_screen_text": ocr,
            "draft_from_metrics": creative_recs[-1] if creative_recs else None,
            "instruction": ("Recommend what to keep, edit or make for this ad. Cite the tile that shows the element, or "
                            "quote the ad copy exactly. If the question asks for a new creative, fill the brief with "
                            "scene, headline and call to action; otherwise keep the brief short."),
        }), infer_log, cid, images=[ImageInput(path=it["path"], label=it["label"]) for it in items], role=role,
            max_output_tokens=450, as_of=as_of, item_id=f"creative_rec:{base_pair.ad_id}")
        rec_facts = json.dumps({"q": request["question"], "ad": ad.get("ad_copy"), "segments": seg_view, "ocr": ocr,
                                "draft": creative_recs[-1] if creative_recs else None, "tiles": [t.get("t_ms") for t in rtiles.values()],
                                "metrics": [_metric_entry(request, base_pair)]}, default=str)
        rec_ok, why = (grounding.creative_rec(ans, rtiles, [ad.get("ad_copy") or "", ad.get("cta") or "", " / ".join(ocr)],
                                              played_for(base_pair), rec_facts) if ans else (None, ""))
        if ans:
            tasks.note(infer_log, f"creative_rec:{base_pair.ad_id}", "used" if rec_ok else "rejected", why)
        if rec_ok:
            model_rec = {"ad_variant_id": base_pair.ad_id, "action": rec_ok["action"], "element": rec_ok["element"],
                         "reference": rec_ok["reference"], "proposed_change": rec_ok["proposed_change"],
                         "source_id": creative_recs[-1]["source_id"] if creative_recs else base_pair.ad_id}
            if cons.asks.get("new_creative") and any(rec_ok["brief"].values()):
                model_rec["brief"] = rec_ok["brief"]
            if creative_recs and creative_recs[-1]["element"] == "video opening":
                creative_recs.append(model_rec)  # keep the metric-led opening test; add the visual review
            elif creative_recs:
                creative_recs[-1] = model_rec
            else:
                creative_recs.append(model_rec)
        manifest.add("creative_recommendation", "Name the element to keep or change and cite the timestamp, image detail or copy line",
                     "question", [base_pair.ad_id], role, "resolved_by_model" if rec_ok else "unresolved",
                     "creative_recommendation", task="creative_recommendation", template_used=not rec_ok)

    # Peer-inspired idea ("Suggest one idea from the peer creative and cite the detail that inspired it").
    if re.search(r"idea from the peer creative|cite the detail that inspired", request["question"], re.I) and peer_checks \
            and base_pair is not None:
        peer_ads = {p["ad_id"]: p for p in view.peer_ads()}
        pk = peer_checks[0]
        pad = peer_ads.get(pk["ad_id"], {})
        line = (creative.copy_lines(pad) or [""])[0]
        idea = pk.get("model_idea")
        if idea:
            creative_recs.append({
                "ad_variant_id": base_pair.ad_id, "element": "peer-inspired idea", "reference": f"{pk['ad_id']}: {idea['reference']}",
                "proposed_change": (f"{idea['idea']} ({idea['detail']}) Test it on {base_pair.ad_id} with the client's offer, audience and "
                                    "placement held fixed; the peer result is " + ("comparable" if pk["same_event"] else
                                    f"not a like-for-like benchmark (it reports {', '.join(pk['events']) or 'no outcome events'})") + "."),
                "source_id": pk["ad_id"],
            })
        elif line:
            creative_recs.append({
                "ad_variant_id": base_pair.ad_id, "element": "peer-inspired copy angle", "reference": f"{pk['ad_id']}: “{line}”",
                "proposed_change": (f"Test the angle of the peer line “{line}” on {base_pair.ad_id} with the client's offer, audience and "
                                    f"placement held fixed; the peer result is " + ("comparable" if pk["same_event"] else
                                    f"not a like-for-like benchmark (it reports {', '.join(pk['events']) or 'no outcome events'})") + "."),
                "source_id": pk["ad_id"],
            })

    # "Say what must be displayed": state the display requirement of the governing restriction.
    if re.search(r"what must be displayed|what (?:it|the ad) must show", request["question"], re.I):
        for key, chk in sorted(creative_checks.items()):
            visual = [r for r in chk["requirements"] if r["kind"] in ("visual", "visible_text", "crop_render", "copy_message")]
            visual = list({r["sentence"]: r for r in visual}.values())
            if not visual or not chk["limit_id"]:
                continue
            aid = key.split("/")[0]
            pending = chk["status"] != "satisfied"
            creative_recs.append({
                "ad_variant_id": aid, "element": "required on-screen content", "reference": f"{chk['limit_id']}: " + " ".join(
                    r["sentence"] for r in visual)[:300],
                "proposed_change": ("Before funding, confirm the served artwork shows: " if pending else "Keep: ")
                                   + "; ".join(r["sentence"].rstrip(".") for r in visual)[:300] + ".",
                "source_id": chk["limit_id"],
            })
            break

    test_feasibility = None
    if wants_test and base_pair is not None:
        region = _region(scope_by_id.get(base_pair.scope_id))
        op_word = "at or below" if request["secondary_operator"] == "<=" else "at or above"
        proposal: dict[str, Any] = {
            "status": "proposed", "comparison_id": None,
            "arms": [f"current {base_pair.ad_id}", f"{base_pair.ad_id} with one creative change"],
            "varied": ["one creative element" + (f" (candidate: {chosen_reference})" if chosen_reference else "")],
            "held_fixed": [f"{region} audience", "placement", "offer", "CTA", "spend per arm"],
            "decision_rule": (f"Switch if the edit improves {_human(request['objective'])} for {_human(request['success_event'])} and "
                              f"{_human(request['secondary_metric'])} stays {op_word} {request['secondary_limit_pct']}% after both arms settle."),
        }
        observations = [o for o in [chosen_reference, *[(r.get("reference") or "") + " " + (r.get("proposed_change") or "")
                                                         for r in creative_recs],
                                    *[c["finding"] for c in comparisons_out if c.get("finding")],
                                    (ad_by_id.get(base_pair.ad_id) or {}).get("ad_copy"),
                                    (ad_by_id.get(base_pair.ad_id) or {}).get("cta")] if o]
        answer = tasks.run_task(gw, "test_design", tasks.evidence_block({
            "client_request": request["question"],
            "objective": f"{_human(request['objective'])} for {_human(request['success_event'])}",
            "secondary_limit": f"{_human(request['secondary_metric'])} {request['secondary_operator']} {request['secondary_limit_pct']}%",
            "base_ad": {k: (ad_by_id.get(base_pair.ad_id) or {}).get(k) for k in ("ad_id", "ad_copy", "cta")},
            "fixed_by_design": proposal["held_fixed"], "verified_observations": observations[:8],
            "instruction": ("Choose the ONE creative element of the base ad to change for the next test so that the result "
                            "answers the client's request, and describe arm B's change in plain words. Arm A is the base ad "
                            "as served; audience, placement, offer and spend are fixed by design. basis_quote copies the "
                            "verified observation that motivates the change, word for word. answers_request says in a few "
                            "words which part of the request the test answers. Write no numbers, amounts, IDs or claims "
                            "of cause."),
        }), infer_log, cid, max_output_tokens=260, as_of=as_of, item_id="design_test")
        figure_sources = [o for o in [chosen_reference, *[r.get("reference") or "" for r in creative_recs],
                                      *[c["finding"] for c in comparisons_out if c.get("finding")],
                                      (ad_by_id.get(base_pair.ad_id) or {}).get("ad_copy")] if o]
        design, why = (grounding.test_design(answer, observations, {p.ad_id for p in pairs}, figure_sources)
                       if answer else (None, ""))
        if answer:
            tasks.note(infer_log, "design_test", "used" if design else "rejected", why)
        manifest.add("test_design", "Choose the single element to vary, arms and switching rule", "question", [cid], "text",
                     "resolved_by_model" if design else "unresolved", "comparison", task="test_design")
        if design:
            el = design["varied_element"]
            fixed = [h for h in proposal["held_fixed"] if not (h == "CTA" and el == "call to action")]
            fixed += [x for x in ("headline or copy line", "opening scene") if x != el]
            proposal.update({"arms": [f"{base_pair.ad_id} as served (arm A)",
                                      f"{base_pair.ad_id} with {design['change'].rstrip('.')} (arm B)"],
                             "varied": [el], "held_fixed": fixed, "hypothesis_basis": design["basis_quote"],
                             "answers": design["answers_request"]})
        quotes = test_quotes.parse_signed_quotes(limits, as_of)
        test_feasibility = test_quotes.evaluate(request["question"], as_of, quotes, cons.test_min_media_per_arm_usd,
                                                cons.test_setup_fee_usd, float(unallocated))
        if test_feasibility:
            ch = test_feasibility["chosen"]
            proposal["estimated_cost_usd"] = money(ch["estimated_cost_usd"])
            proposal["available_for_test_usd"] = money(float(unallocated))
            proposal["fits_budget"] = bool(ch.get("fits_budget"))
            if test_feasibility["deadline"] and "fits_deadline" in ch:
                proposal["fits_deadline"] = bool(ch["fits_deadline"])
            if ch.get("needed_per_arm") is not None:
                proposal["sample_size_per_arm"] = ch["needed_per_arm"]
                proposal["available_per_arm"] = ch.get("available_per_arm")
            if ch.get("result_date"):
                proposal["start_date"] = ch["start_date"]
                proposal["result_date"] = ch["result_date"]
            if ch["slot"] not in ("signed", "question"):
                proposal["slot"] = ch["slot"]
            if ch["source"] != "question":
                ev.add(ch["source"], f"Signed test quote: {ch['slot']} slot ${money(ch['estimated_cost_usd'])}, "
                                     f"{ch.get('needed_per_arm')} per arm needed of {ch.get('available_per_arm')} available, "
                                     f"{ch.get('per_arm_per_day')} per arm per day, results {ch.get('result_date')}.")
            for o in test_feasibility["options"]:
                if o.get("incomplete"):
                    manifest.add("test_design", f"Signed quote {o['source']} could not be fully parsed: missing {', '.join(o['incomplete'])}",
                                 "ad_limit", [o["source"]], "text", "unresolved", "comparison", task="interpret_question")
        comparisons_out.append(proposal)

    # Rationale ---------------------------------------------------------------
    parts = []
    for a in allocations:
        p = next(p for p in pairs if p.ad_id == a["ad_variant_id"] and p.scope_id == a["scope"]["scope_id"])
        pv = f"${p.primary_value:.2f} per outcome" if request["objective"] == "cost_per_outcome" else (
            f"{p.outcomes} confirmed outcomes" if request["objective"] == "max_confirmed_outcomes" else f"${p.primary_value:.2f} net value")
        parts.append(f"Fund {p.ad_id} in {_region(scope_by_id.get(p.scope_id))} with ${a['allocation_usd']} ({pv}, "
                     f"{_human(request['secondary_metric'])} {r2(p.secondary_value)}% vs the {request['secondary_operator']} {request['secondary_limit_pct']}% limit).")
    if block_mode and allocations:
        fc = forecasts.get((allocations[0]["ad_variant_id"], allocations[0]["scope"]["scope_id"]), {})
        proj = f"{fc.get('projected_outcomes')} projected outcomes"
        if "projected_net_value_usd" in fc:
            proj += f" and ${fc['projected_net_value_usd']} projected net value"
        parts.append(f"Only one whole signed block can be booked; this block gives {proj} ({fc.get('basis', '')}).")
    if bound and bound.get("applied"):
        parts.append(f"Audit bound for {bound['ad_id']}: best case {bound['best_case']} = {bound['best_case_pct']}%, worst case "
                     f"{bound['worst_case']} = {bound['worst_case_pct']}% vs the {request['secondary_limit_pct']}% limit; it can tolerate "
                     f"{bound['max_additional_tolerated']} more before failing. A settled audit above that count would change the decision.")
    if menu_detail and menu_detail.get("chosen") is not None:
        ch = menu_detail["chosen"]
        if ch["options"]:
            parts.append(f"Book {' + '.join(ch['options'])}: ${ch['spend']} for {ch['outcomes']} projected qualifying outcomes, "
                         f"combined projected {_human(request['secondary_metric'])} {ch['uninstalls']}/{ch['installs']} = "
                         f"{ch['combined_rate_pct']}% vs {request['secondary_operator']} {request['secondary_limit_pct']}%.")
        rejected = [e for e in menu_detail["evaluated"] if e["options"] and not e["feasible"] and len(e["options"]) <= 2]
        if rejected:
            parts.append("Rejected: " + "; ".join(f"{' + '.join(e['options'])} ({e['reasons'][0]})" for e in rejected[:3]) + ".")
    if not allocations:
        if held_for_verification > 0:
            parts.append("Hold the budget: the only placements that would qualify carry creative restrictions that are not verified yet.")
        else:
            parts.append("Hold the budget: no eligible ad and placement has a settled result that meets the secondary limit within the caps.")
    blocked = [c for c in candidates if not c.fundable and scope_by_id.get(c.scope_id, {}).get("eligible")]
    reason_counts: dict[str, list[str]] = {}
    funded_keys = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in allocations}
    for c in blocked:
        if (c.ad_id, c.scope_id) in funded_keys:
            continue
        for r_ in c.reasons[:1]:
            reason_counts.setdefault(r_, []).append(f"{c.ad_id} in {_region(scope_by_id.get(c.scope_id))}")
    if reason_counts:
        parts.append("Not funded: " + "; ".join(f"{', '.join(sorted(set(v)))} ({k})" for k, v in list(reason_counts.items())[:3]) + ".")
    if held_for_verification > 0:
        parts.append(f"${money(held_for_verification)} is held until the creative restriction is checked against the served media.")
    if float(unallocated) > 0 and held_for_verification <= 0:
        parts.append(f"${unallocated} stays unallocated because no further supported room remains.")
    if zero_rule is not None and not zero_rule["settled_zero"]:
        parts.append(f"No follow-up test for {zero_rule['ad_id']}: its current cohort does not have a settled count of zero.")
    if reference_ok is False:
        parts.append("The reference extract is not a like-for-like benchmark.")
    if test_feasibility:
        ch = test_feasibility["chosen"]
        bits = [f"the test costs ${money(ch['estimated_cost_usd'])} against ${money(float(unallocated))} left"]
        if "fits_deadline" in ch and test_feasibility["deadline"]:
            bits.append(f"results {ch.get('result_date')} vs the {test_feasibility['deadline']} deadline")
        parts.append("Test check: " + ", ".join(bits) + f" ({'feasible' if ch.get('feasible') else 'not feasible'}).")
    rationale = " ".join(parts)
    places = {str(s_.get(f)) for s_ in scopes for f in ("region", "country") if s_.get(f)}
    funded_places = {str(scope_by_id.get(a["scope"]["scope_id"], {}).get(f)) for a in allocations for f in ("region", "country")
                     if scope_by_id.get(a["scope"]["scope_id"], {}).get(f)}
    complexity = [why for why, on in (
        ("nothing funded", not allocations), ("budget held for creative verification", held_for_verification > 0),
        ("completed comparison", bool(comparisons_out)), ("proposed test", bool(test_feasibility) or wants_test),
        ("instruction needed interpretation", bool(interp.get("model_interpretation") is not None or uncertain)),
        ("option menu", bool(menu)), ("worst-case bound", bool(bound and bound.get("applied"))),
        ("zero-count rule", zero_rule is not None), ("reference comparability", reference_ok is not None)) if on]
    spent = sum(float(a["allocation_usd"]) for a in allocations)
    goal = {"cost_per_outcome": f"the lowest cost per {_human(request['success_event'])}",
            "net_value": f"the highest net value from {_human(request['success_event'])}",
            "max_confirmed_outcomes": f"the most confirmed {_human(request['success_event'])}"}.get(
                request["objective"], f"the best {_human(request['objective'])}")
    limit_txt = f"{_human(request['secondary_metric'])} {request['secondary_operator']} {request['secondary_limit_pct']}%"
    lead = (f"The plan aims at {goal} while keeping {limit_txt} for every funded placement, committing "
            f"${money(spent)} of the ${money(float(request['budget_usd']))} budget." if allocations else
            f"The goal is {goal} with {limit_txt}; none of the ${money(float(request['budget_usd']))} budget is "
            f"committed today.")
    if not complexity:
        # Straightforward plan: goal, budget and limit stated from verified fields only; no model call.
        rationale = lead + " Detail: " + rationale
        infer_log.append({"task": "plan_summary", "item_id": "plan_summary", "status": "not_called", "use": "deterministic",
                          "use_reason": "straightforward plan: goal, budget and limit stated from verified fields"})
        ans = None
    else:
        ans = tasks.run_task(gw, "plan_summary", tasks.evidence_block({
        "client_request": request["question"],
        "objective": f"{_human(request['objective'])} for {_human(request['success_event'])}",
        "secondary_limit": f"{_human(request['secondary_metric'])} {request['secondary_operator']} {request['secondary_limit_pct']}%",
        "funded_markets": sorted(funded_places) or ["none"], "verified_plan": rationale, "why_reviewed": complexity,
        "instruction": ("In two plain sentences, tell the client why this plan fits their goal and their limit, and what "
                        "would change it. Write no numbers, amounts, percentages or IDs: the figures follow in the "
                        "verified detail. Mention funding only for the funded markets listed.")}),
            infer_log, cid, max_output_tokens=160, as_of=as_of, item_id="plan_summary")
    terms = [_human(request[k]) for k in ("success_event", "secondary_metric", "objective")]
    summ, why = grounding.summary(ans, funded_places, places, bool(allocations), terms) if ans else (None, "")
    if ans:
        tasks.note(infer_log, "plan_summary", "used" if summ else "rejected", why)
    if summ:
        rationale = summ + " Detail: " + rationale
    elif complexity:
        rationale = lead + " Detail: " + rationale  # model summary missing or rejected: grounded fallback

    summary = manifest.summary()
    caps = {"tier": {"text": "llm"}.get(summary["tier"], summary["tier"]),
            "llm_reasons": [i.requirement for i in manifest.unresolved() if i.modality == "text"],
            "vision_reasons": [i.requirement for i in manifest.unresolved() if i.modality == "vision"],
            "creative_limit_ids": sorted({c["limit_id"] for c in creative_checks.values() if c["limit_id"]})}

    row = {
        "case_id": cid,
        "allocations_json": allocations,
        "unallocated_budget_usd": unallocated,
        "decision_metrics_json": decision_metrics,
        "creative_recommendations_json": creative_recs,
        "comparisons_json": comparisons_out,
        "evidence_refs_json": ev.refs,
        "rationale": rationale,
    }
    trace = {
        "case_id": cid,
        "request": request,
        "brief": brief[0] if brief else None,
        "constraints": cons.to_dict(),
        "interpretation": interp,
        "summary_route": complexity or ["straightforward"],
        "retrieval": view.log,
        "pairs": [p.to_dict() for p in pairs],
        "provisional_allocation": {"allocations": prov_alloc, "unallocated_usd": prov_unalloc},
        "if_unverified_restrictions_pass": permissive_alloc,
        "option_menu": menu_detail,
        "worst_case_bound": bound,
        "creative_checks": creative_checks,
        "creative_policy": creative_policy,
        "held_for_verification_usd": held_for_verification,
        "candidates": [c.to_dict() for c in candidates],
        "allocations": allocations,
        "unallocated_budget_usd": unallocated,
        "comparisons_analysis": analysis,
        "played_by_delivery": played_by_delivery,
        "video_segments": segs,
        "reference_checks": reference_checks,
        "peer_checks": peer_checks,
        "zero_settled_rule": zero_rule,
        "test_feasibility": test_feasibility,
        "manifest": manifest.to_list(),
        "manifest_summary": summary,
        "capabilities": caps,
        "inference": infer_log,
    }
    return row, trace
