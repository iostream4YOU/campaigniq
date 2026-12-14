"""Local Ollama provider: open-weight models served on this machine, no credentials, no cost.

Config (see ``code/config/inference.local.json``)::

    {"provider": "agent.inference.ollama:OllamaProvider",
     "model": "qwen3-vl:4b-instruct",
     "base_url": "http://127.0.0.1:11434",
     "params": {"num_ctx": 8192, "temperature": 0, "seed": 7, "timeout_s": 240,
                "max_retries": 1, "image_max_edge": 768, "keep_alive": "10m"}}

Guarantees enforced here, not left to configuration discipline:

* the endpoint must be a loopback address, and cloud-routed model tags
  (``*-cloud``, ``*:cloud``) are refused, so a run cannot reach a paid or remote
  service by mistake;
* every answer is constrained by the task's JSON schema (Ollama ``format``),
  decoded at temperature 0 with a fixed seed, then validated again here;
* calls are sequential, bounded in context (``num_ctx``), output
  (``num_predict``), wall time (``timeout_s``) and retries;
* token counts are the server's own ``prompt_eval_count`` / ``eval_count``;
  nothing is estimated in a successful response.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .base import InferenceRequest, InferenceResponse, InferenceUnavailable, ModelSpec

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DEFAULTS = {"num_ctx": 4096, "temperature": 0.0, "seed": 7, "timeout_s": 240, "max_retries": 1,
            "image_max_edge": 768, "keep_alive": "10m", "top_k": 1, "repeat_penalty": 1.1}


class LocalOnlyError(RuntimeError):
    """Raised when a configuration would send data off this machine."""


def _check_local(spec: ModelSpec) -> str:
    url = (spec.base_url or "http://127.0.0.1:11434").rstrip("/")
    host = urlparse(url).hostname or ""
    if host not in LOOPBACK:
        raise LocalOnlyError(f"{spec.role}: Ollama base_url must be a loopback address, got host {host!r}")
    m = (spec.model or "").lower()
    if not m or m.endswith("-cloud") or m.endswith(":cloud") or "-cloud:" in m:
        raise LocalOnlyError(f"{spec.role}: model {spec.model!r} is empty or a cloud-routed tag")
    if spec.api_key_env:
        raise LocalOnlyError(f"{spec.role}: a local Ollama model takes no credential; remove api_key_env")
    return url


def _post(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - loopback only, checked above
        return json.loads(r.read().decode())


def _get(url: str, timeout: float = 10) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 - loopback only
        return json.loads(r.read().decode())


def _encode_image(path: Path, max_edge: int) -> tuple[str, dict[str, Any]]:
    """Downscale (never upscale) to bound vision tokens and memory; report what was sent."""
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        w, h = im.size
        s = min(1.0, max_edge / max(w, h))
        if s < 1.0:
            im = im.resize((max(1, round(w * s)), max(1, round(h * s))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=90)
        data = buf.getvalue()
    return base64.b64encode(data).decode(), {"source_px": [w, h], "sent_px": list(im.size),
                                             "sent_sha256_16": hashlib.sha256(data).hexdigest()[:16]}


def validate(schema: dict[str, Any] | None, data: Any) -> list[str]:
    if not schema:
        return []
    try:
        import jsonschema
    except ImportError:  # pragma: no cover - declared dependency
        return []
    v = jsonschema.Draft202012Validator(schema)
    return [f"{'/'.join(map(str, e.path)) or '$'}: {e.message}" for e in v.iter_errors(data)][:5]


class OllamaProvider:
    name = "ollama"
    real_inference = True

    def __init__(self) -> None:
        self._identity: dict[str, dict[str, Any]] = {}

    # Model identity ------------------------------------------------------------
    def identity(self, spec: ModelSpec) -> dict[str, Any]:
        """Digest, quantization, parameter size and context length as the local server reports them."""
        if spec.model in self._identity:
            return self._identity[spec.model]
        url = _check_local(spec)
        try:
            tags = _get(url + "/api/tags")
            ver = _get(url + "/api/version").get("version")
            show = _post(url + "/api/show", {"model": spec.model}, timeout=30)
        except (urllib.error.URLError, OSError) as e:
            raise InferenceUnavailable(f"Ollama server not reachable at {url}: {e}") from e
        entry = next((m for m in tags.get("models", []) if m.get("name") == spec.model or m.get("model") == spec.model), None)
        if entry is None:
            raise InferenceUnavailable(f"model {spec.model} is not pulled; run: ollama pull {spec.model}")
        det = show.get("details") or entry.get("details") or {}
        info = show.get("model_info") or {}
        ctx = next((v for k, v in info.items() if k.endswith(".context_length")), None)
        ident = {"provider": "ollama", "server_version": ver, "model": spec.model, "digest": entry.get("digest"),
                 "size_bytes": entry.get("size"), "quantization": det.get("quantization_level"),
                 "parameter_size": det.get("parameter_size"), "family": det.get("family"),
                 "format": det.get("format"), "trained_context_length": ctx,
                 "capabilities": show.get("capabilities")}
        self._identity[spec.model] = ident
        return ident

    # Completion ------------------------------------------------------------------
    def complete(self, spec: ModelSpec, request: InferenceRequest) -> InferenceResponse:
        url = _check_local(spec)
        p = {**DEFAULTS, **(spec.params or {})}
        ident = self.identity(spec)
        if request.images and "vision" not in (ident.get("capabilities") or ["vision"]):
            raise InferenceUnavailable(f"{spec.model} has no vision capability")
        images, sent = [], []
        for img in request.images:
            b64, meta = _encode_image(Path(img.path), int(p["image_max_edge"]))
            images.append(b64)
            sent.append({"label": img.label, **meta})
        user = request.prompt
        if request.images:
            user = "Images, in order: " + "; ".join(f"[{i + 1}] {s['label']}" for i, s in enumerate(sent)) + "\n\n" + user
        body = {
            "model": spec.model, "stream": False, "think": False, "keep_alive": p["keep_alive"],
            "format": request.response_schema or "json",
            "messages": [{"role": "system", "content": request.system},
                         {"role": "user", "content": user, **({"images": images} if images else {})}],
            "options": {"temperature": float(p["temperature"]), "seed": int(p["seed"]), "top_k": int(p["top_k"]),
                        "num_ctx": int(p["num_ctx"]), "num_predict": int(request.max_output_tokens),
                        "repeat_penalty": float(p["repeat_penalty"])},
        }
        attempts: list[dict[str, Any]] = []
        tin = tout = 0
        last_err = ""
        for attempt in range(int(p["max_retries"]) + 1):
            t0 = time.time()
            try:
                r = _post(url + "/api/chat", body, timeout=float(p["timeout_s"]))
            except (urllib.error.URLError, OSError, TimeoutError) as e:
                last_err = f"transport: {e}"
                attempts.append({"attempt": attempt, "error": last_err, "wall_s": round(time.time() - t0, 2)})
                continue
            pin, pout = int(r.get("prompt_eval_count") or 0), int(r.get("eval_count") or 0)
            tin += pin
            tout += pout
            text = (r.get("message") or {}).get("content") or ""
            a = {"attempt": attempt, "wall_s": round(time.time() - t0, 2), "prompt_eval_count": pin, "eval_count": pout,
                 "total_s": round((r.get("total_duration") or 0) / 1e9, 3),
                 "load_s": round((r.get("load_duration") or 0) / 1e9, 3),
                 "prompt_eval_s": round((r.get("prompt_eval_duration") or 0) / 1e9, 3),
                 "eval_s": round((r.get("eval_duration") or 0) / 1e9, 3), "done_reason": r.get("done_reason")}
            try:
                data = json.loads(text)
            except ValueError:
                last_err = "invalid JSON" + (" (output cut at num_predict)" if r.get("done_reason") == "length" else "")
                attempts.append({**a, "error": last_err})
                break  # greedy decoding would repeat the same output; only transport errors are retried
            errs = validate(request.response_schema, data)
            if errs:
                last_err = "schema: " + "; ".join(errs)
                attempts.append({**a, "error": last_err})
                break
            attempts.append(a)
            return InferenceResponse(text=text, data=data, input_tokens=tin, output_tokens=tout, provider="ollama",
                                     model=spec.model or "",
                                     meta={"identity": {k: ident.get(k) for k in ("digest", "quantization", "parameter_size",
                                                                                  "server_version")},
                                           "attempts": attempts, "images_sent": sent, "options": body["options"]})
        raise InferenceFailed(f"{spec.model}: {last_err} after {len(attempts)} attempt(s)",
                              input_tokens=tin, output_tokens=tout, attempts=attempts)


class InferenceFailed(InferenceUnavailable):
    """The model was reachable but produced no valid answer within the retry budget.

    Tokens the failed attempts consumed are still real usage, so they travel with the error.
    """

    def __init__(self, msg: str, input_tokens: int = 0, output_tokens: int = 0, attempts: list | None = None):
        super().__init__(msg)
        self.input_tokens, self.output_tokens, self.attempts = input_tokens, output_tokens, attempts or []
