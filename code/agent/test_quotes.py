"""Proposed-test pricing and timing from the question and signed quotes.

Sources, in order of authority:

* a signed quote in the latest ad-limit text visible at the cutoff (media per
  arm or slot total, setup fee, sample needed and available per arm, daily
  delivery rate, review days, start date);
* the question ("at least $24 of media per arm plus a one-time $12 setup
  fee", "can report by January 31", "settled result by February 25").

Timing follows the quotes' own rule: "adding full delivery days and then full
review days to the start date; the start date is day zero". Each parsed
field records the text it came from; a quote that mentions prices but cannot
be fully parsed is reported as ``incomplete`` so it is routed for review
rather than silently ignored.
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta
from typing import Any

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "zero": 0}
QUOTE_HINT = re.compile(r"per arm|each arm|setup|slot", re.I)


def _num(s: str) -> int:
    return int(s) if s.isdigit() else WORDNUM[s.lower()]


def parse_date(text: str, as_of: str) -> str | None:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)
    m = re.search(r"\b(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2})\b", text)
    if not m:
        return None
    year = int(as_of[:4])
    d = date(year, MONTHS[m.group(1).lower()], int(m.group(2)))
    if d.isoformat() < as_of and (date.fromisoformat(as_of) - d).days > 180:
        d = date(year + 1, d.month, d.day)
    return d.isoformat()


def _slots(text: str) -> list[dict[str, Any]]:
    """Named slots ("Standard costs $28 total, needs 24 ... per arm ...") or one unnamed quote."""
    slots = []
    for m in re.finditer(r"([A-Z][a-z]+) costs \$(\d+(?:\.\d+)?) total,([^.]*)\.", text):
        name, total, rest = m.group(1), float(m.group(2)), m.group(3)
        need = re.search(r"needs (\d+)", rest)
        avail = re.search(r"(?:has )?(\d+) (?:available|approved unique users) per arm", rest)
        rate = re.search(r"(?:delivers|deliver) (\d+) per arm per day", rest)
        slots.append({"name": name.lower(), "total_cost_usd": total,
                      "needed_per_arm": int(need.group(1)) if need else None,
                      "available_per_arm": int(avail.group(1)) if avail else None,
                      "per_arm_per_day": int(rate.group(1)) if rate else None, "source_text": m.group(0)})
    if slots:
        return slots
    per_arm = re.search(r"(?:media floor is|Media is) \$(\d+(?:\.\d+)?) (?:for each|per) arm", text)
    if not per_arm:
        return []
    setup = re.search(r"setup is \$(\d+(?:\.\d+)?)", text)
    no_setup = re.search(r"no setup charge", text)
    need = re.search(r"(?:must book|takes) (\d+) (?:distinct |unique )?eligible (?:recipients|people) per arm|must book (\d+)", text)
    avail = re.search(r"(\d+) available per arm", text)
    rate = re.search(r"(\d+) assigned per arm per day|assign (\d+) per arm each day", text)
    return [{"name": "signed", "per_arm_usd": float(per_arm.group(1)),
             "setup_fee_usd": float(setup.group(1)) if setup else (0.0 if no_setup else None),
             "needed_per_arm": int(next(g for g in need.groups() if g)) if need else None,
             "available_per_arm": int(avail.group(1)) if avail else None,
             "per_arm_per_day": int(next(g for g in rate.groups() if g)) if rate else None,
             "source_text": text}]


def parse_signed_quotes(limits: list[dict], as_of: str) -> list[dict[str, Any]]:
    """Signed test quotes in limits visible and effective at the cutoff (latest per ad/scope wins)."""
    latest: dict[tuple[str, str], dict] = {}
    for l in sorted(limits, key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"])):
        if l["reported_on"] <= as_of and l["effective_on"] <= as_of:
            latest[(l["ad_id"], l["scope_id"])] = l
    quotes = []
    seen = set()
    for l in latest.values():
        text = l["reason"]
        if not QUOTE_HINT.search(text) or text in seen:
            continue
        slots = _slots(text)
        if not slots:
            continue
        seen.add(text)
        review = re.search(r"[Aa]llow (\w+) (?:more )?days after delivery", text)
        start = None
        m = re.search(r"(?:test slot is|Start|begins) ([A-Z][a-z]+ \d{1,2}|\d{4}-\d{2}-\d{2})", text)
        if m:
            start = parse_date(m.group(1), as_of)
        quotes.append({"limit_id": l["limit_id"], "ad_id": l["ad_id"], "scope_id": l["scope_id"], "slots": slots,
                       "review_days": _num(review.group(1)) if review else None, "start_date": start,
                       "mutually_exclusive": bool(re.search(r"mutually exclusive", text)),
                       "choose_largest": None})
    return quotes


def result_deadline(question: str, as_of: str) -> str | None:
    m = re.search(r"(?:report|settle|settled result|result|test|readout)[^.?]*?\bby (?:the )?([A-Z][a-z]+ \d{1,2}|\d{4}-\d{2}-\d{2})", question)
    if not m:
        m = re.search(r"([A-Z][a-z]+ \d{1,2}) (?:result deadline|readout)", question)
    return parse_date(m.group(1), as_of) if m else None


def evaluate(question: str, as_of: str, quotes: list[dict], q_per_arm: float | None, q_setup: float | None,
             available_usd: float) -> dict[str, Any] | None:
    """Cost, sample and timing feasibility for the proposed test (None when nothing is priced)."""
    deadline = result_deadline(question, as_of)
    options = []
    for qt in quotes:
        for s in qt["slots"]:
            cost = s.get("total_cost_usd")
            if cost is None and s.get("per_arm_usd") is not None:
                cost = 2 * s["per_arm_usd"] + (s.get("setup_fee_usd") or 0.0)
            opt = {"source": qt["limit_id"], "slot": s["name"], "estimated_cost_usd": cost,
                   "needed_per_arm": s.get("needed_per_arm"), "available_per_arm": s.get("available_per_arm"),
                   "per_arm_per_day": s.get("per_arm_per_day"), "review_days": qt["review_days"],
                   "start_date": qt["start_date"]}
            missing = [k for k in ("estimated_cost_usd", "needed_per_arm", "available_per_arm", "per_arm_per_day",
                                   "review_days", "start_date") if opt[k] is None]
            opt["incomplete"] = missing
            if opt["needed_per_arm"] is not None and opt["available_per_arm"] is not None:
                opt["sample_ok"] = opt["available_per_arm"] >= opt["needed_per_arm"]
            if not missing:
                days = math.ceil(opt["needed_per_arm"] / opt["per_arm_per_day"])
                opt["delivery_days"] = days
                opt["result_date"] = (date.fromisoformat(opt["start_date"]) + timedelta(days=days + opt["review_days"])).isoformat()
                if deadline:
                    opt["fits_deadline"] = opt["result_date"] <= deadline
            if cost is not None:
                opt["fits_budget"] = available_usd + 1e-9 >= cost
            opt["feasible"] = all([opt.get("sample_ok", True), opt.get("fits_deadline", True), opt.get("fits_budget", True)]) \
                and not missing
            options.append(opt)
    if not options and q_per_arm is not None:
        cost = 2 * q_per_arm + (q_setup or 0.0)
        options.append({"source": "question", "slot": "question", "estimated_cost_usd": cost,
                        "fits_budget": available_usd + 1e-9 >= cost, "feasible": available_usd + 1e-9 >= cost,
                        "incomplete": []})
    if not options:
        return None
    feasible = [o for o in options if o["feasible"]]
    chosen = max(feasible, key=lambda o: (o.get("needed_per_arm") or 0, -(o["estimated_cost_usd"] or 0))) if feasible else \
        min(options, key=lambda o: (o["estimated_cost_usd"] or 0))
    out = {"options": options, "chosen": chosen, "deadline": deadline, "available_for_test_usd": round(available_usd, 2),
           "any_feasible": bool(feasible)}
    if chosen.get("estimated_cost_usd") is not None:
        out["shortfall_usd"] = round(max(chosen["estimated_cost_usd"] - available_usd, 0.0), 2)
        out["per_arm_affordable_usd"] = round(max(available_usd - (chosen.get("setup_fee_usd") or 0.0), 0.0) / 2, 2) \
            if chosen["slot"] != "question" else round(available_usd / 2, 2)
    return out
