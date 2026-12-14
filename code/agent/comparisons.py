"""Completed A/B comparisons: clean pooling, what actually changed, and what can be claimed.

Three deterministic layers, each recorded in the trace:

1. **Delivery roles and exclusions.** Every ab_tests row is one delivery. Its
   role is read from the row text ("Main control delivery", "First/Second
   treatment delivery", "Refill delivery under the treatment label"). When the
   comparison text reports an assignment problem (audience expansion, an
   unlinked or legacy roster, an open-list supplemental batch), a refill or
   supplemental delivery recorded outside the main panel is excluded from the
   pooled arm. Both the clean result and the as-labelled pool are kept.
2. **What changed.** The arms' catalog entries are diffed (copy, CTA, media
   files and kind, and the playback window from segment reports). The prose
   "changed" statements are kept alongside. A different media file of the same
   kind is a visual difference that needs a vision check to name.
3. **What can be claimed.** A causal statement ("the edit caused the
   difference") is allowed only when exactly one element differs, nothing
   in the prose reports selection bias or an open review, and contaminated
   deliveries were excluded. Otherwise the finding reports the numbers and
   says why the difference cannot be credited to one element.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from .creative import media_files, media_kind
from .metrics import PairMetrics, compute_pair_metrics, r2

CUES = {
    "contamination": r"replenish|unlinked|audience expansion|never used the first|legacy CRM|household overlap|"
                     r"open countertop|repeat shoppers|retry invitation|do not share|did not share",
    "selection_bias": r"contains only [\w\s]+ that responded|opt-in reminder",
    "pending_review": r"still open at the booking cutoff|check for both treatment batches is still open",
    "adjusted_counts": r"returns team added|were removed from",
    "verify_served_creative": r"verify the treatment|traffic handoff|payload follows",
}
ROLE = re.compile(r"^(Main control|First treatment|Second treatment|Refill) delivery", re.I)
SEPARATE = re.compile(r"Scope recorded separately from the main panel|Refill delivery under the treatment label", re.I)
CAUSAL = re.compile(r"\b(caused|causes|drove|drives|due to|because of|credited to|attribut\w+ to|the lift came from|"
                    r"responsible for|led to)\b", re.I)


def _held_fixed(text: str) -> list[str]:
    m = re.search(
        r"(?:shared|kept|matched conditions were|Design controls and observed settings:|held fixed[:]?|Same)\s+(.*?)(?:\.|$)",
        text, re.I)
    body = m.group(1) if m else ""
    body = re.sub(r"\b(the test kept|fixed|held fixed)\b", "", body, flags=re.I)
    parts = re.split(r",\s*|\s+and\s+", body)
    return [p.strip(" .") for p in parts if p.strip(" .") and len(p.strip()) < 60]


def _stated_changes(texts: list[str]) -> list[str]:
    out = []
    for t in texts:
        for s in re.split(r"(?<=[.?!”])\s+(?=[A-Z])", t):
            if re.match(r"This is the|Arm B contains the change|The caption opens with|The button reads|The ad has no CTA", s):
                continue
            if re.search(r"\b(changed|adds|added|differ|different|from [\w\s]+ to)\b", s, re.I):
                s = s.strip().rstrip(".")
                if s not in out:
                    out.append(s)
    return out


def _stated_element_count(stated: list[str]) -> int | None:
    for s in stated:
        if re.search(r"\bboth [\w\s-]+ and [\w\s-]+", s, re.I):
            return 2
    return None


def catalog_diff(arm_ads: dict[str, list[dict]], played: dict[str, int | None]) -> list[dict[str, Any]]:
    """Differences between the first ad of each arm (catalog fields + playback window)."""
    arms = sorted(arm_ads)
    if len(arms) < 2 or not all(arm_ads[a] for a in arms):
        return []
    a, b = arm_ads[arms[0]][0], arm_ads[arms[1]][0]
    diffs: list[dict[str, Any]] = []
    if (a.get("ad_copy") or "").strip() != (b.get("ad_copy") or "").strip():
        ca, cb = (a.get("ad_copy") or ""), (b.get("ad_copy") or "")
        if cb.endswith(ca) and len(cb) > len(ca):
            detail = f"opening line added: “{cb[:len(cb) - len(ca)].strip()}”"
        elif ca.endswith(cb) and len(ca) > len(cb):
            detail = f"opening line removed: “{ca[:len(ca) - len(cb)].strip()}”"
        else:
            detail = "copy text differs"
        diffs.append({"element": "copy", "detail": detail, "source": "ads.ad_copy"})
    if (a.get("cta") or "") != (b.get("cta") or ""):
        diffs.append({"element": "CTA", "detail": f"“{a.get('cta') or 'no label'}” → “{b.get('cta') or 'no label'}”",
                      "source": "ads.cta"})
    ka, kb = media_kind(a), media_kind(b)
    fa, fb = [str(f) for f in media_files(a)], [str(f) for f in media_files(b)]
    if ka != kb:
        diffs.append({"element": "media format", "detail": f"{ka} → {kb}", "source": "ads.media_path"})
    elif fa != fb:
        diffs.append({"element": "media asset", "detail": f"different {ka} file (content difference needs a visual check)",
                      "source": "ads.media_path", "needs": "vision"})
    pa, pb = played.get(a["ad_id"]), played.get(b["ad_id"])
    if pa is not None and pb is not None and abs(pa - pb) > 250:
        diffs.append({"element": "playback window", "detail": f"0–{pa / 1000:.1f} s → 0–{pb / 1000:.1f} s",
                      "source": "video_segment_metrics"})
    return diffs


def analyze(request: dict[str, str], ab_rows: list[dict], deliveries: dict[str, dict], scopes: dict[str, dict],
            outcome_rows: list[dict], secondary_rows: list[dict], unit_values: dict[str, float],
            ads_by_id: dict[str, dict] | None = None, played_by_delivery: dict[str, int] | None = None
            ) -> list[dict[str, Any]]:
    ads_by_id = ads_by_id or {}
    played_by_delivery = played_by_delivery or {}
    by_cmp: dict[str, list[dict]] = defaultdict(list)
    for r in ab_rows:
        by_cmp[r["comparison_id"]].append(r)
    results = []
    for cmp_id, rows in sorted(by_cmp.items()):
        text = " ".join(r["assignment_method"] + " " + r["changed_element"] + " " + r["held_fixed"] for r in rows)
        flags = sorted(k for k, p in CUES.items() if re.search(p, text, re.I))
        # 1. roles and exclusions
        roles, excluded = {}, {}
        for r in rows:
            m = ROLE.search(r["assignment_method"])
            roles[r["delivery_id"]] = (m.group(1).lower() + " delivery") if m else None
            d = deliveries.get(r["delivery_id"])
            sep = bool(SEPARATE.search(r["assignment_method"]))
            off_panel = d is not None and not scopes.get(d["scope_id"], {}).get("eligible", 0)
            if "contamination" in flags and (sep or (roles[r["delivery_id"]] or "").startswith("refill")):
                excluded[r["delivery_id"]] = ("refill or supplemental delivery outside the main panel; the comparison "
                                              "text reports an assignment problem for it")
            elif d is None:
                excluded[r["delivery_id"]] = "delivery not visible at the cutoff"
            elif sep and off_panel:
                excluded[r["delivery_id"]] = "recorded outside the main panel"

        def pool(include: set[str]) -> list[dict[str, Any]]:
            arms: dict[str, list[dict]] = defaultdict(list)
            for r in rows:
                arms[r["arm_id"]].append(r)
            arm_deliveries = [{**deliveries[r["delivery_id"]], "scope_id": r["arm_id"]}
                              for r in rows if r["delivery_id"] in include and r["delivery_id"] in deliveries]
            arm_scopes = [{"scope_id": a, "eligible": 1, "region": None} for a in arms]
            pms: list[PairMetrics] = compute_pair_metrics(request, arm_scopes, arm_deliveries, outcome_rows,
                                                          secondary_rows, unit_values)
            out = []
            for arm_id in sorted(arms):
                arm_pms = [p for p in pms if p.scope_id == arm_id]
                ds = [r["delivery_id"] for r in arms[arm_id] if r["delivery_id"] in include]
                spend = sum(p.spend for p in arm_pms)
                outcomes = None if (not arm_pms or any(p.outcomes is None for p in arm_pms)) else sum(p.outcomes for p in arm_pms)
                num = sum(p.secondary_num or 0 for p in arm_pms)
                den = sum(p.secondary_den or 0 for p in arm_pms)
                sec_status = "confirmed" if arm_pms and all(p.secondary_status == "confirmed" for p in arm_pms) else (
                    "pending" if any(p.secondary_status == "pending" for p in arm_pms) else "unavailable")
                sec_val = 100.0 * num / den if sec_status == "confirmed" and den else None
                op, lim = request["secondary_operator"], float(request["secondary_limit_pct"])
                meets = None if sec_val is None else (sec_val <= lim + 1e-9 if op == "<=" else sec_val >= lim - 1e-9)
                out.append({
                    "arm_id": arm_id, "delivery_ids": ds, "ad_ids": sorted({p.ad_id for p in arm_pms}),
                    "scope_ids": sorted({deliveries[d]["scope_id"] for d in ds if d in deliveries}),
                    "spend_usd": r2(spend), "qualifying_outcomes": outcomes,
                    "cost_per_outcome": r2(spend / outcomes) if outcomes else None,
                    "secondary_num": num if sec_status == "confirmed" else None,
                    "secondary_den": den if sec_status == "confirmed" else None,
                    "secondary_value": r2(sec_val), "secondary_status": sec_status, "meets_limit": meets,
                    "outcome_reports": sorted({x for p in arm_pms for x in p.outcome_reports}),
                    "secondary_reports": sorted({x for p in arm_pms for x in p.secondary_reports}),
                })
            return out

        all_ids = {r["delivery_id"] for r in rows}
        clean = pool(all_ids - set(excluded))
        as_labelled = pool({d for d in all_ids if d in deliveries}) if excluded else None
        # 2. what changed
        arm_ads: dict[str, list[dict]] = defaultdict(list)
        played: dict[str, int | None] = {}
        for r in rows:
            if r["delivery_id"] in excluded or r["delivery_id"] not in deliveries:
                continue
            ad = ads_by_id.get(deliveries[r["delivery_id"]]["ad_id"])
            if ad and ad not in arm_ads[r["arm_id"]]:
                arm_ads[r["arm_id"]].append(ad)
            if r["delivery_id"] in played_by_delivery and ad:
                played[ad["ad_id"]] = played_by_delivery[r["delivery_id"]]
        diffs = catalog_diff(arm_ads, played)
        stated = _stated_changes([r["changed_element"] for r in rows])
        stated_n = _stated_element_count(stated)
        n_elements = max(len(diffs), stated_n or 0)
        if any(d.get("needs") == "vision" for d in diffs) and stated_n:
            n_elements = len(diffs) - 1 + stated_n
        claimed_fixed = _held_fixed(rows[0]["held_fixed"])
        def _contradicts(d: dict, f: str) -> bool:
            f = f.lower()
            if d["element"] == "copy" and "body copy" in f:
                # "original body copy" held fixed is consistent with adding or removing only an opening line.
                return not str(d.get("detail", "")).startswith("opening line")
            return d["element"].lower() in f

        contradictions = [d["element"] for d in diffs
                          if d["element"] != "media asset" and any(_contradicts(d, f) for f in claimed_fixed)]
        isolates = n_elements == 1 and not contradictions
        blockers = []
        if n_elements > 1:
            blockers.append(f"{n_elements} elements changed")
        if n_elements == 0:
            blockers.append("no difference found in the catalog or the prose")
        if "selection_bias" in flags:
            blockers.append("a treatment delivery is not a random sample (opt-in responders only)")
        if "pending_review" in flags:
            blockers.append("the outcome review for the treatment is still open at the cutoff")
        if "contamination" in flags and not excluded:
            blockers.append("the assignment problem could not be isolated to one delivery")
        if contradictions:
            blockers.append("the prose lists as fixed an element that differs in the catalog: " + ", ".join(contradictions))
        varied = [f"{d['element']}: {d['detail']}" for d in diffs] or stated[:2]
        if stated_n and any(d.get("needs") == "vision" for d in diffs):
            varied = [v for v in varied if not v.startswith("media asset")] + stated[:1]
        results.append({
            "comparison_id": cmp_id,
            "arms": clean,
            "arms_as_labelled": as_labelled,
            "delivery_roles": roles,
            "excluded_deliveries": excluded,
            "catalog_diff": diffs,
            "stated_changes": stated,
            "elements_changed": n_elements,
            "varied": varied,
            "held_fixed": [f for f in claimed_fixed if not any(c.lower() in f.lower() for c in contradictions)],
            "held_fixed_contradictions": contradictions,
            "isolates_single_element": isolates,
            "causal_claim_allowed": isolates and not blockers,
            "causal_blockers": blockers,
            "review_flags": flags,
            "needs_vision_to_name_change": any(d.get("needs") == "vision" for d in diffs) and not stated_n,
            "reported_on": max(r["reported_on"] for r in rows),
            "texts": {r["arm_id"] + ":" + r["delivery_id"]: {k: r[k] for k in ("assignment_method", "changed_element", "held_fixed")} for r in rows},
        })
    return results


def finding_text(request: dict[str, str], cmp: dict[str, Any]) -> str:
    metric = request["secondary_metric"].replace("_", " ")
    parts = []
    for a in cmp["arms"]:
        cpo = f"${a['cost_per_outcome']:.2f} per outcome" if a["cost_per_outcome"] is not None else "no confirmed cost per outcome"
        outs = a["qualifying_outcomes"] if a["qualifying_outcomes"] is not None else "pending"
        if a["secondary_value"] is not None:
            sec = (f"{metric} {a['secondary_value']:.2f}% ({a['secondary_num']} of {a['secondary_den']}; "
                   f"{'meets' if a['meets_limit'] else 'misses'} the {request['secondary_limit_pct']}% limit)")
        else:
            sec = f"{metric} {a['secondary_status']}"
        parts.append(f"{a['arm_id']} ({', '.join(a['ad_ids'])}; {', '.join(a['delivery_ids'])}): ${a['spend_usd']:.2f} spend, "
                     f"{outs} qualifying outcomes, {cpo}; {sec}")
    text = ". ".join(parts) + "."
    if cmp["excluded_deliveries"]:
        text += " Excluded from pooling: " + "; ".join(f"{d} ({why})" for d, why in cmp["excluded_deliveries"].items()) + "."
    if cmp["varied"]:
        text += " Changed: " + "; ".join(cmp["varied"]) + "."
    if cmp["causal_claim_allowed"]:
        text += " Only one element differs, so the difference can be read as the effect of that change in this audience."
    else:
        text += " The difference cannot be credited to a single change: " + "; ".join(cmp["causal_blockers"]) + "."
    return text
