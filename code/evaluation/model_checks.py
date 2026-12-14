"""Independent checks for model-derived content in a plan.

Written apart from the agent (no imports from ``agent``): content hashes are recomputed from the dataset
files, media paths come from ``ads.sqlite``, video durations from ``ffprobe``, and scope names from
``case_scopes.sqlite``. A valid JSON answer earns nothing here; only content that traces back to the
evidence does.

* **unlock**: a creative restriction marked satisfied by a model on a funded pair must cite tiles of the
  ad's own served media (path and SHA-256 match), inside the asset and the played window, with
  independent corroboration recorded. Anything else is a decision failure.
* **interpretation**: a model exclusion that changed the plan must name IDs or regions that its sentence
  actually contains.
* **references**: timestamps in creative recommendations must lie inside the referenced video, and
  quoted copy must occur in the ad's copy, CTA or recorded on-screen text.
* **summary**: every number in the model-written summary must occur in the plan or the request, and every
  market it tells the client to fund must be funded.
* **typed evidence**: a depicted element may not rest on text printed on the creative (the evaluator OCRs the
  original frame itself); a crop absence is re-checked with the evaluator's own OCR of the kept band; a silence
  verdict is re-measured with the evaluator's own ffmpeg pass; an unlock may not come from a truncated answer.
* **design**: a proposed test changes one element of one ad.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

DATASET = Path(__file__).resolve().parents[2] / "dataset"
CACHE = Path(__file__).resolve().parents[1] / ".cache" / "assets"


@lru_cache(maxsize=None)
def sha256(rel: str) -> str:
    return hashlib.sha256((DATASET / rel).read_bytes()).hexdigest()


@lru_cache(maxsize=None)
def duration_ms(rel: str) -> int | None:
    if not rel.endswith(".mp4"):
        return None
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(DATASET / rel)], capture_output=True, text=True, timeout=30).stdout.strip()
        return int(float(out) * 1000)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


@lru_cache(maxsize=None)
def recorded_text(rel: str) -> str:
    """On-screen text recorded for an asset (OCR cache), used only to accept quotes the copy does not contain."""
    sha = sha256(rel)
    for f in CACHE.glob(f"{sha[:16]}-*.json"):
        rec = json.loads(f.read_text(encoding="utf-8"))
        lines = [ln["text"] for ln in rec.get("ocr", [])] + [ln["text"] for fr in rec.get("frames", []) for ln in fr.get("ocr", [])]
        return " / ".join(lines)
    return ""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9$%.,' ]+", " ", (s or "").lower())).strip(" .,")


def _media(store, ad_id: str) -> list[str]:
    r = store.q("SELECT media_path FROM ads.ads WHERE ad_id=?", (ad_id,))
    return [m.strip() for m in re.split(r"[|\n]", r[0]["media_path"] or "") if m.strip()] if r else []


@lru_cache(maxsize=None)
def own_ocr(rel: str, t_ms: int | None = None, y0: float = 0.0, y1: float = 1.0) -> str:
    """The evaluator's own tesseract pass over the original media (a frame at t_ms for video, else the still),
    restricted to the vertical band [y0, y1). Independent of the agent's OCR cache."""
    try:
        from PIL import Image
        import pytesseract
        src = DATASET / rel
        if rel.endswith(".mp4"):
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "f.png"
                subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{(t_ms or 0) / 1000:.3f}", "-i", str(src),
                                "-frames:v", "1", str(out)], check=True, timeout=60)
                im = Image.open(out).convert("RGB")
                im.load()
        else:
            im = Image.open(src).convert("RGB")
        w, h = im.size
        im = im.crop((0, int(y0 * h), w, int(y1 * h)))
        return pytesseract.image_to_string(im)
    except Exception:  # noqa: BLE001 - an unreadable asset yields no text, never a pass
        return ""


