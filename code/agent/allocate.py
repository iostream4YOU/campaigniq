"""Deterministic budget allocation.

A pair (ad, scope) is fundable when the scope is eligible, its primary metric
is confirmed, its secondary metric is confirmed and meets the limit, it has
enough confirmed outcomes (if the request sets a minimum), and its caps leave
room. Fundable pairs are funded greedily from the most efficient to the least
efficient, each up to the tightest of:

* the budget still unallocated,
* the scope's ``max_spend_usd`` still unused (shared by all ads in the scope),
* the latest ad limit published *and* effective by the cutoff,
* ``remaining_capacity`` x observed cost per outcome, when a capacity is given,
* a shared cap across ads stated in the request, still unused.
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .constraints import Constraints
from .metrics import PairMetrics

INF = float("inf")


def money(x: float) -> float | int:
    x = round(x + 0.0, 2)
    return int(x) if abs(x - round(x)) < 1e-9 else x


@dataclass
class Candidate:
    ad_id: str
    scope_id: str
    fundable: bool
    reasons: list[str] = field(default_factory=list)
    cap_usd: float | None = None
    cap_sources: list[str] = field(default_factory=list)
    limit_id: str | None = None
    upcoming_limits: list[str] = field(default_factory=list)
    allocated_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def select_ad_limit(limits: list[dict], scope_id: str, ad_id: str, as_of: str) -> tuple[dict | None, list[dict]]:
    rows = [r for r in limits if r["scope_id"] == scope_id and r["ad_id"] == ad_id]
    current = [r for r in rows if r["effective_on"] <= as_of]
    upcoming = [r for r in rows if r["effective_on"] > as_of]
    current.sort(key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"]))
    return (current[-1] if current else None), upcoming


def allocate(
    request: dict[str, str],
    pairs: list[PairMetrics],
    scopes: list[dict],
    limits: list[dict],
    cons: Constraints,
) -> tuple[list[dict], float, list[Candidate]]:
    as_of = request["as_of"]
    budget = float(request["budget_usd"])
    scope_by_id = {s["scope_id"]: s for s in scopes}
    scope_left = {
        s["scope_id"]: (INF if s["max_spend_usd"] is None else float(s["max_spend_usd"])) for s in scopes
    }
    shared_left = cons.shared_cap_usd if cons.shared_cap_usd is not None else INF

    candidates: list[tuple[PairMetrics, Candidate]] = []
    for p in pairs:
        cand = Candidate(ad_id=p.ad_id, scope_id=p.scope_id, fundable=True)
        lim, upcoming = select_ad_limit(limits, p.scope_id, p.ad_id, as_of)
        cand.upcoming_limits = [u["limit_id"] for u in upcoming]
        cap = INF
        sources = []
        s = scope_by_id.get(p.scope_id)
        if not s or not s["eligible"]:
            cand.fundable = False
            cand.reasons.append("scope not eligible")
        elif s["max_spend_usd"] is not None:
            cap = min(cap, float(s["max_spend_usd"]))
            sources.append(f"{p.scope_id} max ${money(float(s['max_spend_usd']))}")
        if lim is not None:
            cand.limit_id = lim["limit_id"]
            if lim["max_spend_usd"] is not None:
                cap = min(cap, float(lim["max_spend_usd"]))
                sources.append(f"{lim['limit_id']} max ${money(float(lim['max_spend_usd']))}")
            if lim["remaining_capacity"] is not None and p.outcomes:
                cap_cap = float(lim["remaining_capacity"]) * (p.spend / p.outcomes)
                cap = min(cap, cap_cap)
                sources.append(f"{lim['limit_id']} capacity {lim['remaining_capacity']} x ${money(p.spend / p.outcomes)}")
        if cons.shared_cap_usd is not None and p.ad_id in cons.shared_cap_ads:
            cap = min(cap, cons.shared_cap_usd)
            sources.append(f"shared cap ${money(cons.shared_cap_usd)} for {'+'.join(cons.shared_cap_ads)}")
        cand.cap_usd = None if cap == INF else cap
        cand.cap_sources = sources
        if cap <= 0:
            cand.fundable = False
            cand.reasons.append("no spend room (cap is $0)")
        if p.primary_status != "confirmed" or p.primary_value is None:
            cand.fundable = False
            cand.reasons.append(f"primary metric {p.primary_status}")
        if p.meets_limit is not True:
            cand.fundable = False
            if p.meets_limit is False:
                cand.reasons.append("secondary metric misses the limit")
            else:
                cand.reasons.append(f"secondary metric {p.secondary_status}")
        if cons.min_confirmed_outcomes is not None and (p.outcomes or 0) < cons.min_confirmed_outcomes:
            cand.fundable = False
            cand.reasons.append(f"fewer than {cons.min_confirmed_outcomes} confirmed outcomes")
        if request["objective"] == "net_value" and (p.primary_value is None or p.primary_value <= 0):
            cand.fundable = False
            cand.reasons.append("net value is not positive")
        candidates.append((p, cand))

    def sort_key(item: tuple[PairMetrics, Candidate]):
        p, _ = item
        sec = p.secondary_value if p.secondary_value is not None else 0.0
        if request["secondary_operator"] == ">=":
            sec = -sec
        return (-(p.efficiency or 0.0), sec, p.scope_id, p.ad_id)

    left = budget
    allocations: list[dict] = []
    for p, cand in sorted(candidates, key=sort_key):
        if not cand.fundable or left <= 0:
            continue
        room = min(left, scope_left.get(p.scope_id, INF), cand.cap_usd if cand.cap_usd is not None else INF)
        if p.ad_id in cons.shared_cap_ads:
            room = min(room, shared_left)
        room = round(room, 2) if room != INF else room
        if room <= 0 or room == INF:
            if room == INF:
                room = round(left, 2)
            else:
                cand.reasons.append("no room left after earlier allocations")
                continue
        cand.allocated_usd = room
        allocations.append({"ad_variant_id": p.ad_id, "scope": {"scope_id": p.scope_id}, "allocation_usd": money(room)})
        left -= room
        scope_left[p.scope_id] = scope_left.get(p.scope_id, INF) - room
        if p.ad_id in cons.shared_cap_ads:
            shared_left -= room
    return allocations, money(max(left, 0.0)), [c for _, c in candidates]


# -- single-block bookings ---------------------------------------------------------
# Some requests offer signed, indivisible blocks ("Book at most one complete
# block", "full-budget alternatives"). Each block is booked whole or not at all;
# its yield is projected from the same ad's history and rounded down.
BLOCK_REQUEST = re.compile(r"complete block|no partial blocks|full-budget alternatives", re.I)
BLOCK_REASON = re.compile(r"Signed indivisible booking|Signed account finance terms for this full", re.I)
CONTRIBUTION = re.compile(r"Contribution is \$(\d+(?:\.\d+)?) per qualifying", re.I)


def contribution_from_limits(limits: list[dict], as_of: str) -> dict[str, float]:
    """Per-ad contribution stated in the current (effective) signed limit text."""
    values: dict[str, tuple[str, float]] = {}
    for l in limits:
        if l["effective_on"] > as_of:
            continue
        m = CONTRIBUTION.search(l["reason"])
        if m and (l["ad_id"] not in values or l["effective_on"] >= values[l["ad_id"]][0]):
            values[l["ad_id"]] = (l["effective_on"], float(m.group(1)))
    return {ad: v for ad, (_, v) in values.items()}


def allocate_blocks(
    request: dict[str, str],
    pairs: list[PairMetrics],
    scopes: list[dict],
    limits: list[dict],
    cons: Constraints,
) -> tuple[list[dict], float, list[Candidate], dict[tuple[str, str], dict]]:
    as_of = request["as_of"]
    budget = float(request["budget_usd"])
    objective = request["objective"]
    incentive = float(request["incentive_cost_usd"]) if request.get("incentive_cost_usd") else 0.0
    scope_by_id = {s["scope_id"]: s for s in scopes}
    candidates: list[Candidate] = []
    forecasts: dict[tuple[str, str], dict] = {}
    scored: list[tuple[float, float, str, str, Candidate]] = []
    for p in pairs:
        cand = Candidate(ad_id=p.ad_id, scope_id=p.scope_id, fundable=True)
        candidates.append(cand)
        s = scope_by_id.get(p.scope_id)
        lim, upcoming = select_ad_limit(limits, p.scope_id, p.ad_id, as_of)
        cand.upcoming_limits = [u["limit_id"] for u in upcoming]
        if not s or not s["eligible"]:
            cand.fundable = False
            cand.reasons.append("scope not eligible")
            continue
        if lim is None or not BLOCK_REASON.search(lim["reason"]) or lim["max_spend_usd"] is None:
            cand.fundable = False
            cand.reasons.append("no signed block quote in effect")
            continue
        cand.limit_id = lim["limit_id"]
        price = float(lim["max_spend_usd"])
        cand.cap_usd = price
        cand.cap_sources = [f"{lim['limit_id']} block ${money(price)}"]
        fc: dict[str, Any] = {"block_limit_id": lim["limit_id"], "block_price_usd": money(price)}
        if p.outcome_status == "confirmed" and p.spend > 0 and p.outcomes is not None:
            projected = math.floor(price * p.outcomes / p.spend + 1e-9)
            fc["projected_outcomes"] = projected
            fc["basis"] = f"floor(${money(price)} x {p.outcomes} outcomes / ${money(p.spend)} historical spend)"
        else:
            projected = None
            cand.fundable = False
            cand.reasons.append(f"historical outcomes {p.outcome_status}")
        if objective == "net_value":
            m = CONTRIBUTION.search(lim["reason"])
            contrib = float(m.group(1)) if m else cons.unit_values.get(p.ad_id, cons.unit_values.get("*"))
            fc["contribution_per_outcome_usd"] = contrib
            fc["incentive_per_outcome_usd"] = incentive
            if contrib is None or projected is None:
                cand.fundable = False
                cand.reasons.append("no signed contribution for this block")
                score = -INF
            else:
                net = projected * (contrib - incentive) - price
                fc["projected_net_value_usd"] = money(net)
                score = net
                if net <= 0:
                    cand.fundable = False
                    cand.reasons.append("projected net value is not positive")
        elif objective == "cost_per_outcome":
            score = -(price / projected) if projected else -INF
        else:
            score = float(projected) if projected is not None else -INF
        forecasts[(p.ad_id, p.scope_id)] = fc
        if price > budget + 1e-9:
            cand.fundable = False
            cand.reasons.append(f"block ${money(price)} exceeds the ${money(budget)} budget")
        if s["max_spend_usd"] is not None and price > float(s["max_spend_usd"]) + 1e-9:
            cand.fundable = False
            cand.reasons.append("block exceeds the scope cap")
        if p.meets_limit is not True:
            cand.fundable = False
            cand.reasons.append("secondary metric misses the limit" if p.meets_limit is False else f"secondary metric {p.secondary_status}")
        if cand.fundable:
            scored.append((score, -price, p.scope_id, p.ad_id, cand))
    allocations: list[dict] = []
    left = budget
    if scored:
        scored.sort(key=lambda x: (-x[0], -x[1], x[2], x[3]))
        best = scored[0][4]
        best.allocated_usd = best.cap_usd or 0.0
        allocations.append({"ad_variant_id": best.ad_id, "scope": {"scope_id": best.scope_id}, "allocation_usd": money(best.allocated_usd)})
        left -= best.allocated_usd
        for _, _, _, _, other in scored[1:]:
            other.reasons.append("another block ranks higher; only one block can be booked")
    return allocations, money(max(left, 0.0)), candidates, forecasts
