"""Configuration, routing, caching and usage accounting for model calls.

Configuration is a JSON file with one entry per role::

    {
      "text":   {"provider": "none"},
      "vision": {"provider": "none"},
      "cache": true
    }

``provider`` is ``"none"`` or an import path ``"package.module:ClassName"``
for an adapter class that implements ``Provider``. Credentials are read only
from the environment variable named by ``api_key_env``; the gateway refuses
configurations that point at the coding tool's own endpoint or credentials.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
from datetime import datetime
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .. import paths
from .base import (
    CredentialPolicyError,
    InferenceRequest,
    InferenceResponse,
    InferenceUnavailable,
    ModelSpec,
    Provider,
)
from .null import NullProvider

# Environment owned by the coding harness (Claude Code). The runtime agent must
# not borrow its endpoint or tokens.
_FORBIDDEN_ENV_NAMES = {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"}
_FORBIDDEN_ENV_PREFIXES = ("CLAUDE_", "CLAUDECODE")

ROLES = ("text", "vision")


def check_credential_policy(spec: ModelSpec) -> None:
    if not spec.enabled:
        return
    env = spec.api_key_env
    if env and (env in _FORBIDDEN_ENV_NAMES or env.startswith(_FORBIDDEN_ENV_PREFIXES)):
        raise CredentialPolicyError(
            f"{spec.role}: api_key_env {env!r} belongs to the coding harness; configure a runtime key instead")
    harness_url = os.environ.get("ANTHROPIC_BASE_URL")
    if spec.base_url and harness_url and spec.base_url.rstrip("/") == harness_url.rstrip("/"):
        raise CredentialPolicyError(f"{spec.role}: base_url is the coding harness endpoint; set an explicit runtime endpoint")


def read_api_key(spec: ModelSpec) -> str | None:
    """The only sanctioned way for an adapter to obtain a credential."""
    check_credential_policy(spec)
    if not spec.api_key_env:
        return None
    return os.environ.get(spec.api_key_env)


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    path = path or os.environ.get("ORCHESTRATE_INFERENCE_CONFIG")
    if not path:
        return {"text": {"provider": "none"}, "vision": {"provider": "none"}, "cache": True}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _spec(role: str, cfg: dict[str, Any]) -> ModelSpec:
    known = {k: v for k, v in cfg.items() if k in ModelSpec.__dataclass_fields__ and k != "role"}
    return ModelSpec(role=role, **known)


def _load_provider(spec: ModelSpec) -> Provider:
    if not spec.enabled:
        return NullProvider()
    if ":" not in spec.provider:
        raise ValueError(f"{spec.role}: provider must be 'none' or 'module:Class', got {spec.provider!r}")
    mod_name, cls_name = spec.provider.split(":", 1)
    cls = getattr(importlib.import_module(mod_name), cls_name)
    return cls()


@dataclass
class UsageRow:
    role: str
    provider: str
    model: str
    real_inference: bool = True  # False for test doubles such as the fixture provider
    calls: int = 0  # requests that reached the model in this run (successful or not)
    succeeded: int = 0
    failed: int = 0  # reachable model, no valid answer within the retry budget
    attempts: int = 0  # HTTP round trips including retries
    retries: int = 0
    cache_hits: int = 0
    input_tokens: int = 0  # server-reported prompt_eval_count, failed attempts included
    output_tokens: int = 0  # server-reported eval_count, failed attempts included
    cached_input_tokens: int = 0
    images: int = 0
    wall_seconds: float = 0.0
    load_seconds: float = 0.0
    prompt_eval_seconds: float = 0.0
    eval_seconds: float = 0.0
    max_wall_seconds: float = 0.0
    cost_usd: float | None = 0.0
    identity: dict[str, Any] = field(default_factory=dict)
    # Answers served from the persistent cache (a resumed or repeated run): their original token counts,
    # reported separately so a resumed run neither hides nor double-counts the work.
    cache_hit_input_tokens: int = 0
    cache_hit_output_tokens: int = 0


@dataclass
class UsageLedger:
    rows: dict[str, UsageRow] = field(default_factory=dict)
    deferred: dict[str, int] = field(default_factory=dict)  # task -> calls skipped (no model)
    requests: int = 0

    by_task: dict[str, dict[str, Any]] = field(default_factory=dict)
    memory: dict[str, Any] = field(default_factory=dict)
    resumed: dict[str, float] = field(default_factory=dict)  # usage recorded by earlier processes of a resumed run

    def _row(self, spec: ModelSpec, real: bool) -> UsageRow:
        key = f"{spec.role}|{spec.provider}|{spec.model}"
        return self.rows.setdefault(key, UsageRow(spec.role, spec.provider, spec.model or "", real_inference=real))

    def _task(self, task: str, role: str) -> dict[str, Any]:
        return self.by_task.setdefault(task, {"role": role, "calls": 0, "succeeded": 0, "failed": 0, "cache_hits": 0,
                                              "input_tokens": 0, "output_tokens": 0, "wall_seconds": 0.0, "images": 0})

    def _attempts(self, row: UsageRow, t: dict[str, Any], attempts: list[dict[str, Any]]) -> None:
        row.attempts += len(attempts)
        row.retries += max(len(attempts) - 1, 0)
        for a in attempts:
            row.wall_seconds += a.get("wall_s", 0.0)
            row.load_seconds += a.get("load_s", 0.0)
            row.prompt_eval_seconds += a.get("prompt_eval_s", 0.0)
            row.eval_seconds += a.get("eval_s", 0.0)
            t["wall_seconds"] += a.get("wall_s", 0.0)
        row.max_wall_seconds = max(row.max_wall_seconds, sum(a.get("wall_s", 0.0) for a in attempts))

    def record(self, spec: ModelSpec, resp: InferenceResponse, req: InferenceRequest | None = None,
               real: bool = True, identity: dict[str, Any] | None = None) -> None:
        row = self._row(spec, real)
        if identity:
            row.identity = identity
        t = self._task(req.task if req else "?", spec.role)
        if resp.from_cache:
            row.cache_hits += 1
            t["cache_hits"] += 1
            row.cache_hit_input_tokens += resp.input_tokens
            row.cache_hit_output_tokens += resp.output_tokens
            return  # no new model work in this process
        row.calls += 1
        row.succeeded += 1
        t["calls"] += 1
        t["succeeded"] += 1
        n_img = len(req.images) if req else 0
        row.images += n_img
        t["images"] += n_img
        self._attempts(row, t, resp.meta.get("attempts", []))
        row.input_tokens += resp.input_tokens
        row.output_tokens += resp.output_tokens
        t["input_tokens"] += resp.input_tokens
        t["output_tokens"] += resp.output_tokens
        row.cached_input_tokens += resp.cached_input_tokens
        self._cost(spec, row, resp.input_tokens, resp.output_tokens, resp.cached_input_tokens)

    def record_failure(self, spec: ModelSpec, req: InferenceRequest, err: Exception, real: bool = True) -> None:
        row = self._row(spec, real)
        t = self._task(req.task, spec.role)
        row.calls += 1
        row.failed += 1
        t["calls"] += 1
        t["failed"] += 1
        tin, tout = getattr(err, "input_tokens", 0), getattr(err, "output_tokens", 0)
        row.input_tokens += tin
        row.output_tokens += tout
        t["input_tokens"] += tin
        t["output_tokens"] += tout
        self._attempts(row, t, getattr(err, "attempts", []))
        self._cost(spec, row, tin, tout, 0)

    def _cost(self, spec: ModelSpec, row: UsageRow, tin: int, tout: int, tcached: int) -> None:
        if spec.input_usd_per_mtok is None or spec.output_usd_per_mtok is None or row.cost_usd is None:
            row.cost_usd = None
            return
        cached_rate = spec.cached_input_usd_per_mtok if spec.cached_input_usd_per_mtok is not None else spec.input_usd_per_mtok
        row.cost_usd += (max(tin - tcached, 0) * spec.input_usd_per_mtok + tcached * cached_rate
                         + tout * spec.output_usd_per_mtok) / 1e6

    deferred_detail: dict[str, dict[str, Any]] = field(default_factory=dict)
    _keys: dict[str, set] = field(default_factory=dict)

    def defer(self, task: str, req: InferenceRequest | None = None, role: str = "") -> None:
        self.deferred[task] = self.deferred.get(task, 0) + 1
        if req is None:
            return
        est = estimate_request(req)
        d = self.deferred_detail.setdefault(task, {"role": role, "calls": 0, "unique_requests": 0, "images": 0,
                                                    "input_tokens_est": 0, "image_tokens_est": 0, "output_tokens_est": 0,
                                                    "unique_input_tokens_est": 0, "unique_output_tokens_est": 0})
        d["calls"] += 1
        d["images"] += len(req.images)
        d["input_tokens_est"] += est["input_tokens"]
        d["image_tokens_est"] += est["image_tokens"]
        d["output_tokens_est"] += est["output_tokens"]
        keys = self._keys.setdefault(task, set())
        if est["dedup_key"] not in keys:
            keys.add(est["dedup_key"])
            d["unique_requests"] += 1
            d["unique_input_tokens_est"] += est["input_tokens"]
            d["unique_output_tokens_est"] += est["output_tokens"]

    def to_dict(self) -> dict[str, Any]:
        return {"requests": self.requests, "rows": [asdict(r) for r in self.rows.values()], "deferred": self.deferred,
                "deferred_detail": self.deferred_detail, "by_task": self.by_task, "memory": self.memory,
                "resumed": self.resumed}


TYPICAL_OUTPUT_TOKENS = {
    "check_creative_condition": 250, "check_copy_condition": 200, "interpret_question": 300, "interpret_ab_test": 400,
    "design_test": 400, "write_creative_recommendation": 300, "assess_peer_creative": 300, "name_visual_change": 200,
    "check_measurement_definition": 150, "describe_asset": 600, "write_rationale": 300,
}


def _image_tokens(path: Path) -> int:
    """Approximate vision tokens: (w*h)/750 after fitting the long edge to 1568 px and the area to 1.15 MP.

    This follows the published Claude approximation; other providers count differently, so treat it as an
    order-of-magnitude figure for comparison.
    """
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
    except Exception:
        w, h = 1092, 1092
    scale = min(1.0, 1568 / max(w, h), (1_150_000 / max(w * h, 1)) ** 0.5)
    return max(1, int((w * scale) * (h * scale) / 750))


def estimate_request(req: InferenceRequest) -> dict[str, Any]:
    text = (req.system or "") + (req.prompt or "") + json.dumps(req.response_schema or {}, sort_keys=True)
    text_tokens = int(len(text) / 3.6) + 16
    image_tokens = sum(_image_tokens(Path(i.path)) for i in req.images)
    h = hashlib.sha256(json.dumps({"task": req.task, "system": req.system, "prompt": req.prompt,
                                   "schema": req.response_schema}, sort_keys=True).encode())
    for img in req.images:
        h.update(str(img.path).encode() + (img.label or "").encode())
    return {"input_tokens": text_tokens + image_tokens, "image_tokens": image_tokens,
            "output_tokens": min(req.max_output_tokens, TYPICAL_OUTPUT_TOKENS.get(req.task, 300)),
            "dedup_key": req.dedup_key or h.hexdigest()}


class InferenceGateway:
    def __init__(self, config: dict[str, Any] | None = None, cache_dir: Path | None = None):
        self.config = config or load_config()
        self.specs = {role: _spec(role, self.config.get(role, {"provider": "none"})) for role in ROLES}
        for spec in self.specs.values():
            check_credential_policy(spec)
        self.providers = {role: _load_provider(spec) for role, spec in self.specs.items()}
        self.use_cache = bool(self.config.get("cache", True))
        self.cache_dir = Path(cache_dir or paths.CACHE_DIR / "inference")
        self.ledger = UsageLedger()

    def enabled(self, role: str) -> bool:
        return self.specs[role].enabled

    def describe(self) -> dict[str, Any]:
        return {role: {"provider": s.provider, "model": s.model} for role, s in self.specs.items()}

    def identity(self, role: str) -> dict[str, Any]:
        prov = self.providers[role]
        if hasattr(prov, "identity") and self.specs[role].enabled:
            try:
                return prov.identity(self.specs[role])
            except InferenceUnavailable:
                return {}
        return {}

    def _cache_key(self, spec: ModelSpec, req: InferenceRequest) -> str:
        """Model identity + digest + prompt version + asset hashes + evidence identity (+ case and cutoff)."""
        ident = self.identity(spec.role)
        h = hashlib.sha256()
        payload = {
            "provider": spec.provider, "model": spec.model, "digest": ident.get("digest"), "params": spec.params,
            "prompt_version": req.prompt_version, "task": req.task, "system": req.system, "prompt": req.prompt,
            "schema": req.response_schema, "max_output_tokens": req.max_output_tokens,
            "image_labels": [i.label for i in req.images],
            # Case-scoped answers never leak across cases or cutoffs; asset-scoped ones carry no case evidence.
            "scope": [req.case_id, req.as_of] if req.cache_scope != "asset" else ["asset"],
        }
        h.update(json.dumps(payload, sort_keys=True).encode())
        for img in req.images:
            h.update(hashlib.sha256(Path(img.path).read_bytes()).digest())
        return h.hexdigest()

    def _sample_memory(self) -> None:
        try:
            import psutil
        except ImportError:
            return
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        rss = 0
        for pr in psutil.process_iter(["name", "memory_info"]):
            try:
                if any(k in (pr.info["name"] or "").lower() for k in ("ollama", "llama-server")):
                    rss += pr.info["memory_info"].rss
            except (psutil.Error, TypeError, AttributeError):
                continue
        m = self.ledger.memory
        m["samples"] = m.get("samples", 0) + 1
        m["total_gb"] = round(vm.total / 2**30, 2)
        m["min_available_gb"] = round(min(m.get("min_available_gb", 1e9), vm.available / 2**30), 2)
        m["max_used_pct"] = max(m.get("max_used_pct", 0.0), vm.percent)
        m["max_swap_used_gb"] = round(max(m.get("max_swap_used_gb", 0.0), sw.used / 2**30), 2)
        m["max_ollama_rss_gb"] = round(max(m.get("max_ollama_rss_gb", 0.0), rss / 2**30), 2)

    def complete(self, role: str, req: InferenceRequest) -> InferenceResponse:
        """Run a request on the model configured for ``role``.

        Raises ``InferenceUnavailable`` when the role has no provider or the model produced no valid
        answer; callers must then use their deterministic fallback.
        """
        spec = self.specs[role]
        prov = self.providers[role]
        real = bool(getattr(prov, "real_inference", False))
        if not spec.enabled:
            self.ledger.defer(req.task, req, role)
            raise InferenceUnavailable(f"no {role} model configured")
        key = self._cache_key(spec, req)
        path = self.cache_dir / f"{key}.json"
        if self.use_cache and path.exists():
            resp = InferenceResponse(**json.loads(path.read_text(encoding="utf-8")))
            resp.from_cache = True
        else:
            cutoff = self.config.get("deadline")
            gate = self.config.get("admit_after_cases", {}).get(req.task, 0)
            if cutoff and (datetime.now().astimezone() >= datetime.fromisoformat(cutoff)
                           or self.ledger.requests <= gate):
                self.ledger.defer(req.task, req, role)
                raise InferenceUnavailable("production priority or time budget")
            try:
                resp = prov.complete(spec, req)
            except InferenceUnavailable as e:
                if getattr(e, "attempts", None):
                    self.ledger.record_failure(spec, req, e, real)
                    self._sample_memory()
                else:
                    self.ledger.defer(req.task, req, role)
                raise
            if real:
                self._sample_memory()
            if self.use_cache:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(asdict(resp), sort_keys=True), encoding="utf-8")
        self.ledger.record(spec, resp, req, real, self.identity(role) if real else None)
        return resp