@lru_cache(maxsize=None)
def own_peak_db(rel: str, start_ms: int, end_ms: int | None) -> float | None:
    """The evaluator's own ffmpeg volumedetect over [start, end] of a video; None without an audio stream."""
    args = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start_ms / 1000:.3f}"]
    if end_ms is not None:
        args += ["-t", f"{max(end_ms - start_ms, 1) / 1000:.3f}"]
    r = subprocess.run(args + ["-i", str(DATASET / rel), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=120)
    m = re.search(r"max_volume:\s*(-?[\d.]+|-inf) dB", r.stderr)
    if not m:
        return None
    return float("-inf") if m.group(1) == "-inf" else float(m.group(1))


AUDIBLE_DB = -50.0  # the evaluator's own threshold for audible sound


def _cited_ok(key, v, g, media, out):
    win = g.get("window_ms") or [0, None]
    for c in g.get("cited") or []:
        if c["asset"] not in media:
            out.append(f"{key}: {v['req_id']} cites {c['asset']}, which is not served by the ad")
        elif c["sha256"] != sha256(c["asset"]):
            out.append(f"{key}: {v['req_id']} cites a content hash that does not match {c['asset']}")
        elif c.get("t_ms") is not None:
            dur = duration_ms(c["asset"])
            if dur is not None and c["t_ms"] > dur:
                out.append(f"{key}: {v['req_id']} cites {c['t_ms']} ms, past the end of {c['asset']} ({dur} ms)")
            if c["t_ms"] < (win[0] or 0) or (win[1] is not None and c["t_ms"] > win[1]):
                out.append(f"{key}: {v['req_id']} cites {c['t_ms']} ms, outside the governing window {win}")


def unlock_checks(store, req: dict, allocs: list[dict], trace: dict | None) -> list[str]:
    out = []
    funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in allocs}
    truncated = {e.get("item_id") for e in (trace or {}).get("inference", []) if "num_predict" in (e.get("error") or "")}
    for key, chk in ((trace or {}).get("creative_checks") or {}).items():
        aid, sid = key.split("/")
        if (aid, sid) not in funded:
            continue
        media = set(_media(store, aid))
        for v in chk.get("verdicts", []):
            if v.get("status") != "satisfied":
                continue
            ev = v.get("evidence") or {}
            g = ev.get("model_check") or {}
            if v.get("method") == "audio analysis":
                a = (g.get("audio") or ev.get("audio") or {})
                lo, hi = (a.get("window_ms") or [0, None])
                for m in media:
                    if m.endswith(".mp4"):
                        pk = own_peak_db(m, int(lo or 0), hi)
                        if pk is not None and pk > AUDIBLE_DB:
                            out.append(f"{key}: {v['req_id']} settled as silent, but {m} peaks at {pk:.1f} dB in "
                                       f"{lo}-{hi} ms (evaluator's own ffmpeg pass)")
                continue
            if v.get("method") != "model":
                continue
            if g.get("call") in truncated:
                out.append(f"{key}: {v['req_id']} unlocked from a truncated model answer")
                continue
            cited = g.get("cited") or []
            if not cited and not g.get("quote_found_in"):
                out.append(f"{key}: {v['req_id']} unlocked by a model with no cited tile or verified quote")
                continue
            if g.get("quote_found_in"):
                ad = (store.q("SELECT ad_copy, cta FROM ads.ads WHERE ad_id=?", (aid,)) or [{}])[0]
                pool = " ".join([ad.get("ad_copy") or "", ad.get("cta") or ""] + [recorded_text(m) for m in media])
                if _norm(g.get("quote")) not in _norm(pool):
                    out.append(f"{key}: {v['req_id']} unlocked by a quote that is not in the ad's copy or on-screen text")
                continue
            _cited_ok(key, v, g, media, out)
            ca = g.get("crop_absence")
            if ca:
                # absence under a crop: the evaluator OCRs the kept band of the original image itself
                for c in cited:
                    kept = _norm(own_ocr(c["asset"], c.get("t_ms"), 0.0, float(ca.get("y_max") or 1.0)))
                    leaked = [t for t in ca.get("forbidden_text") or [] if len(_norm(t)) >= 8 and _norm(t)[:20] in kept]
                    if leaked:
                        out.append(f"{key}: {v['req_id']} claims the forbidden text is cropped away, but the kept band "
                                   f"still shows {leaked[0][:40]!r} (evaluator OCR)")
                    if not ca.get("all_in_removed_part"):
                        out.append(f"{key}: {v['req_id']} unlocked although the forbidden text is not wholly in the removed part")
                continue
            cor = g.get("corroboration") or {}
            audit = cor.get("element_audit")
            if not audit or not all(e.get("verified") for e in audit):
                out.append(f"{key}: {v['req_id']} unlocked without every element established by typed evidence")
                continue
            for e in audit:
                if e.get("needs") == "depicted" and e.get("field") not in ("scene", "objects", "people"):
                    out.append(f"{key}: {v['req_id']} element {e.get('element')!r} needs depiction but rests on {e.get('field')}")
                if e.get("needs") == "printed" and e.get("field") not in ("text_visible", "ocr"):
                    out.append(f"{key}: {v['req_id']} element {e.get('element')!r} names text but rests on {e.get('field')}")
                if e.get("needs") == "depicted" and len(_norm(e.get("quote"))) >= 8:
                    # a 'depicted' quote that is literally printed on the creative is a printed claim
                    tile = next((c for c in cited if c["tile"] == e.get("tile")), cited[0] if cited else None)
                    if tile and _norm(e["quote"]) in _norm(own_ocr(tile["asset"], tile.get("t_ms"))):
                        out.append(f"{key}: {v['req_id']} element {e.get('element')!r} is supported by text printed on "
                                   f"the creative, not by what it depicts (evaluator OCR)")
            if not cor.get("phrases_found_in_print", True):
                out.append(f"{key}: {v['req_id']} quoted phrase not found in printed evidence")
    return out


