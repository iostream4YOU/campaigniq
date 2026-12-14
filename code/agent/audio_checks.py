"""Audio-dependent creative requirements, settled with local audio analysis (ffmpeg) and OCR, never from frames alone.

The asset cache (``agent/assets.py``) records, per video: whether an audio stream exists, its peak and mean level
(volumedetect) and its silent intervals (silencedetect at ``SILENCE_DB``). From those this module derives five
separate facts for the governing window:

* ``stream_present``: the file has an audio stream. This alone says nothing about sound.
* ``audible_in_window``: some part of the window is not covered by a silent interval (the file's peak is above
  the silence threshold).
* ``silent_in_window``: the window is wholly inside silent intervals (or there is no stream).
* ``spoken_content``: always ``unknown``. No speech recognition runs locally, so nothing is concluded about what
  is said.
* ``message_on_screen``: the ad's essential message (its first copy line, else its CTA) is readable in the OCR
  text of the window.

Verdicts:
* "Works without sound" (``sound_off_comprehension``) is satisfied only when the window is silent **and** the
  essential message is on screen. Audible sound leaves it unresolved even if the message is on screen, because the
  sound may carry part of it and no local tool can tell. It is never failed from these facts.
* "Use the silent cut" (``silent_cut``) fails on audible sound in the played window and passes on silence.
* Requirements about what is heard (voice-over, narration, music) are unresolved unless the window is silent:
  then a required voice or music is missing (failed) and a forbidden one is absent (satisfied).
"""
from __future__ import annotations

import re
from typing import Any

from . import assets as assetmod

QUESTION_WORDS = set("what when where which while would could should your you our they them with from that this "
                     "into look near".split())


def _covered(start: int, end: int | None, silent: list[list[int | None]], duration: int | None) -> bool:
    """True when [start, end] lies wholly inside the silent intervals."""
    end = end if end is not None else duration
    if end is None:
        return False
    pos = start
    for s, e in sorted((s, e if e is not None else 10 ** 12) for s, e in silent):
        if s > pos + 50:  # a gap of more than 50 ms is not silent
            return False
        pos = max(pos, e)
        if pos >= end - 50:
            return True
    return pos >= end - 50


def facts(recs: list[dict[str, Any]], start: int, end: int | None) -> dict[str, Any]:
    vids = [r for r in recs if r and r.get("kind") == "video"]
    out = {"window_ms": [start, end], "assets": []}
    for r in vids:
        a = r.get("audio") or {}
        stream = bool(r.get("has_audio_stream"))
        silent = (not stream) or (not a.get("audible")) or _covered(start, end, a.get("silent_intervals_ms") or [],
                                                                     r.get("duration_ms"))
        out["assets"].append({"asset": r["path"], "stream_present": stream, "max_volume_db": a.get("max_volume_db"),
                              "silent_intervals_ms": a.get("silent_intervals_ms"), "silent_in_window": silent,
                              "audible_in_window": not silent, "spoken_content": "unknown (no local speech recognition)"})
    out["video"] = bool(vids)
    out["silent_in_window"] = bool(vids) and all(x["silent_in_window"] for x in out["assets"])
    out["audible_in_window"] = any(x["audible_in_window"] for x in out["assets"])
    return out


def _prefix_hit(word: str, hay: set[str]) -> bool:
    return any(h[:5] == word[:5] and min(len(h), len(word)) >= 4 for h in hay)


def essential_message(ad: dict[str, Any]) -> tuple[str, list[str]]:
    copy = (ad.get("ad_copy") or "").strip()
    first = re.split(r"(?<=[.!?…])\s", copy)[0] if copy else ""
    words = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", first) if w.lower() not in QUESTION_WORDS]
    if words:
        return first, list(dict.fromkeys(words))
    cta = ad.get("cta") or ""
    return cta, [w.lower() for w in re.findall(r"[A-Za-z]{3,}", cta)]


def message_on_screen(recs: list[dict[str, Any]], ad: dict[str, Any], start: int, end: int | None) -> dict[str, Any]:
    line, words = essential_message(ad)
    lines = [ln["text"] for r in recs if r for ln in assetmod.window_text(r, start, end)]
    hay = {w.lower() for t in lines for w in re.findall(r"[A-Za-z]{4,}", t)}
    found = [w for w in words if _prefix_hit(w, hay)]
    return {"essential_message": line, "words": words, "found_in_ocr": found,
            "on_screen": bool(words) and len(found) * 2 >= len(words) and len(found) >= 2}


AUDIO_CONTENT = re.compile(r"\b(voice-?over|narrat\w*|music|jingle|soundtrack|spoken|audio track|sound effects?|"
                           r"dialogue|announcer|hear\w*)\b", re.I)


def sound_off(recs: list[dict[str, Any]], ad: dict[str, Any], start: int, end: int | None) -> dict[str, Any]:
    f = facts(recs, start, end)
    if not f["video"]:
        return {"status": "satisfied" if recs else "unresolved",
                "method": "still image: no sound to depend on" if recs else "no served media", "evidence": f}
    m = message_on_screen(recs, ad, start, end)
    ev = {**f, "message": m}
    if f["silent_in_window"] and m["on_screen"]:
        return {"status": "satisfied", "method": "audio silent in the played window (ffmpeg) and the essential message "
                                                 "is on screen (OCR)", "evidence": ev}
    if f["silent_in_window"]:
        return {"status": "unresolved", "method": "audio silent, but OCR does not show the essential message", "evidence": ev}
    return {"status": "unresolved", "method": "audible sound in the window; spoken content cannot be checked locally, so "
                                              "dependence on sound is not settled", "evidence": ev}


def silent_cut(recs: list[dict[str, Any]], start: int, end: int | None) -> dict[str, Any]:
    f = facts(recs, start, end)
    if not f["video"]:
        return {"status": "failed" if recs else "unresolved", "method": "media kind", "evidence": f}
    return {"status": "failed" if f["audible_in_window"] else "satisfied",
            "method": "ffmpeg volumedetect/silencedetect over the played window", "evidence": f}


def audio_content(req, recs: list[dict[str, Any]], start: int, end: int | None) -> dict[str, Any]:
    f = facts(recs, start, end)
    if not f["video"]:
        return {"status": "unresolved", "method": "no video to analyse for sound", "evidence": f}
    if f["silent_in_window"]:
        if req.negated:
            return {"status": "satisfied", "method": "window is silent (ffmpeg), so the forbidden sound is absent", "evidence": f}
        return {"status": "failed", "method": "window is silent (ffmpeg), so the required sound is missing", "evidence": f}
    return {"status": "unresolved", "method": "sound is audible but what it is (speech, music) cannot be identified "
                                              "locally", "evidence": f}
