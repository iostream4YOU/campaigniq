"""Offline provider for tests: answers come from a JSON fixture, never from a network call.

Config: ``{"text": {"provider": "agent.inference.fixture:FixtureProvider", "model": "fixture",
"params": {"fixture": "path.json"}}}``. The fixture maps a task name to the answer object
(or to ``{"by_case": {case_id: answer}, "default": answer}``). Token counts are the
gateway's estimates, so usage reports stay meaningful in tests.
"""
from __future__ import annotations

import json
from pathlib import Path

from .base import InferenceRequest, InferenceResponse, InferenceUnavailable, ModelSpec


class FixtureProvider:
    name = "fixture"
    real_inference = False  # test double: never counted as model inference in usage reports

    def complete(self, spec: ModelSpec, request: InferenceRequest) -> InferenceResponse:
        from .gateway import estimate_request
        path = spec.params.get("fixture")
        data = json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
        entry = data.get(request.task)
        if entry is None:
            raise InferenceUnavailable(f"fixture has no answer for {request.task}")
        if isinstance(entry, dict) and "by_case" in entry:
            entry = entry["by_case"].get(request.case_id, entry.get("default"))
        est = estimate_request(request)
        return InferenceResponse(text=json.dumps(entry), data=entry, input_tokens=est["input_tokens"],
                                 output_tokens=est["output_tokens"], provider="fixture", model=spec.model or "fixture")