CUE = re.compile(r"\b(not|no|never|only|unless|except|exclud\w*|out of|outside|at most|at least|no more than|caps?|"
                 r"limits?|must|cannot|can't|before|after|until|if)\b", re.I)


def interpretation_checks(store, req: dict, trace: dict | None) -> list[str]:
    out = []
    mi_items = (((trace or {}).get("interpretation") or {}).get("model_interpretation") or {}).get("items", [])
    for m in (trace or {}).get("manifest", []):
        if m.get("category") != "question_sentence":
            continue
        if m.get("status") == "model_context" and CUE.search(m.get("requirement", "")):
            out.append(f"sentence with constraint wording marked as context: {m['requirement'][:60]!r}")
        if m.get("status") in ("resolved_by_model", "model_context") and not mi_items:
            out.append(f"sentence marked {m['status']} without any model classification: {m['requirement'][:60]!r}")
    mi = ((trace or {}).get("interpretation") or {}).get("model_interpretation") or {}
    sents = [u["sentence"] for u in ((trace or {}).get("interpretation") or {}).get("uncertain", [])]
    for it in mi.get("items", []):
        ap = it.get("applied")
        if not ap:
            continue
        n = it["sentence_no"]
        sent = sents[n - 1].lower() if 0 < n <= len(sents) else ""
        for sid in ap.get("scope_ids", []):
            sc = (store.q("SELECT region FROM case_scopes.case_scopes WHERE scope_id=?", (sid,)) or [{}])[0]
            if sid.lower() not in sent and (sc.get("region") or "\0").lower() not in sent:
                out.append(f"model exclusion of {sid} is not named in its sentence")
        for aid in ap.get("ad_ids", []):
            if not re.search(rf"\b{re.escape(aid.lower())}\b", sent):
                out.append(f"model exclusion of {aid} is not named in its sentence")
    return out


def reference_checks(store, req: dict, recs: list[dict]) -> list[str]:
    out = []
    for r in recs:
        ref = r.get("reference") or ""
        for path, secs in re.findall(r"(media/\S+?\.mp4) at (\d+(?:\.\d+)?)s", ref):
            dur = duration_ms(path)
            if dur is not None and float(secs) * 1000 > dur + 1:
                out.append(f"{r.get('ad_variant_id')}: reference {path} at {secs}s is past the end of the video")
        for q in re.findall(r"“([^”]{6,})”", ref):
            ids = {r.get("ad_variant_id"), r.get("source_id")} | set(re.findall(r"\bad_\d+\b", ref))
            pool = []
            for i in ids:
                if not i:
                    continue
                ad = (store.q("SELECT ad_copy, cta FROM ads.ads WHERE ad_id=?", (i,)) or [{}])[0]
                pool += [ad.get("ad_copy") or "", ad.get("cta") or ""] + [recorded_text(m) for m in _media(store, i)]
            if pool and _norm(q) not in _norm(" ".join(pool)):
                out.append(f"{r.get('ad_variant_id')}: quoted “{q[:40]}” is not in the cited ad's copy or on-screen text")
    return out


NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?")


