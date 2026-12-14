"""Grounded verification of creative restrictions with a local vision model.

A restriction the deterministic checks leave open (``visual``, ``visible_text``, ``crop_render``,
``sound_off_comprehension``, ``copy_message``) goes through three steps:

1. **Requirement check** (case-scoped): the model sees the served media as numbered tiles (video
   frames inside the governing window, a still, or the kept/removed parts of a crop) and returns
   ``satisfied``/``violated``/``uncertain`` with the tiles it relied on.
2. **Grounding** (deterministic): every cited tile must be one that was sent and must lie inside the
   window; the tile resolves to asset path, content hash, timestamp and crop box.
3. **Corroboration** from evidence the requirement could not steer:
   * tesseract OCR of the cited frame or crop region, and
   * an open-ended description of the cited frame at full resolution (``describe_frame``). The
     prompt never mentions the requirement, so it is cached per asset, frame and crop and reused
     across cases.
   A ``satisfied`` verdict unlocks spending only when every quoted phrase is found and at least half
   of the requirement's content words appear in that independent evidence. Agreement between two
   leading questions is not used as proof.

``violated`` keeps the pair out (as an unresolved check would under the strict policy); ``uncertain``
or an ungrounded ``satisfied`` stays unresolved, so the money stays held.
"""
from __future__ import annotations

import re
from typing import Any

from . import assets as assetmod
from . import audio_checks
from . import tasks
from .inference import ImageInput

VERSION = "vc4"
TEXTISH = re.compile(r"[“\"']|\b(text|caption|label|labeled|labelled|headline|price|legible|readable|says|reads|"
                     r"section|title|logo|address|name|introduction|presents|line|tagline|slogan|wording|message|copy|"
                     r"promise|search|url|cta|button)\b", re.I)
# Reasoning from frames about whether audio exists is not evidence of anything.
AUDIO_CLAIM = re.compile(r"\b(no|without( any)?|lacks?|absence of)\s+(audio|sound|music|voice)\w*|\baudio elements?\b|"
                         r"\bsilent\b|\bmuted?\b", re.I)
# Objects in a frame description that are really printed text: not evidence that something is depicted.
TEXT_OBJECT = re.compile(r"^\s*(text|caption|label|headline|title|tagline|wordmark|logo text|words?)\b|[“\"']", re.I)
# Element typing. An element of a restriction needs PRINTED evidence when it names text (anchor words, quoted
# phrases, proper names) and DEPICTED evidence otherwise. Placement, timing and render-geometry words are context.
TEXT_ANCHOR = re.compile(r"\b(text|caption|label\w*|headline|price|legible|readable|says|reads|title|logo|address|name|"
                         r"line|tagline|slogan|wording|message|copy|promise|search|url|cta|button|proposition|offer|"
                         r"disclaimer|code)\b", re.I)
TIMING = set("opening start beginning end ending final first last second seconds frame frames moment played portion "
             "window".split())
# Which asset is meant (settled by the served file's identity and hash), not something the frame can show.
PROVENANCE = set("common shared same original supplied approved delivered associated current existing".split())
CONTEXT_HEAD = re.compile(r"((?:[\w-]+\s+){1,3})(?:placement|slot|booking|unit|package|handoff|channel|audience)\b", re.I)
CONDITIONAL = re.compile(r"\b(if|unless|only when|provided that|as long as|in case)\b", re.I)

# Words a crop render satisfies by construction: the geometry is applied when rendering and the caption and CTA
# are served from the catalog unchanged.
CROP_BY_CONSTRUCTION = set("render rendered cleared crop cropped top bottom height width percent supplied unchanged "
                           "caption cta button photo image".split())
GENERIC = set("""the a an and or of to in on at for with by from as is are be must should needs need required requires
require show shows showing shown visible visibly served serve window video videos image images artwork creative frame
frames unit placement slot cut only keep kept uses use using it its this that these those their there which who what
when where while before after into onto over under than then also both either each every any all clearly actually
played play plays during first last same next one two three seconds second ms within inside without""".split())

# A "satisfied" verdict whose own text says the thing is missing (seen in model selection, probe v2_window).
CONTRADICTS = re.compile(r"\b(?:is|are|was|were)? ?not (?:clearly )?(?:visible|shown|present|legible|readable|displayed|seen)|"
                         r"\bno (?:visible )?(?:sign|trace) of\b|\bdoes not (?:show|display|include|contain)\b|\b(?:absent|missing)\b|"
                         r"\bcannot (?:be )?(?:see|seen|read|confirm)", re.I)

