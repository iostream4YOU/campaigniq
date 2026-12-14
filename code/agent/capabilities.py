"""Classify which steps of a case need language or vision understanding.

The result drives two things: which inference tasks the planner attempts, and
the benchmark's view of how many cases the deterministic core can settle on
its own.
"""
from __future__ import annotations

import re
from typing import Any

from .constraints import Constraints
from .creative import CREATIVE_CONDITION

BOILERPLATE_LIMIT = re.compile(
    r"^(Placement approval for this variant and segment|Provisional clearance before the placement review|"
    r"Next release for|Updated operations approval for|Signed [\w\s]+ clearance for|The dealer can support|"
    r"[\w\s]+ operations cleared up to|The dealer on this route has no remaining|Current signed spend clearance|"
    r"Current approved ceiling|Approved local backup capacity|Earlier provisional allocation limit|"
    r"Next allocation window|Revised placement clearance|Earlier provisional booking quote|Provisional allocation before review|"
    r"Signed indivisible booking for the next flight: \$\d+ total, one market and ad\. This is the full block price|"
    r"Signed account finance terms for this full|Next-cycle finance revision|The available stock supports only)",
    re.I,
)


def assess(cons: Constraints, limits: list[dict], comparisons: list[dict], ads: list[dict],
           reference_ok: bool | None) -> dict[str, Any]:
    llm: list[str] = []
    vision: list[str] = []

    if cons.unparsed:
        llm.append(f"{len(cons.unparsed)} question sentence(s) with figures or IDs not covered by a pattern")
    if cons.asks.get("proposed_test") or cons.zero_settled_test_ad:
        llm.append("test design: choose the single element to vary and justify it")
    if cons.asks.get("peer_benchmark"):
        llm.append("peer benchmark comparability (goal, audience, window)")
        vision.append("peer creative idea needs the peer image or video")
    if cons.reference_delivery_ids and reference_ok is None:
        llm.append("reference extract could not be classified")
    for cmp in comparisons:
        if cmp["review_flags"]:
            llm.append(f"{cmp['comparison_id']} prose: {', '.join(cmp['review_flags'])}")
        if "verify_served_creative" in cmp["review_flags"]:
            vision.append(f"{cmp['comparison_id']}: verify which creative each arm served")
    creative_limits = [l for l in limits if not BOILERPLATE_LIMIT.search(l["reason"]) and CREATIVE_CONDITION.search(l["reason"])]
    other_limits = [l for l in limits if not BOILERPLATE_LIMIT.search(l["reason"]) and l not in creative_limits]
    if creative_limits:
        vision.append("ad-limit conditions on creative content: " + ", ".join(l["limit_id"] for l in creative_limits))
    if other_limits:
        llm.append("non-standard ad-limit wording: " + ", ".join(l["limit_id"] for l in other_limits))
    if cons.asks.get("creative_citation") or cons.asks.get("placement_review") or cons.asks.get("new_creative"):
        media = [a for a in ads if (a.get("media_path") or "").strip()]
        if media:
            vision.append("question requires inspecting the served creative (timestamp, image detail or placement review)")
        else:
            llm.append("question requires quoting creative copy")
    tier = "vision" if vision else ("llm" if llm else "deterministic")
    return {"tier": tier, "llm_reasons": llm, "vision_reasons": vision,
            "creative_limit_ids": [l["limit_id"] for l in creative_limits]}