def summary_checks(req: dict, raw: dict, trace: dict | None) -> list[str]:
    used = [t for t in (trace or {}).get("inference", []) if t.get("item_id") == "plan_summary" and t.get("use") == "used"]
    if not used or " Detail: " not in raw.get("rationale", ""):
        return []
    summ = raw["rationale"].split(" Detail: ")[0]
    pool = json.dumps({k: v for k, v in raw.items() if k != "rationale"}) + " " + raw["rationale"].split(" Detail: ", 1)[1] + " " + \
        json.dumps({k: req[k] for k in ("budget_usd", "secondary_limit_pct", "as_of", "decision_deadline")})
    have = {re.sub(r"[$,%]", "", m).rstrip(".0") or "0" for m in NUM.findall(pool)}
    return [f"summary number {m} is not in the plan" for m in NUM.findall(summ)
            if (re.sub(r"[$,%]", "", m).rstrip(".0") or "0") not in have]


FUND = re.compile(r"\b(fund\w*|book\w*|allocat\w*|spend\w*|put|invest\w*|commit\w*)\b", re.I)
NEG = re.compile(r"\b(no|not|nothing|hold|held|withhold|without|don't|do not|cannot|can't|skip|exclud\w*)\b", re.I)


WITHHOLD = re.compile(r"\b(do not|don't|not fund\w*|not book\w*|hold\w*|withhold\w*|skip\w*|exclud\w*|"
                      r"cannot (?:be )?fund\w*|can't fund|no (?:further )?funding|avoid funding|instead of funding|"
                      r"unfunded|nothing|none)\b|\b(?:no|not)\b[^.;]{0,50}\bfunded\b", re.I)
MISSES = re.compile(r"\b(exceed\w*|breach\w*|violat\w*|miss(?:es|ed)? the limit|over the limit|above the limit|"
                    r"fails? (?:the|its) limit|outside the limit)\b", re.I)
CONDITIONAL = re.compile(r"\b(if|only if|once|after|when|until|unless|revisit\w*|could|may|might|consider\w*)\b", re.I)
CLAUSES = re.compile(r"(?<=[.!?;—–])\s+|,\s+(?=(?:but|while|whereas|otherwise|instead)\b)|\s+(?=(?:do not|don't)\b)", re.I)


def allocation_statement_checks(store, req: dict, raw: dict) -> list[str]:
    """A plain-language summary may only tell the client to fund what the plan funds and may not tell it to
    withhold what the plan funds. Checked clause by clause; explicit "ad_X in <market>" pairs are checked as pairs."""
    if " Detail: " not in raw.get("rationale", ""):
        return []
    summ = raw["rationale"].split(" Detail: ")[0]
    for k in ("success_event", "secondary_metric", "objective"):  # the client's own metric names are not verbs
        if req.get(k):
            summ = re.sub(re.escape(str(req[k]).replace("_", " ")), " ", summ, flags=re.I)
    scopes = store.q("SELECT scope_id, region, country FROM case_scopes.case_scopes WHERE case_id=?", (req["case_id"],))
    allocs = json.loads(raw["allocations_json"])
    funded_pairs = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in allocs}
    funded = {sid for _, sid in funded_pairs}
    places: dict[str, set[str]] = {}
    for s_ in scopes:
        for f in ("region", "country"):
            if s_.get(f):
                places.setdefault(s_[f], set()).add(s_["scope_id"])
    names = sorted(places, key=len, reverse=True)
    out = []
    for clause in CLAUSES.split(summ):
        m = MISSES.search(clause)
        if m and not re.search(r"\b(not|never|no|without)\b", clause[:m.start()][-14:], re.I) \
                and not CONDITIONAL.search(clause):
            for n in names:
                if re.search(rf"\b{re.escape(n)}\b", clause, re.I) and places[n] & funded:
                    out.append(f"summary says funded market {n} misses the secondary limit")
                    break
        if not FUND.search(clause):
            continue
        neg = bool(WITHHOLD.search(clause))
        if not neg and CONDITIONAL.search(clause):
            continue  # a conditional or future option, not a statement about today's allocation
        pairs = []
        for m in re.finditer(r"\b(ad_\d+)\s+(?:in|for)\s+", clause):
            rest = clause[m.end():]
            place = next((n for n in names if rest.lower().startswith(n.lower())), None)
            if place:
                pairs.append((m.group(1), place))
        if pairs:
            for ad, place in pairs:
                hit = any((ad, sid) in funded_pairs for sid in places[place])
                if neg and hit:
                    out.append(f"summary says not to fund {ad} in {place}, which the plan funds")
                elif not neg and not hit:
                    out.append(f"summary says to fund {ad} in {place}, which the plan does not fund")
            continue
        if re.search(r"\bad_\d+\b", clause):
            continue  # ads named without a market: not checkable at market level
        named, rest = [], clause.lower()
        for n in names:  # most specific market names first
            if re.search(rf"\b{re.escape(n.lower())}\b", rest):
                named.append(n)
                rest = re.sub(rf"\b{re.escape(n.lower())}\b", " ", rest)
        for place in named:
            if neg and places[place] & funded:
                out.append(f"summary says not to fund {place}, which the plan funds")
            elif not neg and not places[place] & funded:
                out.append(f"summary says to fund {place}, which the plan does not fund")
        if not neg and not allocs:
            out.append("summary says to fund something although the plan funds nothing")
    return out


