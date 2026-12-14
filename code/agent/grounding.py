"""Deterministic validators for model proposals.

Each function takes a schema-valid model answer plus the evidence the planner holds and returns
``(accepted_answer_or_None, reason)``. Nothing a model writes reaches the plan unless it passes here:
IDs must exist in the case, quotes must occur verbatim in a source, tiles must be ones that were sent,
timestamps must lie inside the asset, and every number in generated prose must come from the facts.
"""
from __future__ import annotations

import re
from typing import Any

from . import tasks

VERSION = "g2"

tasks.register("interpret_sentences", {
    "type": "object",
    "properties": {"items": {"type": "array", "minItems": 1, "maxItems": 8, "items": {
        "type": "object",
        "properties": {
            "sentence_no": {"type": "integer"},
            "kind": {"type": "string", "enum": ["booking_constraint", "asks_for_output", "context"]},
            "effect": {"type": "string", "enum": ["exclude", "count_limit", "condition", "creative_requirement",
                                                   "test_request", "none"]},
            "quote": {"type": "string", "maxLength": 120},
            "scope_ids": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 20}},
            "ad_ids": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 20}},
            "applies_today": {"type": "boolean"},
            "output_asked": {"type": "string", "maxLength": 80},
        },
        "required": ["sentence_no", "kind", "effect", "quote", "scope_ids", "ad_ids", "applies_today", "output_asked"],
        "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False,
}, "text", "is2")
# Wording that can constrain a booking. A sentence carrying it is never downgraded to context or output-only.
CONSTRAINT_CUE = re.compile(r"\b(not|no|never|only|unless|except|exclude\w*|keep\s+\w+\s+out|out of|outside|at most|"
                            r"at least|no more than|cap|caps|limit|limits|must|cannot|can't|before|after|until|if)\b", re.I)


def disposition(item: dict | None, sentence: str, applied: int = 0) -> tuple[str, str]:
    """(manifest status, affects override or '') for one classified sentence. An empty or missing answer leaves the
    sentence unresolved. A booking constraint is resolved only when a grounded exclusion was actually applied to
    named scopes or ads today (`applied` = number of IDs applied); any other constraint stays open."""
    if item is None:
        return "unresolved", ""
    if item["kind"] == "booking_constraint":
        ok = item["effect"] == "exclude" and item.get("applies_today") and applied > 0
        return ("resolved_by_model", "") if ok else ("unresolved", "allocation")
    if CONSTRAINT_CUE.search(sentence):
        return "unresolved", ""  # constraint wording: a model label of context/output is not trusted
    if item["kind"] == "asks_for_output":
        return "unresolved", "explanation"  # asks for content in the answer, not a booking rule: still open
    return "model_context", "explanation"


tasks.register("name_arm_difference", {
    "type": "object",
    "properties": {"changes": {"type": "array", "maxItems": 4, "items": {
        "type": "object",
        "properties": {"element": {"type": "string"}, "arm_tiles": {"type": "array", "items": {"type": "integer"}},
                       "description": {"type": "string"}},
        "required": ["element", "arm_tiles", "description"], "additionalProperties": False}},
        "single_element": {"type": "boolean"}},
    "required": ["changes", "single_element"], "additionalProperties": False,
}, "vision", VERSION)
tasks.register("peer_idea", {
    "type": "object",
    "properties": {"idea": {"type": "string"}, "tile": {"type": ["integer", "null"]},
                   "copy_quote": {"type": "string"}, "detail": {"type": "string"}},
    "required": ["idea", "tile", "copy_quote", "detail"], "additionalProperties": False,
}, "vision", VERSION)
tasks.register("creative_recommendation", {
    "type": "object",
    "properties": {"action": {"type": "string", "enum": ["keep", "edit", "make"]},
                   "element": {"type": "string"},
                   "evidence_tile": {"type": ["integer", "null"]},
                   "copy_quote": {"type": "string"},
                   "proposed_change": {"type": "string"},
                   "brief": {"type": "object", "properties": {
                       "scene": {"type": "string"}, "headline": {"type": "string"}, "cta": {"type": "string"}},
                       "required": ["scene", "headline", "cta"], "additionalProperties": False}},
    "required": ["action", "element", "evidence_tile", "copy_quote", "proposed_change", "brief"], "additionalProperties": False,
}, "vision", VERSION)
ELEMENTS = ["opening scene", "headline or copy line", "call to action", "product shot", "on-screen caption",
            "offer presentation", "visual style", "video length"]
