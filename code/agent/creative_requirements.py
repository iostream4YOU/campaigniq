"""Creative eligibility: decompose restrictions into atomic checks and verify them.

A restriction comes from the ad limit that governs a pair at the cutoff (the
latest limit published and effective by ``as_of``) or from a question
sentence. Each sentence is split into atomic requirements:

=================  =========================================  ==================
kind               example                                    resolved by
=================  =========================================  ==================
cta                "Keep the ... Learn More action"            ads.cta (structured)
media_kind         "caption-only", "exactly one image"        ads.media_path
max_played_ms      "maximum 4-second video slot"              played window or duration
silent_cut         "Use the silent graphic cut"               ffmpeg audio level
copy_language      "only the English body copy"               script / stop words
visible_text       quoted text, "labeled Quick Share"         OCR in window (positive only)
copy_message       "Keep the app order-ahead message"         text model
visual             "show a real hand holding the case"        vision model
informational      "Both historical arms used ..."            no check
scope_directive    "Check the media as served"                sets checking scope
=================  =========================================  ==================

Verification is conservative. Local evidence can *satisfy* a requirement only
when the check is objective (field equality, measured duration or audio
level, an exact OCR phrase). OCR not finding a phrase never fails a
requirement; it leaves it unresolved for the vision model. Anything that
cannot be settled stays ``unresolved`` and blocks funding in the strict
policy (see ``planner``).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from . import assets as assetmod
from . import audio_checks
from .creative import media_files

SCOPE_DIRECTIVE = re.compile(
    r"approved package uses the delivered ad|Check the media as served|preview master is available|"
    r"Apply the limit to the footage that actually played|Cross-check this unit against|"
    r"Signed trafficking handoff for both trial variants", re.I)
REQUIREMENT_WORDS = re.compile(
    r"\b(must|requires?|required|needs?|only|keep|show|shows|showing|use|uses|visible|visibly|legible|readable|"
    r"cannot|can't|excluded|outside|insufficient|does not count|do not|start on|introduce|fit|accepts?|"
    r"reserved for|cleared (?:only|for)|is the version cleared|not approved|not in this booking|send no|"
    r"stay unchanged|unchanged|retain)\b", re.I)
TEST_QUOTE = re.compile(r"costs \$\d+|\$\d+(?:\.\d+)? (?:for each|per|each) arm|per arm per day|available per arm|media floor|setup is \$|test slot is|start date is day zero|days? after delivery|mutually exclusive", re.I)
CAVEAT = re.compile(r"do(?:es)? not establish|is fine|may carry|is (?:still )?pending|is available for production|"
                    r"booked separately|separate placement|used the full", re.I)
VISUAL_WORDS = re.compile(
    r"\b(artwork|image|picture|still|render|photo|footage|shot|opening|frame|screen|visible|visibly|wrapper|cover|"
    r"hero|view|card|visual|cut|scene|tile|gallery|logo|sign|board|presenter|wearer|hand|cup|drink|device|shoe|"
    r"sequence|window|title|dialog|section|selector|list|checkout|labeled|legible|readable|display|presentation|"
    r"swoosh|upper|finish|performer|talent)\b", re.I)
COPY_WORDS = re.compile(r"\b(caption|copy|message|wording|headline|line|text|invitation|promise|offer explanation)\b", re.I)
LANGS = ["English", "Telugu", "Marathi", "Spanish", "Hindi", "Tamil", "Kannada", "Bengali", "Gujarati", "Vietnamese"]
SCRIPT = {"Telugu": r"[ఀ-౿]", "Marathi": r"[ऀ-ॿ]", "Hindi": r"[ऀ-ॿ]",
          "Tamil": r"[஀-௿]", "Kannada": r"[ಀ-೿]", "Bengali": r"[ঀ-৿]",
          "Gujarati": r"[઀-૿]"}
STOP = {
    "English": {"the", "and", "your", "you", "with", "for", "to", "of", "in", "at", "a", "an", "is", "on", "get", "check"},
    "Spanish": {"el", "la", "los", "las", "tu", "con", "para", "de", "en", "y", "un", "una", "es", "por", "como", "que"},
    "Vietnamese": {"và", "của", "cho", "bạn", "với", "một", "các", "những", "được", "trong"},
}
WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


@dataclass
class Requirement:
    req_id: str
    source: str            # ad_limit | question
    source_id: str         # limit_id or case_id
    sentence: str
    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    negated: bool = False
    modality: str = "structured"   # structured | local_media | text | vision | none

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Verdict:
    req_id: str
    kind: str
    status: str            # satisfied | failed | unresolved | not_applicable
    method: str
    needs: str | None = None   # text | vision when unresolved
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.?!])\s+(?=[A-Z“\"])", text) if s.strip()]


def _window(sentence: str) -> dict[str, Any]:
    s = sentence.lower()
    if re.search(r"first second|opening second", s):
        return {"start_ms": 0, "end_ms": 1000, "basis": "first second"}
    if re.search(r"opening shot|opening\b|before introducing|introduce the", s):
        return {"start_ms": 0, "end_ms": 3000, "basis": "opening (first 3 s sampled)"}
    return {}


def decompose(text: str, source: str, source_id: str, cta_vocab: list[str]) -> list[Requirement]:
    """Split one restriction text into atomic requirements (every sentence is accounted for)."""
    out: list[Requirement] = []
    crop = re.search(r"top (\d+)% of its height", text)
    for i, s in enumerate(_sentences(text)):
        rid = f"{source_id}#{i + 1}"
        atoms: list[Requirement] = []
        rest = s
        if SCOPE_DIRECTIVE.search(s):
            out.append(Requirement(rid, source, source_id, s, "scope_directive", modality="none",
                                   params={"served_media": bool(re.search(r"as served|delivered ad", s, re.I)),
                                           "played_window": bool(re.search(r"actually played", s, re.I))}))
            continue
        if TEST_QUOTE.search(s) and not re.search(r"\b(artwork|frame|caption|crop|show|shows|display|visible|legible|logo|only if)\b", s, re.I):
            out.append(Requirement(f"{source_id}#{i + 1}", source, source_id, s, "informational",
                                   params={"why": "test quote terms (read by test_quotes)"}, modality="none"))
            continue
        if CAVEAT.search(s) and not re.search(r"\b(must|requires?|needs?|only)\b", s, re.I):
            out.append(Requirement(rid, source, source_id, s, "informational", modality="none"))
            continue
        m = re.search(r"maximum (\d+|\w+)-second", s, re.I)
        if m:
            n = int(m.group(1)) if m.group(1).isdigit() else WORD_NUM.get(m.group(1).lower())
            if n:
                atoms.append(Requirement(rid + "a", source, source_id, s, "max_played_ms", {"max_ms": n * 1000}))
                rest = rest.replace(m.group(0), "")
        if re.search(r"\bsilent\b[\w\s-]*\bcut\b|mute autoplay|without (?:sound|audio)\b", s, re.I) and source == "ad_limit":
            atoms.append(Requirement(rid + "b", source, source_id, s, "silent_cut", modality="local_media"))
        for lang in LANGS:
            if re.search(rf"\b{lang}\b (?:body copy|caption|copy)", s) and re.search(r"\b(only|requires?|signed off)\b", s, re.I):
                atoms.append(Requirement(rid + "c", source, source_id, s, "copy_language", {"language": lang}))
                rest = re.sub(rf"\b{lang}\b (?:body copy|caption|copy)", "", rest)
        if re.search(r"caption-only|no attached image or video|send no attached", s, re.I):
            atoms.append(Requirement(rid + "d", source, source_id, s, "media_kind", {"kind": "text"}))
            rest = re.sub(r"caption-only|send no attached image or video|no attached image or video", "", rest, flags=re.I)
        elif re.search(r"accepts exactly one image|single (?:in-hand )?tile", s, re.I) and not re.search(r"cannot", s, re.I):
            atoms.append(Requirement(rid + "d", source, source_id, s, "media_kind", {"kind": "image"}))
            rest = re.sub(r"accepts exactly one image", "", rest, flags=re.I)
        elif re.search(r"stand-alone tile cannot|swipe inventory|full [\w\s]*gallery", s, re.I):
            atoms.append(Requirement(rid + "d", source, source_id, s, "media_kind", {"kind": "carousel"}))
            rest = re.sub(r"A stand-alone tile cannot use this booking|Swipe inventory is signed for the full [\w\s]*gallery", "", rest, flags=re.I)
        for label in sorted(cta_vocab, key=len, reverse=True):
            if re.search(rf"(?<!\w){re.escape(label)}(?!\w)", s, re.I) and re.search(
                    r"\b(uses?|requires?|keep|with|reads|button|action)\b", s, re.I) and not re.search(r"stay as served", s, re.I):
                atoms.append(Requirement(rid + "e", source, source_id, s, "cta", {"label": label}))
                rest = re.sub(rf"(?:the )?(?:low-commitment )?{re.escape(label)}(?: action| button)?", "", rest, flags=re.I)
                break
        for q in re.findall(r"“([^”]+)”", s):
            neg = bool(re.search(rf"\bno “{re.escape(q)}”|without “{re.escape(q)}”", s))
            atoms.append(Requirement(rid + f"q{len(atoms)}", source, source_id, s, "visible_text",
                                     {"phrase": q, **_window(s)}, negated=neg, modality="local_media"))
        m = re.search(r"labeled ([A-Z][\w-]*(?: [A-Z][\w-]*)*)", s)
        if m:
            atoms.append(Requirement(rid + "l", source, source_id, s, "visible_text",
                                     {"phrase": m.group(1), **_window(s)}, modality="local_media"))
        if crop and i == 0 and source == "ad_limit":
            atoms.append(Requirement(rid + "k", source, source_id, s, "crop_render",
                                     {"y_max": int(crop.group(1)) / 100.0}, modality="vision"))
        # Whatever the structured atoms do not explain becomes a semantic atom.
        residual = re.sub(r"\b(the|a|an|this|that|for|with|and|in|of|to|is|are|must|requires?|needs?|keep|use|uses|"
                          r"placement|slot|booking|flight|unit|paid|current|next|only|be|its|it|on|at|by|visible|"
                          r"show|action|button|low-commitment|video|played|portion|fit|order-ahead|message)\b", " ", rest, flags=re.I)
        content = [w for w in re.findall(r"[A-Za-z][A-Za-z-]{3,}", residual)]
        has_req = bool(REQUIREMENT_WORDS.search(s))
        quoted_only = all(a.kind == "visible_text" for a in atoms) and atoms
        if has_req and (not atoms or (len(content) >= 3 and not quoted_only) or
                        any(a.kind == "max_played_ms" for a in atoms) and re.search(r"show", s, re.I)):
            visual = bool(VISUAL_WORDS.search(rest)) or bool(_window(s))
            copy = bool(COPY_WORDS.search(rest))
            if copy and re.search(r"\bin (?:the )?(?:copy|caption|body copy)\b", rest, re.I) and not re.search(
                    r"artwork|image|picture|footage|video itself|on screen|visible", rest, re.I):
                visual = False
            kind = "visual" if visual else ("copy_message" if copy else "visual")
            atoms.append(Requirement(rid + "s", source, source_id, s, kind, {**_window(s)},
                                     negated=bool(re.search(r"\b(cannot|excluded|outside|not approved|not in this booking|"
                                                            r"insufficient|does not count|do not)\b", s, re.I)),
                                     modality="vision" if kind == "visual" else "text"))
        if not atoms:
            atoms.append(Requirement(rid, source, source_id, s, "informational", modality="none"))
        out.extend(atoms)
    return out


def question_requirements(question: str, case_id: str) -> list[Requirement]:
    """Creative conditions stated in the question itself (applied to every candidate ad)."""
    out = []
    for i, s in enumerate(_sentences(question)):
        if re.search(r"works? without sound|without audio|sound[- ]off|muted", s, re.I):
            out.append(Requirement(f"{case_id}#q{i + 1}", "question", case_id, s, "sound_off_comprehension",
                                   modality="vision"))
    return out


# -- verification -------------------------------------------------------------------
def _ad_media_kind(ad: dict[str, Any]) -> str:
    files = media_files(ad)
    if not files:
        return "text"
    if any(f.suffix.lower() == ".mp4" for f in files):
        return "video"
    return "carousel" if len(files) > 1 else "image"


def _language_of(text: str) -> tuple[str | None, dict[str, int]]:
    scores: dict[str, int] = {}
    for lang, pat in SCRIPT.items():
        n = len(re.findall(pat, text))
        if n:
            scores[lang] = n
    if scores:
        best = max(scores, key=scores.get)
        if best in ("Marathi", "Hindi"):
            return "Devanagari", scores
        return best, scores
    words = re.findall(r"[a-záéíóúñü]+", text.lower())
    for lang, stops in STOP.items():
        scores[lang] = sum(w in stops for w in words)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if ranked and ranked[0][1] >= 2 and ranked[0][1] >= 2 * max(ranked[1][1], 1):
        return ranked[0][0], scores
    return None, scores


def verify(req: Requirement, ad: dict[str, Any], store: assetmod.AssetStore | None,
           played_end_ms: int | None) -> Verdict:
    v = Verdict(req.req_id, req.kind, "unresolved", "none")
    files = [assetmod.rel(f) for f in media_files(ad)]
    recs = [store.get(f) for f in files] if store else []
    recs = [r for r in recs if r]
    v.evidence["served_media"] = files
    if req.kind in ("informational", "scope_directive"):
        v.status, v.method = "not_applicable", "no check"
        return v
    if req.kind == "cta":
        have = (ad.get("cta") or "").strip()
        ok = have.lower() == req.params["label"].lower()
        v.status = "failed" if ok == req.negated else "satisfied"
        v.method, v.evidence["ad_cta"] = "ads.cta equality", have or None
        return v
    if req.kind == "media_kind":
        kind = _ad_media_kind(ad)
        v.status = "satisfied" if kind == req.params["kind"] else "failed"
        v.method, v.evidence["ad_media_kind"] = "ads.media_path count and type", kind
        return v
    if req.kind == "copy_language":
        lang, scores = _language_of(ad.get("ad_copy") or "")
        want = req.params["language"]
        want_norm = "Devanagari" if want in ("Marathi", "Hindi") else want
        v.method, v.evidence["detected"], v.evidence["scores"] = "script ranges and stop words", lang, scores
        if lang is None:
            v.status, v.needs = "unresolved", "text"
        else:
            v.status = "satisfied" if lang == want_norm else "failed"
        return v
    if req.kind == "max_played_ms":
        dur = None
        basis = None
        if played_end_ms is not None:
            dur, basis = played_end_ms, "video_segment_metrics played window"
        elif recs and recs[0]["kind"] == "video":
            dur, basis = recs[0]["duration_ms"], "asset duration (no segment report)"
        if dur is None:
            v.status = "failed" if _ad_media_kind(ad) != "video" else "unresolved"
            v.method = "media kind" if v.status == "failed" else "no duration"
            v.needs = None if v.status == "failed" else "vision"
        else:
            v.status = "satisfied" if dur <= req.params["max_ms"] else "failed"
            v.method, v.evidence["played_ms"], v.evidence["basis"] = "duration check", dur, basis
        return v
    if req.kind in ("silent_cut", "sound_off_comprehension"):
        start = req.params.get("start_ms", 0)
        end = req.params.get("end_ms")
        if played_end_ms is not None:
            end = played_end_ms if end is None else min(end, played_end_ms)
        res = (audio_checks.silent_cut(recs, start, end) if req.kind == "silent_cut"
               else audio_checks.sound_off(recs, ad, start, end))
        v.status, v.method = res["status"], res["method"]
        v.evidence["audio"] = res["evidence"]
        if req.kind == "silent_cut":
            v.evidence["max_volume_db"] = [a["max_volume_db"] for a in res["evidence"].get("assets", [])]
        v.needs = None
        return v
    if req.kind == "visible_text":
        start = req.params.get("start_ms", 0)
        end = req.params.get("end_ms")
        if played_end_ms is not None:
            end = played_end_ms if end is None else min(end, played_end_ms)
        hits = []
        for r in recs:
            hit = assetmod.find_phrase(assetmod.window_text(r, start, end), req.params["phrase"])
            if hit:
                hits.append({"asset": r["path"], **hit})
        v.method = "tesseract OCR on served media" + (f" within {start}-{end} ms" if end is not None else "")
        v.evidence["ocr_hits"] = hits
        if hits:
            v.status = "failed" if req.negated else "satisfied"
        else:
            v.status, v.needs = "unresolved", "vision"
            v.evidence["note"] = "OCR did not find the phrase; absence is not treated as proof."
        return v
    # copy_message, visual, crop_render, sound_off_comprehension: model work, with local context attached.
    v.needs = "text" if req.kind == "copy_message" else "vision"
    v.method = "deferred to model"
    ctx: dict[str, Any] = {"ad_copy": ad.get("ad_copy"), "cta": ad.get("cta"), "media_kind": _ad_media_kind(ad)}
    start = req.params.get("start_ms", 0)
    end = req.params.get("end_ms")
    if played_end_ms is not None:
        end = played_end_ms if end is None else min(end, played_end_ms)
        ctx["played_window_ms"] = [0, played_end_ms]
    ocr = []
    for r in recs:
        if req.kind == "crop_render" and r["kind"] == "image":
            ymax = req.params["y_max"]
            kept = assetmod.window_text(r, y_max=ymax)
            cut = [ln for ln in r.get("ocr", []) if ln not in kept]
            ctx.setdefault("crop", []).append({"asset": r["path"], "y_max": ymax,
                                               "text_kept": [ln["text"] for ln in kept],
                                               "text_removed_by_crop": [ln["text"] for ln in cut]})
        lines = assetmod.window_text(r, start, end)
        ocr.extend({"asset": r["path"], "t_ms": ln.get("t_ms"), "text": ln["text"]} for ln in lines[:40])
        if r["kind"] == "image":
            ctx.setdefault("colors", {})[r["path"]] = [c["name"] for c in r.get("colors", [])[:4]]
        if r["kind"] == "video":
            ctx.setdefault("audio", {})[r["path"]] = r["audio"]
    ctx["ocr_lines"] = ocr
    v.evidence["context"] = ctx
    return v


def pair_status(verdicts: list[Verdict]) -> str:
    st = {v.status for v in verdicts}
    if "failed" in st:
        return "failed"
    if "unresolved" in st:
        return "unresolved"
    return "satisfied" if verdicts else "no_restriction"
