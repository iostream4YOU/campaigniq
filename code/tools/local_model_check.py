"""Smoke-test the local model before a run: server, identity, structured text, one image.

    python3 code/tools/local_model_check.py                                  # config/inference.local.json
    python3 code/tools/local_model_check.py --config code/config/inference.local-2b.json

Prints the model's digest and quantization, then one schema-constrained text call and one
vision call on a dataset image, with the server's own token counts, timings and memory.
Nothing leaves this machine: the provider refuses non-loopback endpoints and cloud tags.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import paths  # noqa: E402
from agent.inference import ImageInput, InferenceGateway, InferenceRequest, load_config  # noqa: E402

TEXT_SCHEMA = {
    "type": "object",
    "properties": {"rule": {"type": "string"}, "max_ads": {"type": ["integer", "null"]},
                   "exactly": {"type": "boolean"}},
    "required": ["rule", "max_ads", "exactly"], "additionalProperties": False,
}
VISION_SCHEMA = {
    "type": "object",
    "properties": {"text_visible": {"type": "array", "items": {"type": "string"}},
                   "product": {"type": "string"}, "cta_visible": {"type": ["boolean", "null"]}},
    "required": ["text_visible", "product", "cta_visible"], "additionalProperties": False,
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(paths.CODE_DIR / "config" / "inference.local.json"))
    ap.add_argument("--image", default="media/att/bring-your-phone-still-1448495016928983.jpg",
                    help="dataset-relative image path")
    ap.add_argument("--num-ctx", type=int, default=None, help="override num_ctx for both roles")
    a = ap.parse_args()
    cfg = load_config(a.config)
    if a.num_ctx:
        for role in ("text", "vision"):
            cfg[role]["params"] = {**cfg[role].get("params", {}), "num_ctx": a.num_ctx}
    gw = InferenceGateway(cfg, cache_dir=Path("/nonexistent-cache-disabled"))
    gw.use_cache = False
    print(json.dumps({"identity": gw.identity("text")}, indent=1))
    out = {}
    t0 = time.time()
    r = gw.complete("text", InferenceRequest(
        task="smoke_text", system="Answer with JSON matching the schema. Use only the sentence given.",
        prompt='Sentence: "Fund at most one ad in Seattle." State the rule, the maximum number of ads, '
               "and whether it requires exactly that many.",
        response_schema=TEXT_SCHEMA, max_output_tokens=120, case_id="smoke", as_of="smoke"))
    out["text"] = {"answer": r.data, "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                   "wall_s": round(time.time() - t0, 2), "attempts": r.meta.get("attempts")}
    t0 = time.time()
    img = paths.DATASET_DIR / a.image
    r = gw.complete("vision", InferenceRequest(
        task="smoke_vision", system="Answer with JSON matching the schema. Report only what is visible.",
        prompt="List the words printed in the image, name the product, and say whether a call-to-action button "
               "or phrase is visible.", images=[ImageInput(path=img, label=a.image)],
        response_schema=VISION_SCHEMA, max_output_tokens=200, case_id="smoke", as_of="smoke"))
    out["vision"] = {"answer": r.data, "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                     "wall_s": round(time.time() - t0, 2), "attempts": r.meta.get("attempts"),
                     "images_sent": r.meta.get("images_sent")}
    out["memory"] = gw.ledger.memory
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
