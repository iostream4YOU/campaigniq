"""Request interpretation audit: where every constraint came from, and what was not understood.

Structured constraints come from the CSV columns. Natural-language constraints
come from question sentences matched by a named handler. Every question
sentence is accounted for as one of:

* ``handled``       a handler reads it (the handler name is recorded);
* ``model_task``    it asks for work a model does (test design, peer idea);
* ``informational`` no constraint cue (negation, condition, cap, limit ...);
* ``uncertain``     it carries a constraint cue but no handler reads it.

Uncertain sentences are never dropped: they go into the inference manifest
with ``affects = allocation`` when they talk about spend, booking or caps.
"""
from __future__ import annotations

import re
from typing import Any

from .allocate import BLOCK_REQUEST

CUE = re.compile(
    r"\b(not|no|never|only|unless|except|exclud\w*|if|at most|at least|cannot|can't|don't|do not|neither|without|"
    r"shared|cap|caps|benchmark|peer|reference|instead|rather|even if|separate|minimum|maximum|whether|before|after|"
    r"must|require\w*|limit)\b", re.I)
ALLOCATION_WORDS = re.compile(r"\b(fund|book|spend|allocat\w*|reserve|cap|budget|placement|booking|commit|money|\$\d)", re.I)

HANDLERS: list[tuple[str, str]] = [
    ("budget_question", r"commit the last \$|earns the next \$|\$\d+(?:\.\d+)? (?:left|available)|additional spend|has room for|"
                        r"has \$\d+|with \$\d+ available"),
    ("min_confirmed_outcomes", r"at least \d+ confirmed outcomes"),
    ("shared_cap", r"shared cap"),
    ("unit_values", r"per qualifying unit for ad_\d+"),
    ("audited_rate_min", r"audited rate must be at least"),
    ("secondary_definition", r"^Divide audited|excludes failed deliveries from the denominator|denominator stays|audit includes"),
    ("reference_extract", r"as the reference extract|usable benchmark for this client"),
    ("zero_settled_rule", r"settled count of zero"),
    ("block_booking", BLOCK_REQUEST.pattern + r"|at most one complete block|divide its quoted budget|Round the projected count down|"
                      r"reservation price|leave the budget unallocated if neither|signed block quotes|signed contribution|"
                      r"settled historical secondary rate to check eligibility|project whole qualifying outcomes|"
                      r"book just one|can take one|signed booking"),
    ("success_event_definition", r"^(Count|Credit|Only confirmed|Use (?:paid|the first|first)|A [\w\s-]+ counts|An? [\w\s-]+ counts|A rollout success|"
                                 r"A workspace counts|A claim counts|For the booked ad, count)\b"),
    ("rollout_first", r"(fund|reserve|book) the (approved|supported|current)[\w\s–-]* rollout|rollout placements .* up to their applicable caps|"
                      r"fully booked up to the signed cap|rollout first|Approve the next [\w\s]+ bookings|"
                      r"Keep the current rollout allocation|up to the [\w\s]+ rollout cap"),
    ("test_pricing", r"of media per arm|per-arm minimum|signed [\w\s]*quote|production note|test inventory|slot quotes|"
                     r"enrollment roster|setup and settlement"),
    ("test_deadline", r"\bby (?:the )?[A-Z][a-z]+ \d{1,2}\b|result deadline|readout"),
    ("test_slot_balance", r"separate test slot .* using the balance|room remains above the experiment|"
                          r"what each arm could afford|shortfall"),
    ("test_fixed_elements", r"Keep the currently approved cue|Preserve the|Keep the general PDF and current CTA|"
                            r"Keep the oolong|held fixed"),
    ("creative_restriction", r"signed placement note|signed (?:production|placement|trafficking)|current creative handoff|"
                             r"trafficking note|signed conditions|artwork clearance|placement sign-off|current handoff|"
                             r"signed render|signed US audience audit|without sound|inventory handoff|clearance"),
    ("comparison_review", r"completed arms|comparison actually established|clean comparison|what can be credited|"
                          r"assignment audit|finished test|existing comparison|completed (?:trial|comparison)|A/B report|"
                          r"what changed|pooled|observed difference"),
    ("option_menu", r"fixed booking options|each option at most once|overlaps (?:both|all) standalone|cannot be prorated|"
                    r"^[A-Z][\w -]+: spend \$|bundle projects|cap in every funded market|combined projected|which option you would book|"
                    r"Use the SQLite scope and current ad caps|signed plan uses"),
    ("pending_rule", r"If the latest audit is pending|even if reconciliation is pending|defer that ad"),
    ("plan_timing", r"wants a plan before the booking deadline|before the next operating cutoff|plan before"),
    ("objective_restatement", r"\b(maximize|lowest cost|most efficient(?:ly)?|preserving our service limit|protect the [\w\s]+ limit|"
                              r"keep the [\w\s-]+ (?:ceiling|limit))\b"),
    ("eligibility_scope", r"eligible markets?|eligible (?:audience|placement)s?|in (?:the )?(?:approved|eligible) placement"),
]
MODEL_TASKS: list[tuple[str, str]] = [
    ("design_test", r"\b(propose|recommend|suggest|design|specify|draft|sketch|plan)\b[^.?!]*\b(test|comparison|experiment|follow-up)\b|"
                    r"testable|isolate the|whether the proposed creative comparison|apply the proposed creative edit"),
    ("creative_recommendation", r"cite the (?:specific )?(?:timestamp|detail)|what visual cue|what must be displayed|"
                                r"which on-screen wording|exact cue|next edit|new still|what should stay|line of copy|"
                                r"what to wait for|revise the (?:next creative|comparison)"),
    ("peer_creative", r"peer creative|\bpeer\b"),
]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.?!])\s+(?=[A-Z“'‘\"])", text) if s.strip()]


def structured_constraints(request: dict[str, str]) -> list[dict[str, Any]]:
    keys = ["budget_usd", "as_of", "decision_deadline", "objective", "success_event", "secondary_metric",
            "secondary_operator", "secondary_limit_pct", "outcome_value_usd", "incentive_cost_usd"]
    return [{"name": k, "value": request.get(k) or None, "source": "structured", "column": k}
            for k in keys if k in request]


def audit(request: dict[str, str]) -> dict[str, Any]:
    sentences = []
    for i, s in enumerate(_sentences(request["question"])):
        handled = [name for name, p in HANDLERS if re.search(p, s, re.I)]
        tasks = [name for name, p in MODEL_TASKS if re.search(p, s, re.I)]
        cue = CUE.search(s)
        if handled:
            status = "handled"
        elif tasks:
            status = "model_task"
        elif cue:
            status = "uncertain"
        else:
            status = "informational"
        sentences.append({
            "index": i + 1, "sentence": s, "status": status, "handlers": handled, "model_tasks": tasks,
            "cue": cue.group(0) if cue else None,
            "affects": "allocation" if ALLOCATION_WORDS.search(s) else "explanation",
        })
    return {
        "structured": structured_constraints(request),
        "sentences": sentences,
        "uncertain": [s for s in sentences if s["status"] == "uncertain"],
        "counts": {k: sum(1 for s in sentences if s["status"] == k)
                   for k in ("handled", "model_task", "informational", "uncertain")},
    }