def contradiction(text: str, words: list[str]) -> str | None:
    """A negative observation about the requirement's own subject, e.g. "the packaging is not visible" for a
    packaging requirement. Negative remarks about other things ("does not contain the address") are not."""
    stems = {_stem(w) for w in words}
    for clause in re.split(r"[.;,]|\band\b|\bbut\b|\bwhile\b|\bwhereas\b", text):
        m = CONTRADICTS.search(clause)
        if m and stems & {_stem(t) for t in _norm(clause).split()}:
            return m.group(0)
    return None


def is_textual(req) -> bool:
    return req.kind in ("visible_text", "copy_message") or bool(TEXTISH.search(req.sentence)) or bool(quoted(req.sentence))


tasks.register("verify_requirements", {
    "type": "object",
    "properties": {"results": {"type": "array", "maxItems": 2, "items": {
        "type": "object",
        "properties": {
            "no": {"type": "integer"},
            "verdict": {"type": "string", "enum": ["satisfied", "violated", "uncertain"]},
            "evidence": {"type": "array", "maxItems": 2, "items": {
                "type": "object",
                "properties": {"tile": {"type": "integer"}, "observation": {"type": "string", "maxLength": 140},
                               "text_read": {"type": "array", "maxItems": 3, "items": {"type": "string", "maxLength": 70}}},
                "required": ["tile", "observation", "text_read"], "additionalProperties": False}},
            "reason": {"type": "string", "maxLength": 180},
        },
        "required": ["no", "verdict", "evidence", "reason"], "additionalProperties": False}}},
    "required": ["results"], "additionalProperties": False,
}, "vision", VERSION)
tasks.register("establish_elements", {
    "type": "object",
    "properties": {"elements": {"type": "array", "maxItems": 5, "items": {
        "type": "object",
        "properties": {
            "element": {"type": "string", "maxLength": 80},
            "status": {"type": "string", "enum": ["depicted", "printed", "not_established"]},
            "tile": {"type": "integer"},
            "field": {"type": "string", "enum": ["scene", "objects", "people", "text_visible", "ocr", "none"]},
            "quote": {"type": "string", "maxLength": 100},
        },
        "required": ["element", "status", "tile", "field", "quote"], "additionalProperties": False}}},
    "required": ["elements"], "additionalProperties": False,
}, "text", "ee2")
ESTABLISH_SYSTEM = (
    "You audit evidence for an ad restriction. Split the restriction into the things it requires (copy each element's "
    "words exactly from the restriction). For each element, look only in the evidence record, which was written without "
    "knowing the restriction. Mark it 'depicted' if a scene, objects or people entry shows the thing itself; 'printed' "
    "if it appears only as words in text_visible or ocr; 'not_established' if neither shows it. Words printed on the "
    "creative that claim a feature exists are 'printed', not 'depicted'. Quote the exact entry you used. Answer with JSON "
    "matching the schema.")

tasks.register("describe_frame", {
    "type": "object",
    "properties": {
        "scene": {"type": "string"},
        "objects": {"type": "array", "maxItems": 12, "items": {"type": "string"}},
        "people": {"type": "array", "maxItems": 6, "items": {"type": "string"}},
        "text_visible": {"type": "array", "maxItems": 15, "items": {"type": "string"}},
    },
    "required": ["scene", "objects", "people", "text_visible"], "additionalProperties": False,
}, "vision", "vc3")
tasks.register("verify_copy_requirement", {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["satisfied", "violated", "uncertain"]},
        "quote": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "quote", "reason"], "additionalProperties": False,
}, "text", VERSION)

VERIFY_SYSTEM = ("You check whether served ad media meets a client's creative restriction. Judge only what the numbered "
                 "tiles show. Cite the tile numbers you relied on. If the tiles do not clearly show it, answer uncertain. "
                 "Answer with JSON matching the schema.")
DESCRIBE_SYSTEM = ("Describe this ad frame factually: the scene, the objects, the people and every piece of text you can "
                   "read, copied exactly. Do not guess at text you cannot read. Answer with JSON matching the schema.")
