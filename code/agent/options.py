"""Fixed booking menus stated in the question ("The signed media plan offers three fixed booking options").

Each option is a set of (ad, region, spend, projected outcomes, installs,
uninstalls) lines that cannot be prorated. "Buy each option at most once"
allows zero or one of each, so booking nothing is a valid plan. An option
that "overlaps" others cannot be combined with them. The chosen
combination must fit the budget, every scope and ad cap, any per-market
rate cap and the combined secondary limit computed from the projected
counts. Among feasible combinations the objective decides (most projected
outcomes, then lowest cost per outcome, then lower spend).
"""
from __future__ import annotations

import itertools
import re
from typing import Any

from .allocate import Candidate, money, select_ad_limit

MENU = re.compile(r"fixed booking options|each option at most once", re.I)
NUM = r"(\d+(?:\.\d+)?)"
SINGLE = re.compile(rf"([A-Z][\w-]*(?: [\w-]+)*?): spend \${NUM} on (ad_\d+) in ([A-Z][\w .'-]+?) for (\d+) qualifying \w+ "
                    rf"from (\d+) installs with (\d+) expected uninstalls?\.")
BUNDLE = re.compile(rf"([A-Z][\w-]*(?: [\w-]+)*?): spend \${NUM} on ([A-Z][\w .'-]+?) (ad_\d+) for (\d+) qualifying \w+ "
                    rf"and \${NUM} on ([A-Z][\w .'-]+?) (ad_\d+) for (\d+)\.")
BUNDLE_INSTALLS = re.compile(r"bundle projects (\d+) uninstalls? from (\d+) ([A-Z][\w .'-]+?) installs and (\d+) from (\d+) ([A-Z][\w .'-]+?) installs")
OVERLAP = re.compile(r"The (\w+) overlaps (?:both|all) standalone buys", re.I)
MARKET_CAP = re.compile(r"(\d+(?:\.\d+)?)% \w+ cap in every funded market", re.I)


def parse_menu(question: str) -> dict[str, Any] | None:
    if not MENU.search(question):
        return None
    options: list[dict[str, Any]] = []
    for m in SINGLE.finditer(question):
        options.append({"name": m.group(1), "lines": [{
            "ad_id": m.group(3), "region": m.group(4).strip(), "spend": float(m.group(2)), "outcomes": int(m.group(5)),
            "installs": int(m.group(6)), "uninstalls": int(m.group(7))}], "standalone": True, "text": m.group(0)})
    for m in BUNDLE.finditer(question):
        lines = [{"ad_id": m.group(4), "region": m.group(3).strip(), "spend": float(m.group(2)), "outcomes": int(m.group(5))},
                 {"ad_id": m.group(8), "region": m.group(7).strip(), "spend": float(m.group(6)), "outcomes": int(m.group(9))}]
        bi = BUNDLE_INSTALLS.search(question)
        if bi:
            per_region = {bi.group(3).strip(): (int(bi.group(1)), int(bi.group(2))),
                          bi.group(6).strip(): (int(bi.group(4)), int(bi.group(5)))}
            for ln in lines:
                if ln["region"] in per_region:
                    ln["uninstalls"], ln["installs"] = per_region[ln["region"]]
        options.append({"name": m.group(1), "lines": lines, "standalone": False, "text": m.group(0)})
    if not options:
        return {"options": [], "unparsed": True}
    overlap = bool(OVERLAP.search(question))
    cap = MARKET_CAP.search(question)
    return {"options": options, "bundle_excludes_standalone": overlap,
            "per_market_cap_pct": float(cap.group(1)) if cap else None,
            "combined_secondary": bool(re.search(r"combined projected", question, re.I)), "unparsed": False}


def _rate(u: int | None, i: int | None) -> float | None:
    return None if u is None or not i else 100.0 * u / i


