"""The default provider: no model at all.

Every call raises ``InferenceUnavailable`` so the caller falls back to its
deterministic path and records the step as deferred in the trace.
"""
from __future__ import annotations

from .base import InferenceRequest, InferenceResponse, InferenceUnavailable, ModelSpec


class NullProvider:
    name = "none"

    def complete(self, spec: ModelSpec, request: InferenceRequest) -> InferenceResponse:
        raise InferenceUnavailable(f"no {spec.role} model configured for task {request.task}")
