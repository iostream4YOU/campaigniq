"""Inference call sites, each with a JSON schema and a deterministic fallback.

Every task returns ``None`` when its role has no configured model; the planner
then keeps the deterministic result and the trace records the task as
deferred. Model answers are treated as proposals: the planner validates IDs
and numbers against the evidence before using them.
"""
from __future__ import annotations

import json
from typing import Any

from .inference import ImageInput, InferenceGateway, InferenceRequest, InferenceUnavailable

SYSTEM = (
    "You assist a marketing agency's budget review. Use only the evidence supplied in the prompt. "
    "Never invent record IDs, numbers or dates. Answer with JSON that matches the schema."
)

SCHEMAS: dict[str, dict[str, Any]] = {
    "interpret_question": {
        "type": "object",
        "properties": {
            "exclude_scope_ids": {"type": "array", "items": {"type": "string"}},
            "exclude_ad_ids": {"type": "array", "items": {"type": "string"}},
            "required_ad_ids": {"type": "array", "items": {"type": "string"}},
            "notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["exclude_scope_ids", "exclude_ad_ids", "required_ad_ids", "notes"],
        "additionalProperties": False,
    },
    "interpret_ab_test": {
        "type": "object",
        "properties": {
            "excluded_delivery_ids": {"type": "array", "items": {"type": "string"}},
            "varied": {"type": "array", "items": {"type": "string"}},
            "held_fixed": {"type": "array", "items": {"type": "string"}},
            "isolates_single_element": {"type": "boolean"},
            "finding": {"type": "string"},
        },
        "required": ["excluded_delivery_ids", "varied", "held_fixed", "isolates_single_element", "finding"],
        "additionalProperties": False,
    },
    "check_creative_condition": {
        "type": "object",
        "properties": {
            "satisfies": {"type": ["boolean", "null"]},
            "reference": {"type": "string"},
            "evidence": {"type": "string"},
        },
        "required": ["satisfies", "reference", "evidence"],
        "additionalProperties": False,
    },
    "design_test": {
        "type": "object",
        "properties": {
            "arms": {"type": "array", "items": {"type": "string"}},
            "varied": {"type": "array", "items": {"type": "string"}},
            "held_fixed": {"type": "array", "items": {"type": "string"}},
            "decision_rule": {"type": "string"},
            "creative_element": {"type": "string"},
            "reference": {"type": "string"},
        },
        "required": ["arms", "varied", "held_fixed", "decision_rule", "creative_element", "reference"],
        "additionalProperties": False,
    },
    "check_requirements": {
        "type": "object",
        "properties": {
            "results": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "req_id": {"type": "string"},
                    "satisfies": {"type": ["boolean", "null"]},
                    "reference": {"type": "string"},
                    "evidence": {"type": "string"},
                },
                "required": ["req_id", "satisfies", "reference", "evidence"],
                "additionalProperties": False,
            }},
        },
        "required": ["results"],
        "additionalProperties": False,
    },
    "describe_asset": {
        "type": "object",
        "properties": {
            "observations": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "where": {"type": "string"},
                    "what": {"type": "string"},
                    "text_visible": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["where", "what", "text_visible"],
                "additionalProperties": False,
            }},
            "products": {"type": "array", "items": {"type": "string"}},
            "people": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["observations", "products", "people"],
        "additionalProperties": False,
    },
    "name_visual_change": {
        "type": "object",
        "properties": {
            "changes": {"type": "array", "items": {"type": "string"}},
            "single_element": {"type": "boolean"},
        },
        "required": ["changes", "single_element"],
        "additionalProperties": False,
    },
    "write_creative_recommendation": {
        "type": "object",
        "properties": {
            "element": {"type": "string"},
            "reference": {"type": "string"},
            "proposed_change": {"type": "string"},
            "source_id": {"type": "string"},
        },
        "required": ["element", "reference", "proposed_change", "source_id"],
        "additionalProperties": False,
    },
    "assess_peer_creative": {
        "type": "object",
        "properties": {
            "idea": {"type": "string"},
            "detail": {"type": "string"},
            "comparable": {"type": ["boolean", "null"]},
            "why": {"type": "string"},
        },
        "required": ["idea", "detail", "comparable", "why"],
        "additionalProperties": False,
    },
    "check_measurement_definition": {
        "type": "object",
        "properties": {"consistent": {"type": ["boolean", "null"]}, "note": {"type": "string"}},
        "required": ["consistent", "note"],
        "additionalProperties": False,
    },
    "write_rationale": {
        "type": "object",
        "properties": {"rationale": {"type": "string"}},
        "required": ["rationale"],
        "additionalProperties": False,
    },
}