tasks.register("test_design", {
    "type": "object",
    "properties": {"varied_element": {"type": "string", "enum": ELEMENTS},
                   "change": {"type": "string", "maxLength": 160},
                   "basis_quote": {"type": "string", "maxLength": 160},
                   "answers_request": {"type": "string", "maxLength": 160}},
    "required": ["varied_element", "change", "basis_quote", "answers_request"], "additionalProperties": False,
}, "text", "td2")
tasks.register("plan_summary", {
    "type": "object",
    "properties": {"summary": {"type": "string", "maxLength": 420}},
    "required": ["summary"], "additionalProperties": False,
}, "text", "ps2")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9$%.,' ]+", " ", (s or "").lower())).strip()


def verbatim(quote: str, *sources: str, min_len: int = 6) -> bool:
    q = _norm(quote).strip(" .,")
    return len(q) >= min_len and any(q in _norm(s) for s in sources if s)


def interpretation(ans: dict, sentences: list[str], scope_ids: set[str], ad_ids: set[str]) -> tuple[list[dict], list[str]]:
    """Keep items whose quote is verbatim in the numbered sentence and whose IDs exist in the case."""
    kept, why = [], []
    for it in ans.get("items", []):
        n = it["sentence_no"]
        if not 1 <= n <= len(sentences):
            why.append(f"item cites sentence {n}, which does not exist")
            continue
        if not verbatim(it["quote"], sentences[n - 1], min_len=4):
            why.append(f"quote for sentence {n} is not in that sentence")
            continue
        bad = [i for i in it["scope_ids"] if i not in scope_ids] + [i for i in it["ad_ids"] if i not in ad_ids]
        if bad:
            why.append(f"sentence {n} names unknown IDs {bad}")
            it = {**it, "scope_ids": [i for i in it["scope_ids"] if i in scope_ids],
                  "ad_ids": [i for i in it["ad_ids"] if i in ad_ids]}
        kept.append(it)
    return kept, why


def arm_difference(ans: dict, arm_tiles: dict[str, set[int]]) -> tuple[list[str] | None, str]:
    """A named change counts only if it cites at least one tile from every arm."""
    out = []
    for c in ans.get("changes", []):
        cited = set(c["arm_tiles"])
        if all(cited & tiles for tiles in arm_tiles.values()):
            out.append(f"{c['element']}: {c['description']} (tiles {sorted(cited)})")
    if not out:
        return None, "no change cited tiles from every arm"
    return out, f"{len(out)}/{len(ans.get('changes', []))} changes grounded in both arms"


def peer_idea(ans: dict, tiles: dict[int, dict], copy_sources: list[str]) -> tuple[dict | None, str]:
    if ans.get("tile") is not None and ans["tile"] in tiles:
        t = tiles[ans["tile"]]
        ref = f"{t['asset']}" + (f" at {t['t_ms'] / 1000:.1f}s" if t.get("t_ms") is not None else " (still)")
        return {**ans, "reference": ref, "tile_record": t}, "idea cites a sent tile"
    if ans.get("copy_quote") and verbatim(ans["copy_quote"], *copy_sources):
        return {**ans, "reference": f"“{ans['copy_quote']}”"}, "idea quotes the peer copy verbatim"
    return None, "idea cites neither a sent tile nor verbatim peer copy"


