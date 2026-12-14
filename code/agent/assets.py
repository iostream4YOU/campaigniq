"""Asset-level creative evidence cache.

Each media file is analysed once with local tools and the result is cached by
``sha256(file bytes)`` plus a hash of the analysis configuration (sampling
plan and tool versions). The record holds only objective, case-independent
observations:

* size, kind, duration, frame rate;
* audio: stream presence, mean and peak level, silent intervals (ffmpeg);
* frames sampled on a fixed time grid, each with OCR lines (tesseract) and a
  difference hash; scene changes between consecutive samples;
* for stills, OCR lines with normalised boxes (so a crop such as "top 76% of
  the height" can be evaluated) and dominant colours with coarse names;
* the "-preview-<id>" relation between a served file and its master.

Case-specific reading (which window actually played, which requirement is
being checked, anything tied to the evidence cutoff) is never stored here;
``window_text`` and friends apply it at query time.

Model observations, when a vision model is configured, are cached separately
under the same asset key plus the model and prompt hash (see
``model_observation_key``), so each asset is described at most once.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import paths

FRAME_GRID_MS = [0, 250, 500, 750, 1000, 1500, 2000, 2500, 3000]
FRAME_STEP_AFTER_MS = 1000
OCR_MIN_CONF = 55
SILENCE_DB = -50.0
SCENE_CHANGE_BITS = 18
ASSET_DIR = paths.CACHE_DIR / "assets"


def _tool_versions() -> dict[str, str]:
    out = {}
    try:
        import cv2  # noqa: F401
        out["opencv"] = cv2.__version__
    except Exception:  # pragma: no cover - optional
        out["opencv"] = "missing"
    try:
        import pytesseract
        out["tesseract"] = str(pytesseract.get_tesseract_version())
    except Exception:
        out["tesseract"] = "missing"
    ff = shutil.which("ffmpeg")
    if ff:
        first = subprocess.run([ff, "-version"], capture_output=True, text=True).stdout.splitlines()[:1]
        out["ffmpeg"] = first[0].split(" Copyright")[0] if first else "unknown"
    else:
        out["ffmpeg"] = "missing"
    return out


@lru_cache(maxsize=1)
def analysis_config() -> dict[str, Any]:
    return {
        "schema": 1,
        "frame_grid_ms": FRAME_GRID_MS,
        "frame_step_after_ms": FRAME_STEP_AFTER_MS,
        "ocr": {"engine": "tesseract", "lang": "eng", "psm": 11, "upscale": 2, "min_conf": OCR_MIN_CONF},
        "audio": {"silence_db": SILENCE_DB, "min_silence_s": 0.5},
        "hash": "dhash-8x8",
        "tools": _tool_versions(),
    }


def config_hash() -> str:
    return hashlib.sha256(json.dumps(analysis_config(), sort_keys=True).encode()).hexdigest()[:12]


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(paths.DATASET_DIR.resolve()))
    except ValueError:
        return Path(path).name


# -- primitive analysers ----------------------------------------------------------
def _dhash(gray) -> str:
    import cv2
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return "".join("1" if b else "0" for b in bits)


def hamming(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b))


_COLOR_NAMES = [
    ("black", (20, 20, 20)), ("white", (240, 240, 240)), ("grey", (128, 128, 128)), ("silver", (192, 192, 192)),
    ("red", (200, 30, 30)), ("dark red", (120, 20, 30)), ("orange", (240, 140, 30)), ("brown", (110, 70, 40)),
    ("yellow", (240, 220, 40)), ("green", (40, 160, 60)), ("dark green", (20, 80, 40)), ("teal", (20, 140, 140)),
    ("blue", (40, 80, 200)), ("navy", (20, 30, 90)), ("purple", (120, 50, 170)), ("pink", (240, 140, 180)),
    ("beige", (225, 205, 170)),
]


def color_name(rgb: tuple[int, int, int]) -> str:
    return min(_COLOR_NAMES, key=lambda c: sum((a - b) ** 2 for a, b in zip(rgb, c[1])))[0]


def _dominant_colors(bgr, k: int = 5) -> list[dict[str, Any]]:
    import cv2
    import numpy as np
    small = cv2.resize(bgr, (64, 64), interpolation=cv2.INTER_AREA).reshape(-1, 3).astype("float32")
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    cv2.setRNGSeed(7)
    _, labels, centers = cv2.kmeans(small, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.flatten(), minlength=k)
    out = []
    for i in np.argsort(-counts):
        b, g, r = (int(x) for x in centers[i])
        out.append({"rgb": [r, g, b], "share": round(float(counts[i]) / len(labels), 3), "name": color_name((r, g, b))})
    return out


def _ocr(bgr) -> list[dict[str, Any]]:
    """OCR lines with normalised boxes [x, y, w, h] and mean confidence."""
    import cv2
    import pytesseract
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    up = cv2.resize(gray, (w * 2, h * 2), interpolation=cv2.INTER_CUBIC)
    lines: dict[tuple, dict[str, Any]] = {}
    for img in (up, 255 - up):  # light-on-dark and dark-on-light text
        data = pytesseract.image_to_data(img, lang="eng", config="--psm 11", output_type=pytesseract.Output.DICT)
        for i, word in enumerate(data["text"]):
            word = (word or "").strip()
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                conf = -1
            if conf < OCR_MIN_CONF or not re.search(r"[A-Za-z0-9]", word):
                continue
            x, y, bw, bh = (data[k][i] / 2 for k in ("left", "top", "width", "height"))
            key = (round(y / max(h, 1) * 40), data["block_num"][i], data["line_num"][i])
            ln = lines.setdefault(key, {"words": [], "conf": [], "box": [x, y, x + bw, y + bh]})
            if word.lower() in (wd.lower() for wd in ln["words"]):
                continue
            ln["words"].append(word)
            ln["conf"].append(conf)
            bx = ln["box"]
            ln["box"] = [min(bx[0], x), min(bx[1], y), max(bx[2], x + bw), max(bx[3], y + bh)]
    out = []
    for ln in sorted(lines.values(), key=lambda v: (v["box"][1], v["box"][0])):
        x0, y0, x1, y1 = ln["box"]
        out.append({"text": " ".join(ln["words"]), "conf": round(sum(ln["conf"]) / len(ln["conf"]), 1),
                    "box": [round(x0 / w, 3), round(y0 / h, 3), round((x1 - x0) / w, 3), round((y1 - y0) / h, 3)]})
    return out


def _ffprobe(path: Path) -> dict[str, Any]:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate",
                        "-of", "json", str(path)], capture_output=True, text=True)
    return json.loads(r.stdout or "{}")


def _audio(path: Path) -> dict[str, Any]:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af",
                        f"silencedetect=noise={SILENCE_DB}dB:d=0.5,volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True)
    err = r.stderr
    mean = re.search(r"mean_volume:\s*(-?[\d.]+|-inf) dB", err)
    peak = re.search(r"max_volume:\s*(-?[\d.]+|-inf) dB", err)
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", err)]
    silent = [[round(max(s, 0) * 1000), round(e * 1000) if i < len(ends) else None] for i, (s, e) in
              enumerate(zip(starts, ends + [None] * (len(starts) - len(ends))))]

    def num(m):
        if not m:
            return None
        return float("-inf") if m.group(1) == "-inf" else float(m.group(1))
    mean_v, peak_v = num(mean), num(peak)
    return {"mean_volume_db": None if mean_v is None or mean_v == float("-inf") else mean_v,
            "max_volume_db": None if peak_v is None or peak_v == float("-inf") else peak_v,
            "silent_intervals_ms": silent,
            "audible": peak_v is not None and peak_v != float("-inf") and peak_v > SILENCE_DB}


# -- per-asset analysis -------------------------------------------------------------
def analyse(path: Path) -> dict[str, Any]:
    import cv2
    path = Path(path)
    rec: dict[str, Any] = {"path": rel(path), "sha256": file_sha256(path), "bytes": path.stat().st_size,
                           "config_hash": config_hash()}
    m = re.search(r"-preview-(\d+)\.\w+$", path.name)
    rec["preview_of_asset_id"] = m.group(1) if m else None
    ids = re.findall(r"(\d{9,})", path.name)
    rec["asset_id"] = ids[0] if ids else None
    if path.suffix.lower() == ".mp4":
        probe = _ffprobe(path)
        streams = probe.get("streams", [])
        v = next((s for s in streams if s.get("codec_type") == "video"), {})
        num, den = (v.get("r_frame_rate") or "0/1").split("/")
        rec.update({"kind": "video", "width": v.get("width"), "height": v.get("height"),
                    "fps": round(float(num) / float(den or 1), 3) if float(den or 1) else None,
                    "duration_ms": round(float(probe.get("format", {}).get("duration", 0)) * 1000),
                    "has_audio_stream": any(s.get("codec_type") == "audio" for s in streams)})
        rec["audio"] = _audio(path) if rec["has_audio_stream"] else {"audible": False, "mean_volume_db": None,
                                                                      "max_volume_db": None, "silent_intervals_ms": []}
        times = [t for t in FRAME_GRID_MS if t < rec["duration_ms"]]
        t = FRAME_GRID_MS[-1] + FRAME_STEP_AFTER_MS
        while t < rec["duration_ms"]:
            times.append(t)
            t += FRAME_STEP_AFTER_MS
        cap = cv2.VideoCapture(str(path))
        frames, prev = [], None
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, t)
            ok, frame = cap.read()
            if not ok:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            dh = _dhash(gray)
            fr = {"t_ms": t, "dhash": dh, "ocr": _ocr(frame),
                  "colors": _dominant_colors(frame, 3)}
            fr["scene_change"] = prev is not None and hamming(prev, dh) >= SCENE_CHANGE_BITS
            prev = dh
            frames.append(fr)
        cap.release()
        rec["frames"] = frames
    else:
        img = cv2.imread(str(path))
        h, w = img.shape[:2]
        rec.update({"kind": "image", "width": w, "height": h, "duration_ms": None, "has_audio_stream": False,
                    "dhash": _dhash(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)), "ocr": _ocr(img),
                    "colors": _dominant_colors(img)})
    return rec


def _cache_path(sha: str) -> Path:
    return ASSET_DIR / f"{sha[:16]}-{config_hash()}.json"


@dataclass
class AssetStore:
    """Read-through cache of asset records keyed by content hash + config."""

    def __post_init__(self) -> None:
        self._mem: dict[str, dict[str, Any]] = {}
        self.hits = 0
        self.misses = 0

    def get(self, media_rel: str, compute: bool = True) -> dict[str, Any] | None:
        if media_rel in self._mem:
            return self._mem[media_rel]
        path = paths.DATASET_DIR / media_rel
        if not path.exists():
            return None
        sha = file_sha256(path)
        cp = _cache_path(sha)
        if cp.exists():
            rec = json.loads(cp.read_text(encoding="utf-8"))
            self.hits += 1
        elif compute:
            rec = analyse(path)
            ASSET_DIR.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps(rec, sort_keys=True), encoding="utf-8")
            self.misses += 1
        else:
            return None
        self._mem[media_rel] = rec
        return rec


# -- case-time queries (no case data is stored in the asset record) -----------------
def window_text(rec: dict[str, Any], start_ms: int = 0, end_ms: int | None = None,
                y_max: float | None = None) -> list[dict[str, Any]]:
    """OCR lines visible in [start_ms, end_ms] (videos) or above ``y_max`` (stills)."""
    out = []
    if rec["kind"] == "video":
        for fr in rec.get("frames", []):
            if fr["t_ms"] < start_ms or (end_ms is not None and fr["t_ms"] > end_ms):
                continue
            for ln in fr["ocr"]:
                out.append({**ln, "t_ms": fr["t_ms"]})
    else:
        for ln in rec.get("ocr", []):
            if y_max is not None and ln["box"][1] + ln["box"][3] > y_max + 1e-9:
                continue
            out.append(ln)
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def find_phrase(lines: list[dict[str, Any]], phrase: str) -> dict[str, Any] | None:
    """Exact (normalised) phrase match against OCR lines, also across adjacent words of one frame."""
    target = _norm(phrase)
    if not target:
        return None
    by_frame: dict[Any, list[str]] = {}
    for ln in lines:
        if target in _norm(ln["text"]):
            return ln
        by_frame.setdefault(ln.get("t_ms"), []).append(ln["text"])
    for t, texts in by_frame.items():
        if target in _norm(" ".join(texts)):
            return {"text": " / ".join(texts), "t_ms": t, "conf": None, "box": None}
    return None


def model_observation_key(rec: dict[str, Any], model: str, prompt_hash: str) -> str:
    return f"{rec['sha256'][:16]}-{rec['config_hash']}-{hashlib.sha256((model + prompt_hash).encode()).hexdigest()[:12]}"


def warm_all(workers: int = 4) -> dict[str, int]:
    """Analyse every media file referenced by the ads table (used by the CLI)."""
    from concurrent.futures import ProcessPoolExecutor
    files = sorted(p for p in (paths.DATASET_DIR / "media").rglob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".mp4"))
    todo = [p for p in files if not _cache_path(file_sha256(p)).exists()]
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for p, rec in zip(todo, ex.map(analyse, todo)):
            _cache_path(rec["sha256"]).write_text(json.dumps(rec, sort_keys=True), encoding="utf-8")
    return {"files": len(files), "analysed": len(todo), "cached": len(files) - len(todo)}


if __name__ == "__main__":
    import time
    t0 = time.time()
    print(json.dumps({**warm_all(), "seconds": round(time.time() - t0, 1), "config_hash": config_hash()}))


FRAME_DIR = paths.CACHE_DIR / "frames"


def frame_files(rec: dict[str, Any], start_ms: int = 0, end_ms: int | None = None, max_frames: int = 6) -> list[tuple[Path, int]]:
    """JPEG frames for model input, taken from the asset's sampled grid inside [start_ms, end_ms].

    Frames are written once per (asset hash, time) and reused; stills return the file itself.
    """
    src = paths.DATASET_DIR / rec["path"]
    if rec["kind"] != "video":
        return [(src, 0)]
    times = [f["t_ms"] for f in rec.get("frames", []) if f["t_ms"] >= start_ms and (end_ms is None or f["t_ms"] <= end_ms)]
    if not times:
        return []
    if len(times) > max_frames:
        # Evenly spaced in time (the sampled grid is denser near the opening), always keeping both ends.
        lo, hi = times[0], times[-1]
        targets = [lo + (hi - lo) * i / (max_frames - 1) for i in range(max_frames)]
        times = sorted({min(times, key=lambda t: (abs(t - g), t)) for g in targets})
    out = []
    FRAME_DIR.mkdir(parents=True, exist_ok=True)
    cap = None
    for t in times:
        fp = FRAME_DIR / f"{rec['sha256'][:16]}_{t:06d}.jpg"
        if not fp.exists():
            import cv2
            if cap is None:
                cap = cv2.VideoCapture(str(src))
            cap.set(cv2.CAP_PROP_POS_MSEC, t)
            ok, frame = cap.read()
            if not ok:
                continue
            cv2.imwrite(str(fp), frame)
        out.append((fp, t))
    if cap is not None:
        cap.release()
    return out


SHEET_DIR = paths.CACHE_DIR / "sheets"
SHEET_VERSION = "s1"


def _label_box(draw, x: int, y: int, text: str) -> None:
    w = 10 + 8 * len(text)
    draw.rectangle([x, y, x + w, y + 22], fill="black")
    draw.text((x + 5, y + 5), text, fill="yellow")


def evidence_images(rec: dict[str, Any], start_ms: int = 0, end_ms: int | None = None, max_tiles: int = 8,
                    tiles_per_sheet: int = 4, crop_y_max: float | None = None, first_tile: int = 1) -> list[dict[str, Any]]:
    """Model-ready images with provenance for every tile the model can cite.

    Video: frames inside [start_ms, end_ms] are tiled 2x2 into contact sheets, each tile stamped
    ``[n] 3.0s`` (n is the tile number, the time is measured from the start of the original video).
    A local model charges a near-fixed token count per image, so four frames per sheet cost about
    the same as one. Stills are sent whole; for a crop requirement the kept and removed parts are
    sent as separate tiles with their pixel boxes. Each returned item carries ``tiles`` mapping a
    tile number to asset path, content hash, timestamp and crop box, which is how a model citation
    is resolved back to the original asset.
    """
    from PIL import Image, ImageDraw
    SHEET_DIR.mkdir(parents=True, exist_ok=True)
    src = paths.DATASET_DIR / rec["path"]
    base = {"asset": rec["path"], "sha256": rec["sha256"]}
    out: list[dict[str, Any]] = []
    if rec["kind"] != "video":
        with Image.open(src) as im:
            w, h = im.size
            if crop_y_max:
                cut = round(h * crop_y_max)
                parts = [("kept", (0, 0, w, cut)), ("removed", (0, cut, w, h))]
                for i, (name, box) in enumerate(parts):
                    fp = SHEET_DIR / f"{rec['sha256'][:16]}_{SHEET_VERSION}_crop{int(crop_y_max * 1000)}_{name}.jpg"
                    if not fp.exists() and box[3] > box[1]:
                        im.convert("RGB").crop(box).save(fp, "JPEG", quality=92)
                    if fp.exists():
                        n = first_tile + i
                        out.append({"path": fp, "label": f"[{n}] {rec['path']} {name} by the crop, pixels {list(box)}",
                                    "tiles": [{**base, "tile": n, "t_ms": None, "crop": list(box), "part": name}]})
                return out
        return [{"path": src, "label": f"[{first_tile}] {rec['path']} (full still)",
                 "tiles": [{**base, "tile": first_tile, "t_ms": None, "crop": [0, 0, w, h]}]}]
    frames = frame_files(rec, start_ms, end_ms, max_frames=max_tiles)
    n = first_tile
    for k in range(0, len(frames), tiles_per_sheet):
        chunk = frames[k:k + tiles_per_sheet]
        key = "_".join(str(t) for _, t in chunk)
        fp = SHEET_DIR / f"{rec['sha256'][:16]}_{SHEET_VERSION}_{n}_{hashlib.sha1(key.encode()).hexdigest()[:10]}.jpg"
        tiles = [{**base, "tile": n + i, "t_ms": t, "crop": None} for i, (_, t) in enumerate(chunk)]
        if not fp.exists():
            ims = [Image.open(f).convert("RGB") for f, _ in chunk]
            w, h = ims[0].size
            tw = 512 if w >= h else 288
            th = round(h * tw / w)
            cols = 2 if len(ims) > 1 else 1
            rows = (len(ims) + cols - 1) // cols
            sheet = Image.new("RGB", (tw * cols, th * rows), "white")
            d = ImageDraw.Draw(sheet)
            for i, (im, tl) in enumerate(zip(ims, tiles)):
                x, y = (i % cols) * tw, (i // cols) * th
                sheet.paste(im.resize((tw, th)), (x, y))
                _label_box(d, x, y, f"[{tl['tile']}] {tl['t_ms'] / 1000:.1f}s")
            sheet.save(fp, "JPEG", quality=90)
        label = f"tiles {tiles[0]['tile']}-{tiles[-1]['tile']} of {rec['path']} at " + ", ".join(
            f"[{t['tile']}]={t['t_ms'] / 1000:.1f}s" for t in tiles)
        out.append({"path": fp, "label": label, "tiles": tiles})
        n += len(chunk)
    return out