ROLE = {
    "interpret_question": "text",
    "interpret_ab_test": "text",
    "check_creative_condition": "vision",
    "check_requirements": "text",          # text check over cached asset observations + OCR
    "describe_asset": "vision",            # once per asset (content hash), reused across cases
    "name_visual_change": "vision",
    "write_creative_recommendation": "text",
    "assess_peer_creative": "vision",
    "check_measurement_definition": "text",
    "design_test": "text",
    "write_rationale": "text",
}
SCHEMAS["check_creative_condition"] = SCHEMAS["check_requirements"]

# Bumped whenever a task's prompt or schema changes, so cached answers are never reused across versions.
PROMPT_VERSION: dict[str, str] = {}


def register(task: str, schema: dict[str, Any], role: str, version: str) -> None:
    SCHEMAS[task] = schema
    ROLE[task] = role
    PROMPT_VERSION[task] = version


def bounded(schema: Any, text_max: int = 240, list_max: int = 8) -> Any:
    """Copy of a JSON schema with every string and list length-capped, so constrained decoding cannot run away."""
    if isinstance(schema, dict):
        out = {k: bounded(v, text_max, list_max) for k, v in schema.items()}
        t = out.get("type")
        types = t if isinstance(t, list) else [t]
        if "string" in types and "enum" not in out:
            out.setdefault("maxLength", text_max)
        if "array" in types:
            out.setdefault("maxItems", list_max)
        return out
    if isinstance(schema, list):
        return [bounded(x, text_max, list_max) for x in schema]
    return schema


TRUNCATION_RETRY_CAP = 1200  # output-token ceiling for the single truncation retry (input + output stay within num_ctx)


def run_task(gw: InferenceGateway, task: str, prompt: str, trace: list[dict], case_id: str,
             images: list[ImageInput] | None = None, max_output_tokens: int = 1500, dedup_key: str | None = None,
             item_id: str | None = None, role: str | None = None, as_of: str | None = None,
             cache_scope: str = "case", system: str | None = None, retry_truncated: bool = True) -> Any | None:
    """Run one typed model task. Returns the schema-valid answer, or ``None`` (deferred or failed).

    The answer is a proposal: callers validate IDs, quotes, tiles and numbers against the evidence
    before anything reaches the plan, and record the outcome with ``note``.
    """
    role = role or ROLE[task]
    req = InferenceRequest(task=task, system=system or SYSTEM, prompt=prompt, images=images or [],
                           response_schema=bounded(SCHEMAS[task]), max_output_tokens=max_output_tokens, case_id=case_id,
                           dedup_key=dedup_key, as_of=as_of, cache_scope=cache_scope,
                           prompt_version=PROMPT_VERSION.get(task, "v1"))
    try:
        resp = gw.complete(role, req)
    except InferenceUnavailable as e:
        failed = bool(getattr(e, "attempts", None))
        trace.append({"task": task, "role": role, "status": "model_failed" if failed else ("deferred_policy" if "time budget" in str(e) else "deferred_no_model"),
                      "item_id": item_id, "images": len(req.images), "error": str(e)[:200],
                      "input_tokens": getattr(e, "input_tokens", 0), "output_tokens": getattr(e, "output_tokens", 0)})
        if retry_truncated and failed and "num_predict" in str(e) and max_output_tokens < TRUNCATION_RETRY_CAP:
            # Detected truncation: the partial JSON is discarded and the same question is asked once more with a
            # doubled output cap. Answers that were not cut off keep their original cache key.
            trace[-1]["recovery"] = "retried once with a doubled output cap"
            return run_task(gw, task, prompt, trace, case_id, images, min(2 * max_output_tokens, TRUNCATION_RETRY_CAP),
                            dedup_key, item_id, role, as_of, cache_scope, system, retry_truncated=False)
        return None
    data = resp.data
    if data is None:
        try:
            data = json.loads(resp.text)
        except (TypeError, ValueError):
            trace.append({"task": task, "role": role, "status": "invalid_json", "model": resp.model, "item_id": item_id})
            return None
    trace.append({"task": task, "role": role, "status": "ok", "model": resp.model, "from_cache": resp.from_cache,
                  "input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens, "item_id": item_id,
                  "images": [i.label for i in req.images], "answer": data,
                  "wall_s": round(sum(a.get("wall_s", 0) for a in resp.meta.get("attempts", [])), 2)})
    return data


def note(trace: list[dict], item_id: str | None, use: str, why: str = "") -> None:
    """Record what the planner did with the latest answer for ``item_id``: used, partly used or rejected."""
    for t in reversed(trace):
        if t.get("item_id") == item_id and t.get("status") == "ok":
            t["use"] = use
            if why:
                t["use_reason"] = why
            return


def evidence_block(payload: dict[str, Any]) -> str:
    """Compact, stable JSON for prompts (sorted keys keep cache keys stable)."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
