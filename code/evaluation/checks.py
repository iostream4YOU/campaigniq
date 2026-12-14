"""Independent checks used by the evaluator.

These are written separately from the agent's modules (no imports from
``agent.planner``, ``agent.creative_requirements``, ``agent.comparisons``,
``agent.test_quotes``, ``agent.options`` or ``agent.bounds``) so that a bug in
the agent is not silently repeated here. They read the dataset directly.

Two kinds of finding are produced:

* numerical: a number, cap, date or citation that can be recomputed and is wrong;
* semantic: a requirement the request or a governing limit sets that the plan
  does not demonstrably meet (unverified creative condition, missing asked-for
  item, unsupported causal claim, contaminated pooling).
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, timedelta
from typing import Any

BOILER = re.compile(r"^(Approved|Standard|Routine|No creative|Media plan)\b", re.I)
WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def _int(s: str) -> int:
    return int(s) if s.isdigit() else WORDS[s.lower()]


def governing_limit(store, req: dict, ad_id: str, scope_id: str) -> dict | None:
    rows = store.q("SELECT * FROM ad_limits.ad_limits WHERE ad_id=? AND scope_id=? AND reported_on<=? AND effective_on<=? "
                   "ORDER BY effective_on DESC, reported_on DESC, limit_id DESC LIMIT 1",
                   (ad_id, scope_id, req["as_of"], req["as_of"]))
    return rows[0] if rows else None


def played_ms(store, req: dict, ad_id: str, scope_id: str) -> int | None:
    rows = store.q("SELECT MAX(v.segment_end_ms) m FROM video_segment_metrics.video_segment_metrics v "
                   "JOIN delivery_report.delivery_report d ON d.delivery_id=v.delivery_id "
                   "WHERE d.ad_id=? AND d.scope_id=? AND d.delivery_date<=? AND v.reported_on<=?",
                   (ad_id, scope_id, req["as_of"], req["as_of"]))
    return rows[0]["m"] if rows and rows[0]["m"] is not None else None


# -- creative restrictions (structured parts only) -------------------------------
def structured_creative_violations(store, req: dict, ad: dict, limit_text: str, played: int | None) -> list[str]:
    out = []
    ctas = [r["cta"] for r in store.q("SELECT DISTINCT cta FROM ads.ads WHERE cta IS NOT NULL AND cta<>''")]
    for sent in re.split(r"(?<=[.;])\s+", limit_text):
        low = sent.lower()
        for cta in sorted(ctas, key=len, reverse=True):
            i = low.find(cta.lower())
            if i < 0:
                continue
            before = low[max(0, i - 40):i]
            if re.search(r"\b(not|no|instead of|rather than|replac\w*|drop|remove|avoid)\b", before):
                if (ad.get("cta") or "").lower() == cta.lower():
                    out.append(f"limit forbids CTA “{cta}” and the ad uses it")
            elif re.search(r"\b(keep|use|must|requires?|only|read|show|retain)\b", low[:i + len(cta) + 30]):
                if (ad.get("cta") or "").lower() != cta.lower():
                    out.append(f"limit requires CTA “{cta}”, ad has “{ad.get('cta')}”")
            break
        m = re.search(r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)-second (?:slot|maximum|limit|cut)|"
                      r"maximum (?:of )?(\d+|one|two|three|four|five|six) seconds?", low)
        if m and played is not None:
            secs = _int(m.group(1) or m.group(2))
            if played > secs * 1000 + 250:
                out.append(f"played {played} ms exceeds the {secs}-second limit")
    return out


def creative_checks(store, req: dict, allocs: list[dict], trace: dict | None) -> tuple[list[str], list[str]]:
    numerical, semantic = [], []
    for a in allocs:
        aid, sid = a["ad_variant_id"], a["scope"]["scope_id"]
        lim = governing_limit(store, req, aid, sid)
        if not lim or BOILER.search(lim["reason"]) or not re.search(
                r"\b(crop|frame|frames|caption|artwork|played|footage|CTA|button|logo|sound|audio|image|still|on screen|"
                r"legible|visible|opening|shot|render|label|wording|show|shows|shown|display\w*|served|hero|inset|scene|depict\w*)\b", lim["reason"], re.I):
            continue
        ad = (store.q("SELECT * FROM ads.ads WHERE ad_id=?", (aid,)) or [{}])[0]
        for v in structured_creative_violations(store, req, ad, lim["reason"], played_ms(store, req, aid, sid)):
            numerical.append(f"{aid}/{sid} funded against {lim['limit_id']}: {v}")
        chk = (trace or {}).get("creative_checks", {}).get(f"{aid}/{sid}")
        if chk is None or chk.get("status") not in ("satisfied", "no_restriction"):
            semantic.append(f"{aid}/{sid} funded while {lim['limit_id']} restriction is "
                            f"{'not checked' if chk is None else chk.get('status')}")
    return numerical, semantic


# -- shared caps ---------------------------------------------------------------
def shared_cap_violation(store, req: dict, allocs: list[dict]) -> list[str]:
    q = req["question"]
    caps = [(d, float(v)) for d, v in re.findall(r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+(?:\.\d+)?)", q)]
    caps = [c for c in caps if c[0] <= req["as_of"]]
    if not caps:
        return []
    cap = sorted(caps)[-1][1]
    m = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", q)
    if m:
        covered = {m.group(1), m.group(2)}
        total = sum(float(a["allocation_usd"]) for a in allocs if a["ad_variant_id"] in covered)
        label = f"{m.group(1)} + {m.group(2)}"
    else:
        m = re.search(r"shared cap covers ([A-Z][\w .'-]+?) and ([A-Z][\w .'-]+?) together", q)
        if not m:
            return []
        regions = {m.group(1).strip(), m.group(2).strip()}
        scopes = {s["scope_id"] for s in store.q("SELECT scope_id, region, country FROM case_scopes.case_scopes WHERE case_id=?",
                                                    (req["case_id"],)) if s["region"] in regions or s["country"] in regions}
        total = sum(float(a["allocation_usd"]) for a in allocs if a["scope"]["scope_id"] in scopes)
        label = " + ".join(sorted(regions))
    return [f"shared cap ${cap:g} for {label} exceeded: ${total:g}"] if total > cap + 1e-6 else []


# -- A/B comparisons -------------------------------------------------------------
CONTAMINATION = re.compile(r"refill|replenish|recorded separately|legacy|overlap|unlinked|expansion", re.I)
CAUSAL = re.compile(r"\b(caused|drove|led to|is responsible for|because of the|proves|resulted in|credited to the|lifted)\b", re.I)
HEDGE = re.compile(r"cannot be credited|can't be credited|not attributable|confounded|no single change|cannot be attributed|"
                   r"not a clean|contaminated|cannot isolate|more than one element", re.I)


def comparison_checks(store, req: dict, cmps: list[dict]) -> tuple[list[str], list[str]]:
    numerical, semantic = [], []
    for c in cmps:
        if c.get("status") != "analyzed" or not c.get("comparison_id"):
            continue
        rows = store.q("SELECT * FROM ab_tests.ab_tests WHERE comparison_id=? AND reported_on<=?", (c["comparison_id"], req["as_of"]))
        bad = {r["delivery_id"] for r in rows if CONTAMINATION.search(r["assignment_method"] or "")
               and re.search(r"^Refill delivery|Scope recorded separately from the main panel", r["assignment_method"] or "")}
        used = {d for a in c.get("arm_results", []) for d in a.get("delivery_ids", [])}
        for d in sorted(bad & used):
            semantic.append(f"{c['comparison_id']}: pools {d}, a refill/off-panel delivery recorded separately")
        # elements changed between arms (catalog fields of the first ad in each arm)
        arm_ads = {}
        for r in rows:
            ad = store.q("SELECT a.* FROM ads.ads a JOIN delivery_report.delivery_report d ON d.ad_id=a.ad_id WHERE d.delivery_id=?",
                         (r["delivery_id"],))
            if ad:
                arm_ads.setdefault(r["arm_id"], ad[0])
        changed = set()
        ads = list(arm_ads.values())
        for x in ads[1:]:
            for f in ("ad_copy", "cta", "media_path"):
                if (x.get(f) or "") != (ads[0].get(f) or ""):
                    changed.add(f)
        # served span of each arm from its segment reports (known by the cutoff): a different span is a second change
        spans = []
        for arm in sorted({r["arm_id"] for r in rows}):
            dids = [r["delivery_id"] for r in rows if r["arm_id"] == arm]
            seg = store.q(f"SELECT MIN(segment_start_ms) s, MAX(segment_end_ms) e FROM video_segment_metrics.video_segment_metrics "
                          f"WHERE delivery_id IN ({','.join('?' * len(dids))}) AND reported_on<=?", (*dids, req["as_of"]))
            if seg and seg[0]["e"] is not None:
                spans.append((seg[0]["s"], seg[0]["e"]))
        if len(spans) > 1 and any(abs(x[1] - spans[0][1]) > 250 or abs(x[0] - spans[0][0]) > 250 for x in spans[1:]):
            changed.add("served segment span")
        stated = " ".join(r["changed_element"] or "" for r in rows)
        multi = len(changed) > 1 or bool(re.search(r"\bboth\b[^.]*\band\b", stated))
        methods = " ".join(r["assignment_method"] or "" for r in rows)
        biased = bool(re.search(r"only [\w\s-]+ that responded|opt-in|still open", methods, re.I))
        finding = c.get("finding") or ""
        if CAUSAL.search(finding) and not HEDGE.search(finding) and (multi or bad or biased):
            why = "several elements changed" if multi else ("arms are contaminated" if bad else "assignment or review is not clean")
            semantic.append(f"{c['comparison_id']}: causal claim in finding while {why}")
    return numerical, semantic


# -- worst-case audit bound ---------------------------------------------------------
def worst_case(store, req: dict, entry: dict) -> str | None:
    q = req["question"]
    if "worst-case rate" not in q:
        return None
    m = re.search(r"(\d+)-\w+ cohort: (\d+) have been adjudicated and (\w+) (?:are|is) unresolved", q)
    k = re.search(r"can add at most (\w+)", q)
    r = re.search(r"records (\d+) \w+ among", q)
    lim = re.search(r"worst-case rate to be at or below the (\d+(?:\.\d+)?)%", q)
    if not (m and k and r and lim):
        return "question states a worst-case rule the evaluator cannot parse"
    worst = 100.0 * (int(r.group(1)) + _int(m.group(3)) * _int(k.group(1))) / int(m.group(1))
    sec = entry["secondary"]
    meets = worst <= float(lim.group(1)) + 1e-9
    if abs((sec.get("value") or -1) - round(worst, 2)) > 0.011 or sec.get("meets_limit") != meets:
        return f"{entry['ad_variant_id']}: worst-case {sec.get('value')}/{sec.get('meets_limit')} vs {worst:.2f}/{meets}"
    return "ok"


# -- proposed tests -------------------------------------------------------------
def _date(txt: str, as_of: str) -> str | None:
    m = re.search(r"\d{4}-\d{2}-\d{2}", txt)
    if m:
        return m.group(0)
    m = re.search(r"(" + "|".join(MONTHS) + r") (\d{1,2})", txt, re.I)
    if not m:
        return None
    y = int(as_of[:4])
    d = date(y, MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
    if (date.fromisoformat(as_of) - d).days > 180:
        d = date(y + 1, d.month, d.day)
    return d.isoformat()


def quoted_test_slots(store, req: dict) -> list[dict]:
    """Independent reading of signed test quotes in limits visible at the cutoff."""
    rows = store.q("SELECT l.* FROM ad_limits.ad_limits l JOIN case_scopes.case_scopes s ON s.scope_id=l.scope_id "
                   "WHERE s.case_id=? AND l.reported_on<=? AND l.effective_on<=?", (req["case_id"], req["as_of"], req["as_of"]))
    slots = []
    for l in rows:
        t = l["reason"]
        review = re.search(r"llow (\w+) (?:more )?days after delivery", t)
        start = re.search(r"(?:test slot is|Start|begins) ([A-Z][a-z]+ \d{1,2}|\d{4}-\d{2}-\d{2})", t)
        if not (review and start):
            continue
        rd, sd = _int(review.group(1)), _date(start.group(1), req["as_of"])
        named = re.findall(r"([A-Z][a-z]+) costs \$(\d+(?:\.\d+)?) total, needs (\d+)[^.]*?(\d+) (?:available|approved unique users) per arm"
                           r"[^.]*?|([A-Z][a-z]+) costs", t)
        for m in re.finditer(r"([A-Z][a-z]+) costs \$(\d+(?:\.\d+)?) total,([^.]*)\.", t):
            body = m.group(3)
            need = re.search(r"needs (\d+)", body)
            rate = re.search(r"(\d+) per arm per day", body)
            avail = re.search(r"(\d+) (?:available|approved unique users) per arm", body)
            if need and rate and avail:
                slots.append({"slot": m.group(1).lower(), "cost": float(m.group(2)), "need": int(need.group(1)),
                              "avail": int(avail.group(1)), "rate": int(rate.group(1)), "review": rd, "start": sd})
        pa = re.search(r"\$(\d+(?:\.\d+)?) (?:for each|per) arm", t)
        if pa and not named:
            setup = re.search(r"setup is \$(\d+(?:\.\d+)?)", t)
            need = re.search(r"(?:book|takes) (\d+)", t)
            rate = re.search(r"(\d+) assigned per arm per day|assign (\d+) per arm each day", t)
            avail = re.search(r"(\d+) available per arm", t)
            if need and rate and avail:
                slots.append({"slot": "signed", "cost": 2 * float(pa.group(1)) + (float(setup.group(1)) if setup else 0.0),
                              "need": int(need.group(1)), "avail": int(avail.group(1)),
                              "rate": int(rate.group(1) or rate.group(2)), "review": rd, "start": sd})
    for s in slots:
        s["result"] = (date.fromisoformat(s["start"]) + timedelta(days=math.ceil(s["need"] / s["rate"]) + s["review"])).isoformat()
    return slots


def test_checks(store, req: dict, cmps: list[dict], unallocated: float) -> tuple[list[str], list[str]]:
    numerical, semantic = [], []
    q = req["question"]
    proposals = [c for c in cmps if c.get("status") == "proposed"]
    slots = quoted_test_slots(store, req)
    dl = re.search(r"\bby (?:the )?([A-Z][a-z]+ \d{1,2})\b|([A-Z][a-z]+ \d{1,2}) result deadline", q)
    deadline = _date(dl.group(1) or dl.group(2), req["as_of"]) if dl else None
    per_arm = re.search(r"at least \$(\d+(?:\.\d+)?) of media per arm(?: plus a one-time \$(\d+(?:\.\d+)?) setup fee)?", q)
    if not proposals:
        return numerical, semantic
    p = proposals[0]
    if slots:
        for s in slots:
            s["ok"] = s["avail"] >= s["need"] and (deadline is None or s["result"] <= deadline) and unallocated + 1e-9 >= s["cost"]
        feasible = [s for s in slots if s["ok"]]
        exp = max(feasible, key=lambda s: s["need"]) if feasible else min(slots, key=lambda s: s["cost"])
        if p.get("estimated_cost_usd") is None or abs(float(p["estimated_cost_usd"]) - exp["cost"]) > 0.005:
            numerical.append(f"proposed test cost {p.get('estimated_cost_usd')} vs signed quote ${exp['cost']:g} ({exp['slot']})")
        if deadline is not None:
            if "fits_deadline" not in p:
                semantic.append("request gives a result deadline but the proposed test has no fits_deadline")
            elif bool(p["fits_deadline"]) != (exp["result"] <= deadline):
                numerical.append(f"fits_deadline {p['fits_deadline']} vs result {exp['result']} and deadline {deadline}")
        if "fits_budget" in p and bool(p["fits_budget"]) != (unallocated + 1e-9 >= exp["cost"]):
            numerical.append(f"fits_budget {p['fits_budget']} vs ${exp['cost']:g} against ${unallocated:g}")
    elif per_arm:
        cost = 2 * float(per_arm.group(1)) + float(per_arm.group(2) or 0)
        if p.get("estimated_cost_usd") is None or abs(float(p["estimated_cost_usd"]) - cost) > 0.005:
            numerical.append(f"proposed test cost {p.get('estimated_cost_usd')} vs ${cost:g} from the question")
    return numerical, semantic


# -- asked-for items ------------------------------------------------------------
TEST_ASK = re.compile(r"\b(propose|recommend|suggest|design|give|specify|draft|sketch|plan|price|set up)\b[^.?]*"
                      r"\b(follow-up|A/B|test|comparison|experiment|trial)\b|how would you test|both arms can|feasible slot|"
                      r"meaningful [\w-]+ test|clean comparison", re.I)
CONDITIONAL_TEST = re.compile(r"test for (ad_\d+) only if the current cohort has a settled count of zero")


def settled_zero(store, req: dict, ad_id: str) -> bool:
    rows = store.q("SELECT d.delivery_id FROM delivery_report.delivery_report d JOIN case_scopes.case_scopes s ON s.scope_id=d.scope_id "
                   "WHERE s.case_id=? AND s.eligible=1 AND d.ad_id=? AND d.delivery_date<=?", (req["case_id"], ad_id, req["as_of"]))
    if not rows:
        return False
    for r in rows:
        o = store.q("SELECT count FROM outcome_reports.outcome_reports WHERE delivery_id=? AND event=? AND reported_on<=? "
                    "ORDER BY reported_on DESC, report_id DESC LIMIT 1", (r["delivery_id"], req["success_event"], req["as_of"]))
        if not o or o[0]["count"] != 0:
            return False
    return True


def asked_items(req: dict, raw: dict, store=None) -> list[str]:
    q = req["question"]
    cmps = json.loads(raw["comparisons_json"])
    recs = json.loads(raw["creative_recommendations_json"])
    rationale = raw["rationale"]
    out = []
    has_test = any(c.get("status") == "proposed" for c in cmps)
    cond = CONDITIONAL_TEST.search(q)
    if cond and store is not None:
        need = settled_zero(store, req, cond.group(1))
        if need and not has_test:
            out.append(f"{cond.group(1)} has a settled count of zero, so the requested follow-up test is required")
        if not need and has_test:
            out.append(f"test proposed although {cond.group(1)} does not have a settled count of zero")
    elif TEST_ASK.search(re.sub(r"[^.?]*\bif needed\b[^.?]*[.?]", "", q)) and not has_test:
        out.append("request asks for a test but no proposed comparison is given")
    if re.search(r"cite the (?:specific )?(?:timestamp|image detail|line of copy|detail)|idea from the peer creative|"
                 r"what must be displayed", q, re.I) and not recs:
        out.append("request asks for a cited creative detail but no creative recommendation is given")
    if re.search(r"best- and worst-case", q) and not re.search(r"worst", rationale, re.I):
        out.append("request asks for best- and worst-case rates; rationale does not report them")
    if re.search(r"State the planned counts", q) and not re.search(r"\d+ projected", rationale):
        out.append("request asks for planned counts; rationale does not state them")
    if re.search(r"Report both completed arms|Report the (?:primary and secondary )?results for each arm", q) and \
            not any(c.get("status") == "analyzed" for c in cmps):
        out.append("request asks for completed arms but no analyzed comparison is given")
    return out


# -- citations belong to the case -------------------------------------------------
def case_universe(store, req: dict) -> set[str]:
    cid = req["case_id"]
    ids = {cid, req.get("campaign_id", "")}
    scopes = [r["scope_id"] for r in store.q("SELECT scope_id FROM case_scopes.case_scopes WHERE case_id=?", (cid,))]
    ids |= set(scopes)
    mentioned = set(re.findall(r"\b(?:delivery|ad|scope)_\d+\b", req["question"]))
    ids |= mentioned
    ph = ",".join("?" * len(scopes)) or "''"
    dels = store.q(f"SELECT delivery_id, ad_id, scope_id FROM delivery_report.delivery_report WHERE scope_id IN ({ph})", scopes)
    ments = [m for m in mentioned if m.startswith("delivery_")]
    if ments:
        dels += store.q(f"SELECT delivery_id, ad_id, scope_id FROM delivery_report.delivery_report WHERE delivery_id IN "
                        f"({','.join('?' * len(ments))})", ments)
    peers = store.q("SELECT ad_id FROM ads.ads WHERE campaign_id=? AND ad_source='peer'", (req.get("campaign_id"),))
    ids |= {p["ad_id"] for p in peers}
    if peers:
        dels += store.q(f"SELECT delivery_id, ad_id, scope_id FROM delivery_report.delivery_report WHERE ad_id IN "
                        f"({','.join('?' * len(peers))})", [p["ad_id"] for p in peers])
    for d in dels:
        ids |= {d["delivery_id"], d["ad_id"], d["scope_id"]}
    dids = [d["delivery_id"] for d in dels]
    if dids:
        dp = ",".join("?" * len(dids))
        for sql in (f"SELECT report_id i FROM outcome_reports.outcome_reports WHERE delivery_id IN ({dp})",
                    f"SELECT report_id i FROM secondary_reports.secondary_reports WHERE delivery_id IN ({dp})",
                    f"SELECT segment_report_id i FROM video_segment_metrics.video_segment_metrics WHERE delivery_id IN ({dp})",
                    f"SELECT comparison_id i FROM ab_tests.ab_tests WHERE delivery_id IN ({dp})"):
            ids |= {r["i"] for r in store.q(sql, dids)}
    all_scopes = list({d["scope_id"] for d in dels} | set(scopes))
    if all_scopes:
        ids |= {r["limit_id"] for r in store.q(f"SELECT limit_id FROM ad_limits.ad_limits WHERE scope_id IN "
                                               f"({','.join('?' * len(all_scopes))})", all_scopes)}
    return ids


def citation_scope(store, req: dict, refs: list[dict]) -> list[str]:
    universe = case_universe(store, req)
    out = []
    for e in refs:
        sid = e.get("source_id", "")
        if sid and sid not in universe and not sid.startswith("campaign_"):
            out.append(f"evidence {sid} is not linked to {req['case_id']}")
    return out


# -- single signed block: projected net value must be positive for net_value requests --------
def block_net_value(store, req: dict, allocs: list[dict]) -> list[str]:
    if req["objective"] != "net_value":
        return []
    out = []
    incentive = float(req.get("incentive_cost_usd") or 0)
    for a in allocs:
        lim = governing_limit(store, req, a["ad_variant_id"], a["scope"]["scope_id"])
        if not lim:
            continue
        m = re.search(r"Contribution is \$(\d+(?:\.\d+)?) per qualifying", lim["reason"])
        if not m or not re.search(r"full \$\d+|indivisible|complete block|whole", lim["reason"], re.I):
            continue
        rows = store.q("SELECT d.delivery_id, d.spend_usd FROM delivery_report.delivery_report d WHERE d.ad_id=? AND d.scope_id=? "
                       "AND d.delivery_date<=?", (a["ad_variant_id"], a["scope"]["scope_id"], req["as_of"]))
        spend = sum(r["spend_usd"] for r in rows)
        outcomes = 0
        for r in rows:
            o = store.q("SELECT count FROM outcome_reports.outcome_reports WHERE delivery_id=? AND event=? AND reported_on<=? "
                        "ORDER BY reported_on DESC, report_id DESC LIMIT 1", (r["delivery_id"], req["success_event"], req["as_of"]))
            if not o or o[0]["count"] is None:
                outcomes = None
                break
            outcomes += o[0]["count"]
        price = float(a["allocation_usd"])
        if outcomes is None or not spend:
            out.append(f"{a['ad_variant_id']}: block booked without settled history to project from")
            continue
        net = math.floor(price * outcomes / spend + 1e-9) * (float(m.group(1)) - incentive) - price
        if net <= 0:
            out.append(f"{a['ad_variant_id']}: block projects net value ${net:.2f} (not positive)")
    return out