def creative_rec(ans: dict, tiles: dict[int, dict], copy_sources: list[str], played_end_ms: int | None,
                 facts: str = "") -> tuple[dict | None, str]:
    ref = None
    if ans.get("evidence_tile") is not None:
        t = tiles.get(ans["evidence_tile"])
        if t is None:
            return None, f"cites tile {ans['evidence_tile']}, which was not sent"
        if t.get("t_ms") is not None and played_end_ms is not None and t["t_ms"] > played_end_ms:
            return None, "cites a frame after the played window"
        ref = f"{t['asset']} at {t['t_ms'] / 1000:.1f}s" if t.get("t_ms") is not None else f"{t['asset']} (still image)"
    if ans.get("copy_quote"):
        if verbatim(ans["copy_quote"], *copy_sources):
            ref = (ref + "; " if ref else "") + f"“{ans['copy_quote'].strip()}”"
        elif ref is None:
            return None, "copy quote is not in the ad copy or on-screen text"
    if ref is None:
        return None, "no tile or verbatim copy cited"
    if facts:
        untraced = numbers_traced(" ".join([ans["proposed_change"], *ans["brief"].values()]), facts)
        if untraced:
            return None, f"numbers {untraced[:3]} are not in the evidence packet"
    if CAUSAL.search(ans["proposed_change"]):
        return None, "recommendation asserts causation"
    return {**ans, "reference": ref}, "grounded"


CAUSAL = re.compile(r"\b(caus\w*|driv(?:e|es|ing|en) (?:the )?(?:lift|result|gain|increase|improvement)|led to|"
                    r"responsible for|thanks to|due to the (?:new|changed)|attribut\w+ to|proves?|proved|proven|guarantee\w*|certain\w*|definitely)\b", re.I)


def numbers_traced(text: str, facts: str) -> list[str]:
    have = {re.sub(r"[$,%]", "", m).rstrip(".0") or "0" for m in NUM.findall(facts)}
    return [m for m in NUM.findall(text) if (re.sub(r"[$,%]", "", m).rstrip(".0") or "0") not in have]


def test_design(ans: dict, observations: list[str], ids: set[str],
                figure_sources: list[str] | None = None) -> tuple[dict | None, str]:
    """The model chooses the element and words the change; arms, controls and the switching rule are composed
    deterministically. IDs are never allowed. A figure is allowed only when it is copied from the basis quote and the
    basis quote is verbatim in a deterministic source (comparison findings, the cited reference, the ad copy), never
    in model-written text. Causal claims are rejected."""
    text = " ".join([ans["change"], ans["answers_request"]])
    if re.search(r"\b(?:ad|scope|limit|cmp|case)[_-]?\d+\b", text, re.I) or any(i.lower() in text.lower() for i in ids):
        return None, "change or request link names IDs (arms are composed deterministically)"
    if re.search(r"\[\d+\]\s*=", text + " " + ans["basis_quote"]):
        return None, "tile notation copied into the design"
    if not any(verbatim(ans["basis_quote"], o, min_len=8) for o in observations):
        return None, "basis is not a verbatim observation from the evidence packet"
    figs = re.findall(r"\d+(?:[.:]\d+)*", text)
    if figs:
        basis_figs = set(re.findall(r"\d+(?:[.:]\d+)*", ans["basis_quote"]))
        grounded_basis = any(verbatim(ans["basis_quote"], o, min_len=8) for o in (figure_sources or []))
        stray = [f for f in figs if f not in basis_figs]
        if stray or not grounded_basis:
            return None, f"figures not taken from a deterministic observation: {(stray or figs)[:3]}"
    if CAUSAL.search(text):
        return None, "asserts causation"
    if len(_norm(ans["change"])) < 12:
        return None, "change not described"
    return ans, "grounded"


NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?")


FUND_VERB = re.compile(r"\b(fund\w*|book\w*|allocat\w*|spend\w*|put|invest\w*|commit\w*)\b", re.I)
WITHHOLD = re.compile(r"\b(no|not|nothing|none|hold\w*|held|withhold\w*|without|don't|do not|cannot|can't|skip\w*|"
                      r"exclud\w*|unfunded|instead of)\b", re.I)
FUTURE = re.compile(r"\b(if|only if|once|after|when|until|unless|could|may|might|would|consider\w*|revisit\w*)\b", re.I)
MISS = re.compile(r"\b(exceed\w*|breach\w*|violat\w*|miss(?:es|ed)? the limit|over the limit|above the limit|"
                  r"below the limit|fails? (?:the|its) limit|outside the limit)\b", re.I)
CLAUSE = re.compile(r"(?<=[.!?;])\s+|\s+[—–]\s+|,\s+(?=(?:but|while|whereas|not|instead|otherwise)\b)", re.I)