COPY_SYSTEM = ("You check whether an ad's copy meets a client's restriction. Quote the exact words from the supplied copy "
               "that show it, or answer uncertain. Answer with JSON matching the schema.")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9$%]+", " ", s.lower()).strip()


# Output budget per restriction: the schema caps above allow at most about 1,000 characters of JSON per result
# (2 x (140 + 3 x 70) + 180 + keys), roughly 320 tokens. With two contact sheets (~2,200 prompt tokens) and the
# packet, two restrictions per call keep prompt plus output inside num_ctx 4096.
BATCH_MAX = 2
TOKENS_PER_RESULT = 340


def content_words(sentence: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z']{3,}", sentence)
    out = []
    for w in words:
        lw = w.lower().strip("'")
        if lw in GENERIC or lw in out:
            continue
        out.append(lw)
    return out


def quoted(sentence: str) -> list[str]:
    return [q.strip() for q in re.findall(r"[“\"]([^”\"]{2,80})[”\"]", sentence)]


def _stem(w: str) -> str:
    return re.sub(r"(ing|ed|es|s)$", "", w)


def _covers(words: list[str], haystack: str) -> list[str]:
    hay = {_stem(t) for t in _norm(haystack).split()}
    return [w for w in words if _stem(w) in hay]


def describe_frame(gw, log: list[dict], cid: str, tile: dict[str, Any], image_path) -> dict[str, Any] | None:
    """Open-ended, requirement-free description of one full-resolution frame or crop part (asset-scoped cache)."""
    where = f"{tile['asset']} " + (f"at {tile['t_ms'] / 1000:.1f}s" if tile.get("t_ms") is not None else
                                   (f"{tile.get('part', 'still')} pixels {tile.get('crop')}"))
    return tasks.run_task(gw, "describe_frame", "Describe the frame.", log, cid,
                          images=[ImageInput(path=image_path, label=where)], max_output_tokens=350,
                          dedup_key=f"frame:{tile['sha256']}:{tile.get('t_ms')}:{tile.get('crop')}",
                          item_id=f"frame:{tile['sha256'][:12]}:{tile.get('t_ms')}:{tile.get('part', '')}",
                          cache_scope="asset", system=DESCRIBE_SYSTEM)


def _tile_image(rec: dict[str, Any], tile: dict[str, Any], sent: list[dict[str, Any]]):
    """Full-resolution image for a tile: the frame itself for video, the still or crop part otherwise."""
    if tile.get("t_ms") is not None and rec["kind"] == "video":
        f = assetmod.frame_files(rec, tile["t_ms"], tile["t_ms"], max_frames=1)
        return f[0][0] if f else None
    for item in sent:
        if any(t["tile"] == tile["tile"] for t in item["tiles"]):
            return item["path"]
    return None


def _window(req, played_end_ms: int | None) -> tuple[int, int | None]:
    start = int(req.params.get("start_ms", 0) or 0)
    end = req.params.get("end_ms")
    if played_end_ms is not None:
        end = played_end_ms if end is None else min(end, played_end_ms)
    return start, end


def verify_pair(gw, log: list[dict], cid: str, as_of: str, reqs: list, ad: dict[str, Any], recs: list[dict[str, Any]],
                played_end_ms: int | None, contexts: dict[str, Any], place_words: set[str] | None = None) -> dict[str, dict[str, Any]]:
    """Check every open restriction of one ad/placement pair; at most BATCH_MAX restrictions per vision call."""
    media = [r for r in recs if r]
    out: dict[str, dict[str, Any]] = {}
    groups: dict[tuple, list] = {}
    # A crop rule defines what will be served, so every other check of the pair is judged on the cropped render.
    pair_crop = next((r.params.get("y_max") for r in reqs if r.kind == "crop_render" and r.params.get("y_max")), None)
    for req in reqs:
        start, end = _window(req, played_end_ms)
        if req.kind in ("sound_off_comprehension", "silent_cut"):
            res = (audio_checks.sound_off(media, ad, start, end) if req.kind == "sound_off_comprehension"
                   else audio_checks.silent_cut(media, start, end))
            out[req.req_id] = {"status": res["status"], "method": res["method"], "grounding": {"audio": res["evidence"]}}
        elif audio_checks.AUDIO_CONTENT.search(req.sentence):
            res = audio_checks.audio_content(req, media, start, end)
            out[req.req_id] = {"status": res["status"], "method": res["method"], "grounding": {"audio": res["evidence"]}}
        elif req.kind == "copy_message" and not (media and re.search(r"\b(show|video|frame|visible|on-screen|image)\b",
                                                                      req.sentence, re.I)):
            out[req.req_id] = _verify_copy(gw, log, cid, as_of, req, ad, media, start, end)
        elif not media:
            out[req.req_id] = {"status": "unresolved", "method": "no served media to inspect", "grounding": None}
        else:
            groups.setdefault((start, end, pair_crop), []).append(req)
    dupes: dict[str, str] = {}
    for key in list(groups):  # the same restriction text on the same pair and window is judged once
        first: dict[str, str] = {}
        uniq = []
        for q in groups[key]:
            if q.sentence in first:
                dupes[q.req_id] = first[q.sentence]
            else:
                first[q.sentence] = q.req_id
                uniq.append(q)
        groups[key] = uniq
    for (start, end, y), group in groups.items():
        for i in range(0, len(group), BATCH_MAX):
            out.update(_verify_group(gw, log, cid, as_of, group[i:i + BATCH_MAX], ad, media, start, end, y, contexts,
                                     place_words or set()))
    for rid, src in dupes.items():
        out[rid] = {**out[src], "method": out[src]["method"] + f" (same restriction text as {src})"}
    return out


def _how(req) -> str | None:
    if req.kind == "sound_off_comprehension":
        return ("Judge with the sound off: do the on-screen words and pictures alone carry the offer and what to do next? "
                "Base this only on what is visible; do not reason about whether the video has audio.")
    if req.negated:
        return "This restriction forbids something: satisfied means the served media does not show it."
    return None


def _verify_group(gw, log, cid, as_of, group, ad, media, start, end, y_max, contexts, place_words) -> dict[str, dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    n = 1
    for r in media[:2]:
        items = assetmod.evidence_images(r, start, end, max_tiles=8 if len(media) == 1 else 4, crop_y_max=y_max, first_tile=n)
        sent += items
        n += sum(len(i["tiles"]) for i in items)
    if not sent:
        return {q.req_id: {"status": "unresolved", "method": "no frames inside the governing window", "grounding": None}
                for q in group}
    tiles = {t["tile"]: (t, rec) for item in sent for t in item["tiles"] for rec in media if rec["sha256"] == t["sha256"]}
    if y_max:  # text the crop keeps and text it removes, by OCR box position, so the model is not shown cropped-away text as served
        ocr = {"kept_by_crop": [ln["text"] for r in media for ln in assetmod.window_text(r, y_max=y_max)],
               "removed_by_crop": [ln["text"] for r in media for ln in r.get("ocr", [])
                                   if ln not in assetmod.window_text(r, y_max=y_max)]}
    else:
        ocr = {"in_window": [ln["text"] for r in media for ln in assetmod.window_text(r, start, end)][:30]}
    prompt = tasks.evidence_block({
        "restrictions": [{"no": i + 1, "text": q.sentence, **({"how": _how(q)} if _how(q) else {})}
                         for i, q in enumerate(group)],
        "served_window_s": [start / 1000, None if end is None else end / 1000],
        # No ad copy or CTA here: a visual verdict must come from the media, and identical media with identical
        # restriction text must get one shared answer (the prompt, and so the cache key, is ad-independent).
        "tiles": [{"tile": t["tile"], "asset": t["asset"], "t_s": None if t["t_ms"] is None else t["t_ms"] / 1000,
                   "part": t.get("part")} for item in sent for t in item["tiles"]],
        "ocr_text": ocr,
        "how_to_judge": ("For each restriction: satisfied = the served media (the tiles; for a crop only the kept part) does "
                         "what the restriction requires and shows nothing it forbids; violated = it clearly does not; "
                         "uncertain = the tiles do not let you tell. Cite the tiles you looked at. Keep observations short."),
    })
    item_id = f"verify:{ad.get('ad_id')}:{'+'.join(q.req_id for q in group)}"
    ans = tasks.run_task(gw, "verify_requirements", prompt, log, cid,
                         images=[ImageInput(path=i["path"], label=i["label"]) for i in sent],
                         max_output_tokens=TOKENS_PER_RESULT * len(group) + 60,
                         item_id=item_id, as_of=as_of, system=VERIFY_SYSTEM,
                         retry_truncated=len(group) == 1,  # a cut-off batch is split first; a single one is retried
                         dedup_key="verify:" + "|".join(q.sentence for q in group) + f":{[r['sha256'] for r in media]}:"
                                   f"{start}:{end}:{y_max}")
    base = {"window_ms": [start, end], "tiles_sent": [{k: t[k] for k in ("tile", "asset", "sha256", "t_ms", "crop")}
                                                    for t, _ in tiles.values()], "call": item_id}
    if ans is None:
        last = next((e for e in reversed(log) if e.get("item_id") == item_id), {})
        truncated = "num_predict" in (last.get("error") or "")
        if truncated and len(group) > 1:  # recover by asking one restriction at a time; partial JSON is never used
            out: dict[str, dict[str, Any]] = {}
            for q in group:
                out.update(_verify_group(gw, log, cid, as_of, [q], ad, media, start, end, y_max, contexts, place_words))
            return out
        why = "model answer truncated at the output limit; partial JSON discarded" if truncated else "model unavailable or failed"
        return {q.req_id: {"status": "unresolved", "method": why, "grounding": base} for q in group}
    by_no = {r["no"]: r for r in (ans or {}).get("results", [])}
    res = {}
    for i, q in enumerate(group):
        r = by_no.get(i + 1)
        if ans is None:
            res[q.req_id] = {"status": "unresolved", "method": "model unavailable or failed", "grounding": base}
        elif r is None:
            res[q.req_id] = {"status": "unresolved", "method": "model gave no verdict for this restriction", "grounding": base}
        else:
            res[q.req_id] = _judge(gw, log, cid, q, r, tiles, sent, dict(base), ad, media, y_max, place_words, as_of)
    uses = sorted({v["method"] for v in res.values()})
    if ans is not None:
        tasks.note(log, item_id, "used" if any(v["status"] != "unresolved" for v in res.values()) else "kept unresolved",
                   "; ".join(uses)[:240])
    return res


def _crop_absence(req, ans, tiles, media, y_max) -> dict[str, Any] | None:
    """Absence under a crop, checked by OCR box position: the text the model identified as the forbidden element must
    sit wholly in the removed part, and none of it may appear in the kept part."""
    named = [t for e in ans["evidence"] for t in e["text_read"] if len(_norm(t)) >= 8]
    if not named:
        return None
    lines = [(ln, r) for r in media for ln in r.get("ocr", []) if ln.get("box")]
    hits = [(ln, r) for ln, r in lines if any(_norm(t) in _norm(ln["text"]) or _norm(ln["text"]) in _norm(t)
                                               for t in named if len(_norm(ln["text"])) >= 8)]
    if not hits:
        return None
    removed = all(ln["box"][1] + 1e-9 >= y_max for ln, _ in hits)
    kept_text = _norm(" ".join(ln["text"] for r in media for ln in assetmod.window_text(r, y_max=y_max)))
    leaked = [t for t in named if _norm(t) in kept_text]
    return {"forbidden_text": named[:3], "ocr_lines": [ln["text"][:80] for ln, _ in hits][:3],
            "ocr_top_y": [round(ln["box"][1], 3) for ln, _ in hits][:3], "y_max": y_max,
            "all_in_removed_part": removed, "found_in_kept_text": leaked}


def polarity(req) -> str:
    if CONDITIONAL.search(req.sentence):
        return "conditional"
    return "negative" if req.negated else "positive"


def required_tokens(sentence: str, place_words: set[str], cropped: bool) -> tuple[list[str], set[str]]:
    """Content words the evidence must account for, and the context words dropped from them."""
    ctx: set[str] = set()
    for m in CONTEXT_HEAD.finditer(sentence):
        ctx |= {w.lower() for w in re.findall(r"[A-Za-z]+", m.group(1))}
    words = []
    for w in content_words(sentence.replace("-", " ")):
        if w in ctx or w in TIMING or w in PROVENANCE or w in place_words or (cropped and w in CROP_BY_CONSTRUCTION):
            ctx.add(w)
            continue
        words.append(w)
    return words, ctx


def needs(element: str, sentence: str) -> str:
    """'printed' if the element names text, 'depicted' otherwise."""
    if TEXT_ANCHOR.search(element) or any(_norm(q) and _norm(q) in _norm(element) for q in quoted(sentence)):
        return "printed"
    first = re.findall(r"[A-Za-z]+", sentence)[:1]
    proper = [t for t in re.findall(r"\b[A-Z][a-z]+\b", element) if t not in first]
    return "printed" if proper else "depicted"


DEPICT_FIELDS, PRINT_FIELDS = {"scene", "objects", "people"}, {"text_visible", "ocr"}


def _evidence_record(gw, log, cid, cited, tiles, sent, textual_ocr: bool = True, limit: int = 2) -> dict[int, dict[str, Any]]:
    rec_by_tile: dict[int, dict[str, Any]] = {}
    for e in cited[:limit]:
        tile, rec = tiles[e["tile"]]
        img = _tile_image(rec, tile, sent)
        desc = describe_frame(gw, log, cid, tile, img) if img else None
        if tile.get("t_ms") is not None:
            ocr = [ln["text"] for ln in assetmod.window_text(rec, tile["t_ms"], tile["t_ms"])]
        elif tile.get("crop") and tile.get("part"):
            y0, y1 = tile["crop"][1] / rec["height"], tile["crop"][3] / rec["height"]
            ocr = [ln["text"] for ln in rec.get("ocr", []) if ln.get("box") and y0 <= ln["box"][1] < y1]
        else:
            ocr = [ln["text"] for ln in rec.get("ocr", [])]
        d = desc or {"scene": "", "objects": [], "people": [], "text_visible": []}
        rec_by_tile[e["tile"]] = {
            "scene": d["scene"],
            "objects": [o for o in d["objects"] if not TEXT_OBJECT.search(o)],
            "people": d["people"],
            # text the describer listed as objects counts as printed text, not as a depicted object
            "text_visible": d["text_visible"] + [o for o in d["objects"] if TEXT_OBJECT.search(o)],
            "ocr": ocr,
            "described": desc is not None,
        }
    return rec_by_tile


def _field_text(entry: dict[str, Any], field: str) -> str:
    v = entry.get(field)
    return " | ".join(v) if isinstance(v, list) else (v or "")


def _linked(element: str, quote: str, sentence: str) -> bool:
    """The quoted evidence must name at least one substantive word of the element (prefix match tolerates
    inflection: 'kids' does not match 'children', so such a pair stays unestablished rather than guessed)."""
    el = [w for w in content_words(element.replace("-", " ")) if w not in TIMING]
    q = {t for t in _norm(quote).split() if len(t) >= 3}
    return any(any(t[:5] == w[:5] for t in q) for w in el)


def establish(gw, log, cid, as_of, req, record: dict[int, dict[str, Any]], tokens: list[str]) -> dict[str, Any]:
    """Map each element of the restriction to typed, verbatim evidence; return the per-element audit."""
    packet = {"restriction": req.sentence, "words_that_need_evidence": tokens,
              "no_evidence_needed": "placement names, timing words, crop geometry, and caption or CTA served unchanged "
                                    "from the catalog",
              "evidence_record": {str(t): {k: v for k, v in e.items() if k != "described"} for t, e in record.items()}}
    ans = tasks.run_task(gw, "establish_elements", tasks.evidence_block(packet), log, cid, max_output_tokens=420,
                         item_id=f"establish:{req.req_id}:{'-'.join(map(str, record))}", as_of=as_of, system=ESTABLISH_SYSTEM)
    if ans is None:
        return {"ok": False, "why": "element audit unavailable or truncated", "elements": []}
    audit, problems = [], []
    covered: set[str] = set()
    tokset = {_stem(w) for w in tokens}
    for el in ans["elements"]:
        need = needs(el["element"], req.sentence)
        row = {**el, "needs": need, "verified": False}
        if _norm(el["element"]) in _norm(req.sentence) and not tokset & {_stem(t) for t in _norm(el["element"]).split()}:
            row.update(needs="context", verified=True, problem=None)  # placement, timing or render-geometry words only
            audit.append(row)
            continue
        if _norm(el["element"]) not in _norm(req.sentence):
            row["problem"] = "element is not words from the restriction"
        elif el["status"] == "not_established":
            row["problem"] = "not established by the requirement-free evidence"
        elif el["tile"] not in record:
            row["problem"] = "cites a tile outside the evidence record"
        elif (el["status"] == "depicted") != (el["field"] in DEPICT_FIELDS) or el["field"] == "none":
            row["problem"] = f"status {el['status']} does not match field {el['field']}"
        elif not _norm(el["quote"]) or _norm(el["quote"]) not in _norm(_field_text(record[el["tile"]], el["field"])):
            row["problem"] = f"quote not found in {el['field']} of tile {el['tile']}"
        elif not _linked(el["element"], el["quote"], req.sentence):
            row["problem"] = "the quoted evidence does not mention this element"
        elif need == "depicted" and el["status"] == "printed":
            row["problem"] = "printed claim: the words appear on the creative but the thing itself is not shown"
        else:
            row["verified"] = True
        if row["verified"]:
            covered |= {w for w in tokens if _stem(w) in {_stem(t) for t in _norm(el["element"]).split()}}
        else:
            problems.append(f"{el['element']!r}: {row['problem']}")
        audit.append(row)
    missing = [w for w in tokens if w not in covered]
    ok = bool(audit) and not problems and not missing
    why = "; ".join(problems[:3] + ([f"restriction words not established: {missing}"] if missing else []))
    return {"ok": ok, "why": why or "all elements established with typed evidence", "elements": audit,
            "required_tokens": tokens}


def _corroborate_violation(gw, log, cid, as_of, req, tiles, sent, rec_out, place_words, y_max) -> dict[str, Any]:
    """A model violation blocks only when the requirement-free record of every served tile in the window agrees:
    for a positive or conditional restriction a missing observation remains unresolved; for a negative one
    the forbidden element is established. Otherwise the pair stays unresolved (held), never failed on the model's word."""
    tokens, _ = required_tokens(req.sentence, place_words, bool(y_max))
    window = [{"tile": t} for t, (tile, _) in tiles.items() if tile.get("part") != "removed"]
    if not tokens or not window:
        return {"status": "unresolved", "method": "model violation not corroborated (nothing checkable)", "grounding": rec_out}
    record = _evidence_record(gw, log, cid, window, tiles, sent, limit=len(window))
    audit = establish(gw, log, cid, as_of, req, record, tokens)
    rec_out["violation_audit"] = {"tiles": sorted(record), "ok": audit["ok"], "why": audit.get("why"),
                                  "element_audit": audit.get("elements")}
    if not audit.get("elements"):
        return {"status": "unresolved", "method": "model violation not corroborated (element audit unavailable)",
                "grounding": rec_out}
    if polarity(req) == "negative" and audit["ok"]:
        return {"status": "failed", "method": "vision model violation corroborated by the requirement-free record of the "
                                              "served window", "grounding": rec_out}
    return {"status": "unresolved", "method": "model violation not established by the sampled record of the served "
                                              "window", "grounding": rec_out}


def _judge(gw, log, cid, req, ans, tiles, sent, rec_out, ad, media, y_max, place_words, as_of="") -> dict[str, Any]:
    cited = [e for e in ans["evidence"] if e["tile"] in tiles]
    bad = [e["tile"] for e in ans["evidence"] if e["tile"] not in tiles]
    rec_out.update(model_verdict=ans["verdict"], cited=[{**{k: tiles[e["tile"]][0][k] for k in ("tile", "asset", "sha256", "t_ms", "crop")},
                                                           "observation": e["observation"], "text_read": e["text_read"]} for e in cited],
                   invalid_tiles=bad, reason=ans["reason"])
    if ans["verdict"] == "uncertain":
        return {"status": "unresolved", "method": "model uncertain", "grounding": rec_out}
    if ans["verdict"] == "violated":
        return _corroborate_violation(gw, log, cid, as_of, req, tiles, sent, rec_out, place_words, y_max)
    if not cited or bad:
        return {"status": "unresolved", "method": "model claim not grounded in sent tiles", "grounding": rec_out}
    said = " ".join([ans["reason"]] + [e["observation"] for e in ans["evidence"]])
    if AUDIO_CLAIM.search(said):
        rec_out["audio_claim"] = AUDIO_CLAIM.search(said).group(0)
        return {"status": "unresolved", "method": "satisfied claim rests on whether audio exists, which frames cannot show",
                "grounding": rec_out}
    # Absence under a crop: verifiable from OCR box positions, so it is the one absence claim that can unlock.
    if req.negated:
        chk = _crop_absence(req, ans, tiles, media, y_max) if y_max else None
        rec_out["crop_absence"] = chk
        if chk and chk["all_in_removed_part"] and not chk["found_in_kept_text"]:
            return {"status": "satisfied", "method": "absence under the crop verified by OCR box positions", "grounding": rec_out}
        return {"status": "unresolved", "method": "satisfied claim of absence cannot be corroborated", "grounding": rec_out}
    kept = [e for e in cited if tiles[e["tile"]][0].get("part") != "removed"]
    if not kept:
        return {"status": "unresolved", "method": "satisfied claim relies on the cropped-away area", "grounding": rec_out}
    if len(kept) < len(cited):
        rec_out["ignored_removed_tiles"] = [e["tile"] for e in cited if e not in kept]
    cited = kept  # only the served part counts as evidence for a positive requirement
    tokens, ctx = required_tokens(req.sentence, place_words, bool(y_max))
    hit = contradiction(said, tokens)
    if hit:
        rec_out["self_contradiction"] = hit
        return {"status": "unresolved", "method": "satisfied verdict contradicted by the model's own observation",
                "grounding": rec_out}
    if polarity(req) == "conditional":
        return {"status": "unresolved", "method": "conditional restriction: the model may block but not unlock it",
                "grounding": rec_out}
    record = _evidence_record(gw, log, cid, cited, tiles, sent)
    phrases = quoted(req.sentence)
    printed_all = " ".join(_field_text(e, f) for e in record.values() for f in PRINT_FIELDS)
    phrase_ok = all(_norm(p) in _norm(printed_all) for p in phrases)
    audit = establish(gw, log, cid, as_of, req, record, tokens) if tokens else {"ok": False, "why": "no content to check",
                                                                               "elements": []}
    rec_out["corroboration"] = {"required_tokens": tokens, "context_words": sorted(ctx), "quoted_phrases": phrases,
                                "phrases_found_in_print": phrase_ok, "element_audit": audit["elements"],
                                "sources": ["describe_frame (full resolution, requirement-free): scene/objects/people "
                                            "= depicted, text_visible = printed", "tesseract OCR of the cited frame or "
                                            "crop region = printed"]}
    if not all(e["described"] for e in record.values()):
        return {"status": "unresolved", "method": "requirement-free description unavailable", "grounding": rec_out}
    if phrase_ok and audit["ok"]:
        kinds = sorted({e["needs"] for e in audit["elements"] if e["verified"]})
        return {"status": "satisfied", "method": f"vision model; every element established with typed evidence ({'+'.join(kinds)})",
                "grounding": rec_out}
    return {"status": "unresolved", "method": "satisfied claim not established: " + audit["why"][:200], "grounding": rec_out}


def _verify_copy(gw, log, cid, as_of, req, ad, media, start, end) -> dict[str, Any]:
    ocr = [ln["text"] for r in media for ln in assetmod.window_text(r, start, end)][:30]
    sources = {"ad_copy": ad.get("ad_copy") or "", "cta": ad.get("cta") or "", "ocr": " / ".join(ocr)}
    ans = tasks.run_task(gw, "verify_copy_requirement", tasks.evidence_block({"restriction": req.sentence, **sources}),
                         log, cid, max_output_tokens=250, item_id=f"verify:{req.req_id}:{ad.get('ad_id')}", as_of=as_of,
                         system=COPY_SYSTEM)
    g = {"model_verdict": ans and ans["verdict"], "quote": ans and ans["quote"], "reason": ans and ans["reason"]}
    if ans is None or ans["verdict"] == "uncertain":
        return {"status": "unresolved", "method": "model unavailable or uncertain", "grounding": g}
    if ans["verdict"] == "violated":
        return {"status": "unresolved", "method": "copy violation lacks independent corroboration", "grounding": g}
    q = _norm(ans["quote"])
    where = [k for k, v in sources.items() if q and q in _norm(v)]
    g["quote_found_in"] = where
    if len(q) >= 8 and where:
        tasks.note(log, f"verify:{req.req_id}:{ad.get('ad_id')}", "used", f"quote found in {where}")
        return {"status": "satisfied", "method": "text model, quote verified verbatim in " + "/".join(where), "grounding": g}
    tasks.note(log, f"verify:{req.req_id}:{ad.get('ad_id')}", "rejected", "quote not found in the ad copy, CTA or OCR")
    return {"status": "unresolved", "method": "quoted copy not found verbatim", "grounding": g}
