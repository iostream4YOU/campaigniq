"""Provider-independent inference interface.

The agent never imports a vendor SDK directly. It asks the gateway for a
``text`` or ``vision`` completion; the gateway routes the request to whatever
provider the configuration names for that role. A provider is any class with
a ``complete(spec, request) -> InferenceResponse`` method.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class ModelSpec:
    """One configured model role ("text" or "vision")."""

    role: str
    provider: str = "none"
    model: str | None = None
    # Name of the environment variable holding the key. Never a key itself.
    api_key_env: str | None = None
    base_url: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    input_usd_per_mtok: float | None = None
    output_usd_per_mtok: float | None = None
    cached_input_usd_per_mtok: float | None = None

    @property
    def enabled(self) -> bool:
        return self.provider not in ("none", "", None)


@dataclass
class ImageInput:
    path: Path
    media_type: str = "image/jpeg"
    label: str | None = None  # e.g. "ad_13 frame at 00:03.500"


@dataclass
class InferenceRequest:
    task: str  # stable task name, e.g. "interpret_ab_test"
    system: str
    prompt: str
    images: list[ImageInput] = field(default_factory=list)
    response_schema: dict[str, Any] | None = None  # JSON schema the answer must satisfy
    max_output_tokens: int = 2048
    case_id: str | None = None
    dedup_key: str | None = None  # same key = same question about the same evidence (e.g. one asset)
    as_of: str | None = None  # evidence cutoff of the case the request serves
    # "case": the answer depends on case evidence, so the cache key includes case_id and as_of.
    # "asset": the prompt carries only one asset's own content (no case evidence), so it may be shared.
    cache_scope: str = "case"
    prompt_version: str = "v1"


@dataclass
class InferenceResponse:
    text: str
    data: Any = None  # parsed JSON when a schema was requested
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    provider: str = ""
    model: str = ""
    from_cache: bool = False
    meta: dict[str, Any] = field(default_factory=dict)  # provider detail: identity, attempts, timings


class Provider(Protocol):
    name: str

    def complete(self, spec: ModelSpec, request: InferenceRequest) -> InferenceResponse: ...


class InferenceUnavailable(RuntimeError):
    """Raised when a role has no configured provider."""


class CredentialPolicyError(RuntimeError):
    """Raised when a configuration would reuse the coding tool's credentials."""