def _places_in(clause: str, places: list[str]) -> list[str]:
    found, rest = [], clause.lower()
    for p in sorted(places, key=len, reverse=True):  # most specific name first ("US Pacific" before "US")
        if re.search(rf"\b{re.escape(p.lower())}\b", rest):
            found.append(p)
            rest = re.sub(rf"\b{re.escape(p.lower())}\b", " ", rest)
    return found


def allocation_contradictions(text: str, funded_places: set[str], all_places: set[str], funded_any: bool) -> list[str]:
    """Statements in plain words that contradict the allocation: telling the client to fund a market the plan does not
    fund, to withhold a market it funds, to fund anything when nothing is funded, or saying a funded market misses
    the secondary limit. Conditional and future clauses ("if X clears, Y could be funded") are not statements about
    today's plan."""
    out = []
    for clause in CLAUSE.split(text):
        if not clause.strip():
            continue
        named = _places_in(clause, list(all_places))
        if MISS.search(clause) and not WITHHOLD.search(clause[:MISS.search(clause).start()][-12:]) \
                and not FUTURE.search(clause):
            bad = [p for p in named if p in funded_places]
            if bad:
                out.append(f"says funded market {bad[0]} misses the limit")
        if not FUND_VERB.search(clause):
            continue
        neg = bool(WITHHOLD.search(clause))
        if neg:
            for p in named:
                if p in funded_places and re.search(rf"\b(not|no|hold\w*|withhold\w*|skip\w*|exclud\w*|don't)\b[^.;]{{0,60}}"
                                                    rf"\b{re.escape(p)}\b", clause, re.I):
                    out.append(f"says not to fund {p}, which the plan funds")
            continue
        if FUTURE.search(clause):
            continue
        for p in named:
            if p not in funded_places:
                out.append(f"says to fund {p}, which the plan does not fund")
        if not funded_any:
            out.append("says to fund something although the plan funds nothing")
    return out


def without_terms(text: str, terms) -> str:
    """Blank out the request's own metric and outcome names (e.g. "token spend demo") before reading verbs."""
    for t in sorted({x for x in terms if x}, key=len, reverse=True):
        text = re.sub(re.escape(t), " ", text, flags=re.I)
    return text


def summary(ans: dict, funded_places: set[str], all_places: set[str], funded_any: bool,
            terms=()) -> tuple[str | None, str]:
    """Words only: the figures follow in the deterministic detail. No statement may contradict the allocation."""
    text = ans["summary"].strip()
    if not 40 <= len(text) <= 450 or not text.endswith((".", "!", "?")):
        return None, "summary length out of bounds or cut off"
    if re.search(r"\d", text):
        return None, "summary contains figures or IDs (they belong to the deterministic detail)"
    if CAUSAL.search(text) or re.search(r"\bbecause of the (?:new|changed)\b", text, re.I):
        return None, "unsupported causal or certainty language"
    bad = allocation_contradictions(without_terms(text, terms), funded_places, all_places, funded_any)
    if bad:
        return None, bad[0]
    return text, "words only; funding statements match the plan"


EXCLUDE_CUE = re.compile(r"\b(not|no|never|exclude[sd]?|excluding|out of|without|except|skip|avoid|hold|pause[sd]?|drop|"
                         r"leave|remove|unless|only)\b", re.I)


def exclusion(item: dict, sentence: str, scope_by_id: dict[str, dict]) -> tuple[list[str], list[str], str]:
    """Restrict a model exclusion to IDs the sentence itself names, and only when it carries an exclusion cue."""
    if not EXCLUDE_CUE.search(sentence):
        return [], [], "sentence has no exclusion wording"
    low = sentence.lower()
    sids = [i for i in item["scope_ids"] if i.lower() in low or
            (scope_by_id.get(i, {}).get("region") and str(scope_by_id[i]["region"]).lower() in low)]
    aids = [i for i in item["ad_ids"] if re.search(rf"\b{re.escape(i.lower())}\b", low)]
    dropped = len(item["scope_ids"]) + len(item["ad_ids"]) - len(sids) - len(aids)
    return sids, aids, f"{len(sids) + len(aids)} named in the sentence" + (f", {dropped} dropped" if dropped else "")