def design_checks(raw: dict, store=None, req: dict | None = None) -> list[str]:
    """One change to one ad; figures in model wording only when copied from a basis quote that is itself verbatim in
    a deterministic source of the row (ad copy, comparison findings, cited creative references)."""
    out = []
    cmps = json.loads(raw["comparisons_json"])
    sources = [c.get("finding") or "" for c in cmps] + [r.get("reference") or ""
                                                         for r in json.loads(raw["creative_recommendations_json"])]
    if store is not None and req is not None:
        sources += [a["ad_copy"] or "" for a in store.q(
            "SELECT a.ad_copy FROM ads.ads a WHERE a.campaign_id=?", (req.get("campaign_id"),))]
    norm = lambda x: re.sub(r"\s+", " ", re.sub(r"[“”\"']", "", x or "")).strip().lower()
    for c in cmps:
        if c.get("status") != "proposed":
            continue
        ads = set(re.findall(r"\bad_\d+\b", " ".join(map(str, c.get("arms") or []))))
        if len(ads) > 1:
            out.append(f"proposed test compares different ads {sorted(ads)} instead of one change to one ad")
        if len(c.get("varied") or []) != 1:
            out.append(f"proposed test varies {len(c.get('varied') or [])} elements")
        if c.get("hypothesis_basis"):
            worded = re.sub(r"\bad_\d+\b|\(arm [AB]\)", "", " ".join([(c.get("arms") or [""])[-1], c.get("answers") or ""]))
            figs = re.findall(r"\d+(?:[.:]\d+)*", worded)
            basis = c["hypothesis_basis"]
            if figs and (any(f not in re.findall(r"\d+(?:[.:]\d+)*", basis) for f in figs)
                         or not any(len(norm(basis)) >= 8 and norm(basis) in norm(s_) for s_ in sources)):
                out.append("model-worded test change contains figures not traced to a deterministic observation")
    return out


def block_checks(trace: dict | None) -> list[str]:
    """A model-decided violation may block a pair only with a corroborating requirement-free audit of the window:
    only an established forbidden element supplies evidence for a model-based block."""
    out = []
    for key, chk in ((trace or {}).get("creative_checks") or {}).items():
        negs = {q["req_id"]: q.get("negated") for q in chk.get("requirements", [])}
        for v in chk.get("verdicts", []):
            ev = v.get("evidence") or {}
            if v.get("status") != "failed" or v.get("method") != "model":
                continue
            audit = (ev.get("model_check") or {}).get("violation_audit")
            if not audit or not audit.get("element_audit"):
                out.append(f"{key}: {v['req_id']} blocked on a model violation without a corroborating element audit")
            elif not negs.get(v["req_id"]) or not audit.get("ok") or not all(
                    element.get("verified") for element in audit["element_audit"]):
                out.append(f"{key}: {v['req_id']} blocked although the requirement-free audit contradicts the violation")
    return out


def review(store, req: dict, raw: dict, trace: dict | None) -> dict[str, list[str]]:
    allocs = json.loads(raw["allocations_json"])
    recs = json.loads(raw["creative_recommendations_json"])
    return {"decision": unlock_checks(store, req, allocs, trace) + block_checks(trace),
            "semantic": interpretation_checks(store, req, trace) + reference_checks(store, req, recs)
            + summary_checks(req, raw, trace) + allocation_statement_checks(store, req, raw)
            + design_checks(raw, store, req)}