def choose(request: dict[str, str], menu: dict[str, Any], scopes: list[dict], limits: list[dict],
           excluded: dict[tuple[str, str], str]) -> tuple[list[dict], Any, list[Candidate], dict[str, Any]]:
    budget = float(request["budget_usd"])
    limit_pct = float(request["secondary_limit_pct"])
    op = request["secondary_operator"]
    as_of = request["as_of"]
    by_region: dict[str, list[dict]] = {}
    for s in scopes:
        for key in (s.get("region"), s.get("country")):
            if key:
                by_region.setdefault(key, []).append(s)

    def ok(v: float, lim: float) -> bool:
        return v <= lim + 1e-9 if op == "<=" else v >= lim - 1e-9

    # Resolve each line to a scope and check its caps.
    notes: dict[str, list[str]] = {}
    for opt in menu["options"]:
        problems = []
        for ln in opt["lines"]:
            cands = [s for s in by_region.get(ln["region"], []) if s["eligible"]]
            if not cands:
                problems.append(f"{ln['region']} has no eligible scope")
                continue
            s = cands[0]
            ln["scope_id"] = s["scope_id"]
            if (ln["ad_id"], s["scope_id"]) in excluded:
                problems.append(f"{ln['ad_id']} in {ln['region']}: {excluded[(ln['ad_id'], s['scope_id'])]}")
            if s["max_spend_usd"] is not None and ln["spend"] > float(s["max_spend_usd"]) + 1e-9:
                problems.append(f"{ln['region']} scope cap ${money(float(s['max_spend_usd']))} < ${money(ln['spend'])}")
            lim, _ = select_ad_limit(limits, s["scope_id"], ln["ad_id"], as_of)
            if lim is not None and lim["max_spend_usd"] is not None and ln["spend"] > float(lim["max_spend_usd"]) + 1e-9:
                problems.append(f"{lim['limit_id']} caps {ln['ad_id']} at ${money(float(lim['max_spend_usd']))}")
            ln["limit_id"] = lim["limit_id"] if lim else None
        notes[opt["name"]] = problems

    evaluated = []
    names = [o["name"] for o in menu["options"]]
    for r in range(0, len(names) + 1):
        for combo in itertools.combinations(menu["options"], r):
            reasons = []
            if menu["bundle_excludes_standalone"] and any(not o["standalone"] for o in combo) and len(combo) > 1:
                reasons.append("the bundle overlaps the standalone buys")
            for o in combo:
                reasons += notes[o["name"]]
            lines = [ln for o in combo for ln in o["lines"]]
            spend = sum(ln["spend"] for ln in lines)
            if spend > budget + 1e-9:
                reasons.append(f"${money(spend)} exceeds the ${money(budget)} budget")
            per_market: dict[str, list[int]] = {}
            for ln in lines:
                acc = per_market.setdefault(ln["region"], [0, 0])
                acc[0] += ln.get("uninstalls") or 0
                acc[1] += ln.get("installs") or 0
            if menu["per_market_cap_pct"] is not None:
                for reg, (u, i) in per_market.items():
                    rate = _rate(u, i)
                    if rate is not None and rate > menu["per_market_cap_pct"] + 1e-9:
                        reasons.append(f"{reg} projects {u}/{i} = {rate:.2f}% above the {menu['per_market_cap_pct']:g}% market cap")
            tu = sum(v[0] for v in per_market.values())
            ti = sum(v[1] for v in per_market.values())
            combined = _rate(tu, ti)
            if lines and combined is not None and not ok(combined, limit_pct):
                reasons.append(f"combined {tu}/{ti} = {combined:.2f}% misses the {op} {limit_pct:g}% limit")
            if lines and any(ln.get("installs") is None for ln in lines):
                reasons.append("projected installs missing for a line")
            outcomes = sum(ln["outcomes"] for ln in lines)
            evaluated.append({"options": [o["name"] for o in combo], "spend": money(spend), "outcomes": outcomes,
                              "uninstalls": tu, "installs": ti, "combined_rate_pct": round(combined, 2) if combined is not None else None,
                              "feasible": not reasons, "reasons": reasons, "lines": lines})
    feasible = [e for e in evaluated if e["feasible"]]
    if request["objective"] == "cost_per_outcome":
        key = lambda e: (e["outcomes"] > 0, -(e["spend"] / e["outcomes"]) if e["outcomes"] else 0, e["outcomes"])
    else:
        key = lambda e: (e["outcomes"], -e["spend"])
    best = max(feasible, key=key) if feasible else None
    allocations = []
    candidates: list[Candidate] = []
    if best and best["lines"]:
        agg: dict[tuple[str, str], float] = {}
        for ln in best["lines"]:
            agg[(ln["ad_id"], ln["scope_id"])] = agg.get((ln["ad_id"], ln["scope_id"]), 0.0) + ln["spend"]
        for (aid, sid), amt in sorted(agg.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            allocations.append({"ad_variant_id": aid, "scope": {"scope_id": sid}, "allocation_usd": money(amt)})
            candidates.append(Candidate(ad_id=aid, scope_id=sid, fundable=True, allocated_usd=amt,
                                        cap_sources=[f"fixed option(s) {', '.join(best['options'])}"]))
    spent = sum(a["allocation_usd"] for a in allocations)
    detail = {"menu": menu, "evaluated": [{k: v for k, v in e.items() if k != "lines"} for e in evaluated],
              "chosen": {k: v for k, v in best.items() if k != "lines"} if best else None}
    return allocations, money(max(budget - spent, 0.0)), candidates, detail
