"""Deterministic extraction of request constraints from the question text.

Scored questions are templated, so most numeric constraints can be read with
anchored patterns. Every pattern that fires is recorded. Sentences that carry
figures, dates or record IDs but match no pattern are returned as
``unparsed`` so the planner can route them to the language model (or flag
them in the trace when no model is configured).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

DATE = r"(\d{4}-\d{2}-\d{2})"
MONEY = r"\$(\d+(?:\.\d+)?)"
AD = r"(ad_\d+)"


@dataclass
class Constraints:
    budget_usd: float
    min_confirmed_outcomes: int | None = None
    shared_cap_ads: list[str] = field(default_factory=list)
    shared_cap_usd: float | None = None
    shared_cap_history: list[dict[str, Any]] = field(default_factory=list)
    unit_values: dict[str, float] = field(default_factory=dict)
    unit_value_effective_on: str | None = None
    test_min_media_per_arm_usd: float | None = None
    test_setup_fee_usd: float | None = None
    reference_delivery_ids: list[str] = field(default_factory=list)
    zero_settled_test_ad: str | None = None
    audited_rate_min_pct: float | None = None
    asks: dict[str, bool] = field(default_factory=dict)
    matched_patterns: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_ASKS = {
    "proposed_test": r"\b(propose|recommend|suggest|design|specify|draft|sketch|plan)\b[^.?!]*\b(test|comparison|experiment|follow-up)\b|how would you test|test (the|a) (second|single)|what to test|testable|isolate the",
    "completed_comparison": r"A/B report|completed (trial|comparison)|both completed arms|credits a single creative edit|what did the completed",
    "creative_citation": r"timestamp|image detail|line of copy",
    "creative_review": r"creative|render|framing|crop|opening|copy|headline|video|image|photo|clip",
    "peer_benchmark": r"benchmark|engagement target|\bpeer\b",
    "new_creative": r"new creative|creative brief|make a new|write a (testable )?sentence|switching the copy|rewrite|new (still|caption|headline|line)",
    "placement_review": r"placement (review|approval)|cleared render|keep visible|inventory note",
    "review_date": r"review date|before the next flight|operating cutoff",
}

_KNOWN = [
    ("min_confirmed_outcomes", rf"at least (\d+) confirmed outcomes"),
    ("shared_cap_ads", rf"shared cap covers {AD} and {AD} together"),
    ("shared_cap_value", rf"shared cap published and effective on {DATE} (?:was|is) {MONEY}"),
    ("unit_values", rf"published and effective on {DATE} are {MONEY} per qualifying unit for {AD} and {MONEY} for {AD}"),
    ("test_media_per_arm", rf"at least {MONEY} of media per arm(?: plus a one-time {MONEY} setup fee)?"),
    ("reference_delivery", r"Use (delivery_\d+) as the reference extract"),
    ("zero_settled_test", rf"follow-up creative test for {AD} only if the current cohort has a settled count of zero"),
    ("audited_rate_min", r"audited rate must be at least (\d+(?:\.\d+)?)%"),
    ("budget_sentence", rf"{MONEY}"),
]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.?!])\s+", text) if s.strip()]


def extract(request: dict[str, str]) -> Constraints:
    q = request["question"]
    as_of = request["as_of"]
    c = Constraints(budget_usd=float(request["budget_usd"]))
    c.asks = {k: bool(re.search(p, q, re.I)) for k, p in _ASKS.items()}

    m = re.search(_KNOWN[0][1], q, re.I)
    if m:
        c.min_confirmed_outcomes = int(m.group(1))
        c.matched_patterns.append("min_confirmed_outcomes")

    m = re.search(_KNOWN[1][1], q)
    if m:
        c.shared_cap_ads = [m.group(1), m.group(2)]
        c.matched_patterns.append("shared_cap_ads")
    caps = [(d, float(v)) for d, v in re.findall(_KNOWN[2][1], q)]
    if caps:
        c.shared_cap_history = [{"effective_on": d, "usd": v, "visible": d <= as_of} for d, v in caps]
        visible = sorted((d, v) for d, v in caps if d <= as_of)
        if visible:
            c.shared_cap_usd = visible[-1][1]
        c.matched_patterns.append("shared_cap_value")

    for d, v1, a1, v2, a2 in re.findall(_KNOWN[3][1], q):
        if d <= as_of:
            c.unit_values = {a1: float(v1), a2: float(v2)}
            c.unit_value_effective_on = d
        c.matched_patterns.append("unit_values")
    if not c.unit_values and request.get("outcome_value_usd"):
        c.unit_values = {"*": float(request["outcome_value_usd"])}

    m = re.search(_KNOWN[4][1], q)
    if m:
        c.test_min_media_per_arm_usd = float(m.group(1))
        c.test_setup_fee_usd = float(m.group(2)) if m.group(2) else 0.0
        c.matched_patterns.append("test_media_per_arm")

    c.reference_delivery_ids = re.findall(_KNOWN[5][1], q)
    if c.reference_delivery_ids:
        c.matched_patterns.append("reference_delivery")

    m = re.search(_KNOWN[6][1], q)
    if m:
        c.zero_settled_test_ad = m.group(1)
        c.matched_patterns.append("zero_settled_test")

    m = re.search(_KNOWN[7][1], q)
    if m:
        c.audited_rate_min_pct = float(m.group(1))
        c.matched_patterns.append("audited_rate_min")

    # Sentences with figures, dates or IDs that no pattern explains.
    specific = [p for name, p in _KNOWN if name != "budget_sentence"]
    for s in _sentences(q):
        if not re.search(r"\d|ad_\d|delivery_\d|scope_\d", s):
            continue
        if any(re.search(p, s, re.I) for p in specific):
            continue
        amounts = [float(x) for x in re.findall(MONEY, s)]
        only_budget = amounts and all(abs(a - c.budget_usd) < 1e-9 for a in amounts) and not re.search(
            r"\d{4}-\d{2}-\d{2}|ad_\d|delivery_\d|\b\d+%|\b\d+ (orders?|installs?|requests?|units?|outcomes?)", s)
        limit_sentence = re.fullmatch(r"[^$]*caps the [\w\s\-]+ rate at \d+(\.\d+)?%\?", s)
        if only_budget or limit_sentence:
            continue
        if re.fullmatch(r"[^$\d]*\b(seven|four|\d+)[- ]?(day|days|lines)\b[^$\d]*", s):
            continue  # qualifying-outcome wording, e.g. "within seven days of the ad click"
        c.unparsed.append(s)
    return c
