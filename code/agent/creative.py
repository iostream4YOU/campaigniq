"""Deterministic creative evidence: media inventory, copy lines, video segments.

Nothing here interprets what an image or frame shows; that is the vision
model's job. These helpers locate the evidence the vision step would need
(media files, timestamped segments, frames) and pick candidate moments from
segment engagement numbers.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import paths

CREATIVE_CONDITION = re.compile(
    r"artwork|render|\bcut\b|opening|first second|\bshow\b|visible|presentation|photo|image|crop|frame|"
    r"selector|performer|talent|graphic|caption|headline|cue|cup|address|logo|screen",
    re.I,
)


def media_files(ad: dict) -> list[Path]:
    raw = (ad.get("media_path") or "").strip()
    if not raw:
        return []
    return [paths.DATASET_DIR / p.strip() for p in raw.splitlines() if p.strip()]


def media_kind(ad: dict) -> str:
    files = media_files(ad)
    if not files:
        return "text"
    if any(f.suffix.lower() == ".mp4" for f in files):
        return "video"
    return "carousel" if len(files) > 1 else "image"


def copy_lines(ad: dict) -> list[str]:
    text = ad.get("ad_copy") or ""
    lines = []
    for block in text.splitlines():
        lines += [s.strip() for s in re.split(r"(?<=[.?!])\s+", block) if s.strip()]
    return lines


def mmss(ms: int) -> str:
    s = ms / 1000.0
    whole = int(s)
    frac = s - whole
    base = f"{whole // 60:02d}:{whole % 60:02d}"
    return base if frac < 1e-6 else f"{base}.{int(round(frac * 1000)):03d}".rstrip("0")


def segment_summary(segments: list[dict]) -> dict[str, list[dict[str, Any]]]:
    by_delivery: dict[str, list[dict]] = defaultdict(list)
    for s in segments:
        start = s["playbacks_at_start"] or 0
        by_delivery[s["delivery_id"]].append({
            "segment_report_id": s["segment_report_id"],
            "window": f"{mmss(s['segment_start_ms'])}–{mmss(s['segment_end_ms'])}",
            "start_ms": s["segment_start_ms"], "end_ms": s["segment_end_ms"],
            "retention": round(s["playbacks_at_end"] / start, 4) if start else None,
            "drop": start - s["playbacks_at_end"],
            "cta_clicks": s["cta_clicks"],
            "cta_per_1k_playbacks": round(1000 * (s["cta_clicks"] or 0) / start, 2) if start else None,
            "playbacks_at_start": start,
        })
    return dict(by_delivery)


def best_cta_segment(summary: list[dict[str, Any]]) -> dict[str, Any] | None:
    rows = [s for s in summary if s["cta_per_1k_playbacks"] is not None]
    return max(rows, key=lambda s: (s["cta_per_1k_playbacks"], -s["start_ms"])) if rows else None


def extract_frame(video: Path, at_ms: int, out_dir: Path) -> Path | None:
    """Grab one JPEG frame with ffmpeg (used only when a vision model is configured)."""
    if not shutil.which("ffmpeg"):
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{video.stem}_{at_ms:06d}.jpg"
    if not out.exists():
        subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{at_ms / 1000:.3f}", "-i", str(video), "-frames:v", "1", "-q:v", "3", str(out)],
            check=False,
        )
    return out if out.exists() else None
