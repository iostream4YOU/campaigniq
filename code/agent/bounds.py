"""Worst-case secondary rates for a fixed audit cohort stated in the question.

Pattern: "It covers a fixed 100-checkout cohort: 98 have been adjudicated and
two are unresolved. ... each unresolved checkout can add at most one misroute
and the denominator stays 100. The audit handoff records 0 misroutes among
the 98 adjudicated checkouts. Require the Spanish variant's worst-case rate
to be at or below the 2% limit".

The bound applies only to a pending secondary report whose denominator equals
the cohort size; the variant named in the question is matched by the language
of the ad copy. Best case = recorded / cohort, worst case = (recorded +
unresolved x max-per-unresolved) / cohort, and the limit is checked on the
worst case. When the variant cannot be matched to exactly one pending pair,
nothing is applied and the sentence stays an open item.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .creative_requirements import WORD_NUM, _language_of

N = r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten|zero)"


def _n(s: str) -> int:
    return int(s) if s.isdigit() else (0 if s == "zero" else WORD_NUM[s])


def parse(question: str) -> dict[str, Any] | None:
    if not re.search(r"worst-case rate", question, re.I):
        return None
    cohort = re.search(rf"fixed {N}-\w+ cohort: {N} have been adjudicated and {N} (?:are|is) unresolved", question)
    per = re.search(rf"each unresolved \w+ can add at most {N}", question)
    rec = re.search(rf"records {N} \w+ among the {N} adjudicated", question)
    req = re.search(r"Require the (\w+) variant’?'?s worst-case rate to be at or (below|above) the (\d+(?:\.\d+)?)% limit", question)
    if not (cohort and per and rec and req):
        return {"parsed": False}
    return {"parsed": True, "cohort": _n(cohort.group(1)), "adjudicated": _n(cohort.group(2)), "unresolved": _n(cohort.group(3)),
            "max_per_unresolved": _n(per.group(1)), "recorded": _n(rec.group(1)), "variant": req.group(1),
            "direction": req.group(2), "limit_pct": float(req.group(3))}


def apply(spec: dict[str, Any], pairs: list, ads_by_id: dict[str, dict], secondary_rows: list[dict]) -> dict[str, Any]:
    if not spec or not spec.get("parsed"):
        return {"applied": False, "reason": "not parsed"}
    den_by_report = {r["report_id"]: r["denominator"] for r in secondary_rows}
    targets = [p for p in pairs if p.eligible and p.secondary_status == "pending"
               and any(den_by_report.get(rid) == spec["cohort"] for rid in p.secondary_reports)
               and (_language_of(ads_by_id.get(p.ad_id, {}).get("ad_copy") or "")[0] or "").lower() == spec["variant"].lower()]
    if len(targets) != 1:
        return {"applied": False, "reason": f"{len(targets)} pending pairs match the {spec['variant']} variant"}
    p = targets[0]
    den = spec["cohort"]
    best = spec["recorded"]
    worst = spec["recorded"] + spec["unresolved"] * spec["max_per_unresolved"]
    allowed = math.floor(spec["limit_pct"] * den / 100 + 1e-9)
    p.secondary_num, p.secondary_den, p.secondary_value = worst, den, 100.0 * worst / den
    p.secondary_status = "worst_case_bound"
    p.meets_limit = (100.0 * worst / den) <= spec["limit_pct"] + 1e-9 if spec["direction"] == "below" else \
        (100.0 * best / den) >= spec["limit_pct"] - 1e-9
    return {"applied": True, "ad_id": p.ad_id, "scope_id": p.scope_id, "best_case_pct": round(100.0 * best / den, 2),
            "worst_case_pct": round(100.0 * worst / den, 2), "best_case": f"{best}/{den}", "worst_case": f"{worst}/{den}",
            "max_additional_tolerated": max(allowed - spec["recorded"], 0), "meets_limit": p.meets_limit,
            "report_ids": p.secondary_reports}
