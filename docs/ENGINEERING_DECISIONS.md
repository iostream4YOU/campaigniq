# Engineering decisions

Each decision below records what was chosen, why, what it cost, and where it lives in the code.

## 1. Python owns every number; the model never does arithmetic

**Decision.** Metrics, cutoffs, caps, allocation, test pricing and budget reconciliation are deterministic Python ([`metrics.py`](../code/agent/metrics.py), [`allocate.py`](../code/agent/allocate.py), [`test_quotes.py`](../code/agent/test_quotes.py)).

**Why.** The decision depends on details a 4B model handles poorly: which snapshot is authoritative, which denominator a rate uses, pending versus zero, and the interaction of five different caps. Deterministic code can be tested exactly and recomputed independently.

**Measured.** With no model at all, the core passes all 500 numerical checks and matches the 37 worked plans exactly ([EVALUATION.md](EVALUATION.md)).

**Cost.** Pattern-based constraint extraction depends on the question templates. Sentences no pattern covers are listed explicitly (`interpretation.py`) rather than ignored.

## 2. The model reads meaning, and only through validators

**Decision.** The model does ten narrow, schema-bound tasks ([ARCHITECTURE.md](ARCHITECTURE.md#layer-6-local-model)). Every answer is a *proposal* that [`grounding.py`](../code/agent/grounding.py) must accept:

- IDs must exist;
- quotes must be verbatim;
- tiles must have actually been sent;
- timestamps must be in range;
- every number must trace to the facts.

**Why.** An LLM-only planner could produce fluent, plausible plans that nothing checks. Narrow tasks plus validators keep a hallucination from reaching the money. A rejected answer falls back to the deterministic default, and the rejection is logged.

**Cost.** Valid but unverifiable answers are discarded. That lowers semantic completeness but keeps numerical integrity.

## 3. Corroborate visual verdicts with evidence the question cannot steer

**Decision.** A `satisfied` vision verdict unlocks spend only if two independent sources back it ([`vision_checks.py`](../code/agent/vision_checks.py)):

- tesseract OCR of the cited frame or crop region, and
- a frame description produced by a prompt that never mentions the requirement (`describe_frame`).

Violations are corroborated too (`_corroborate_violation`); OpenAI Codex added this in the final production fix.

**Why.** A leading question ("is the price legible?") invites a yes. Agreement between two leading questions is not evidence. Requirement-free descriptions are also cached per asset and reused across cases, which saves calls.

**Cost.** Extra calls (`describe_frame`: 63 fresh, 62 cache hits), and some true positives stay unresolved.

## 4. Conservative handling of uncertain evidence

**Decision.** Pending or partial-window secondary metrics, unavailable exact metrics and unresolved creative restrictions all make a pair unfundable. The amount held and the reason are stated (`held_for_verification_usd`, manifest, rationale).

**Why.** The client named a limit to protect. Funding an ad whose return rate has not settled, or whose creative may violate a signed restriction, exposes the client to the risk they asked to avoid. Reporting the held amount keeps the cost of caution visible.

**Cost.** $12,568 of $70,136 (17.9%) was unallocated in the submitted run, $5,569 of it held for creative verification. The opportunity cost was not quantified ([LIMITATIONS.md](LIMITATIONS.md)).

## 5. Local inference instead of paid APIs

**Decision.** Run Qwen3-VL 4B (Q4_K_M, open weights) through Ollama on 127.0.0.1. [`ollama.py`](../code/agent/inference/ollama.py) refuses non-loopback endpoints, cloud-routed tags and `api_key_env`.

**Why.** The participant required zero paid spend and no credentials. Local inference is also fully observable: exact token counts, digests and memory samples.

**Cost.** A much weaker model than hosted frontier models, and about 4 hours for 582 calls on 8 GB with heavy swapping. An earlier provider-readiness review recommended a hosted vision model for the allocation-relevant checks. The participant chose local inference, and the grounding layer was strengthened to compensate.

## 6. Quantisation and context limits

**Decision.** Use Q4_K_M weights with `num_ctx` 4096, flash attention and a q8_0 KV cache ([`start_local_model.sh`](../code/tools/start_local_model.sh)). Images are scaled to at most 768 px on the long edge. Each task has its own output cap (`num_predict`), which is separate from the context window.

**Why.** It is the largest configuration that kept the model loaded on an 8 GB M2. In model-selection probes, the 4B model beat the 2B model (12/21 vs 10/21 correct, 21/21 vs 18/21 valid JSON).

**Cost.** Ten production calls failed after their output hit the cap. Truncation is detected, and the call is retried once with a doubled cap before being recorded as failed. Peak swap reached 15.5 GB.

## 7. Caching and deadline-aware scheduling

**Decision.**

- **Cache.** The on-disk answer cache is keyed by model digest, prompt version, prompt, schema, image bytes and scope. Case-scoped answers include `(case_id, as_of)`; asset-scoped answers are shared ([`gateway.py`](../code/agent/inference/gateway.py)).
- **Production schedule** (configured by OpenAI Codex, approved by the participant):
  - run cases where a model answer could change money first;
  - then interpretation cases;
  - then the rest;
  - admit recommendations after 25 processed cases, test designs after 70 and summaries after 185;
  - stop uncached calls at 16:52 IST, 68 minutes before the submission deadline.
- **Summary routing.** 213 straightforward plans get a deterministic lead sentence instead of a summary call.

**Why.** Inference time was the binding constraint. The schedule spent it where it could change decisions and guaranteed that all 500 plans, the evaluation and the packaging finished in time.

**Measured.** 100 cache hits. The run finished at 16:37, before the cutoff. 223 lower-priority calls were deferred to deterministic fallbacks.

## 8. An evaluator that does not trust the agent

**Decision.** The evaluator recomputes metrics with its own SQL, and its checks ([`checks.py`](../code/evaluation/checks.py)) do not import the agent's planning modules. It reports numerical and semantic verdicts separately, and it is itself tested by mutation ([`mutations.py`](../code/evaluation/mutations.py)).

**Why.** An evaluator that reuses the agent's functions repeats the agent's bugs. Mutation testing measures whether the evaluator would actually notice a wrong row.

**Cost.** Two implementations of some rules must be kept in agreement. On the submitted version, 2 of 3,471 injected faults (causal credit on confounded tests) were missed.

## 9. Reproducibility as a deliverable

**Decision.** Per-case checkpoints carry a run fingerprint, and traces record every model call's request key and outcome in order. A replay tool recomputes all rows from those records without inference.

**Why.** Model outputs are expensive to regenerate and can drift. Recording them turns the submission into a deterministic function of code, data and recorded outputs that anyone with the inputs can verify.

## History of key changes

Summarised from the development log. Dates are December 2026 (IST).

| When | Change | Effect |
|---|---|---|
| 12 Dec, late evening | Read-only investigation; deterministic core with cutoff-aware store, metrics, allocator; provider-independent inference layer; first evaluator | 37/37 worked allocations, 270/270 metrics |
| 12–13 Dec | Inference manifest; creative gating in three stages; asset cache (ffmpeg, OpenCV, tesseract); fixed-menu search; worst-case audit bounds; contaminated A/B delivery exclusion; mutation tests | Bugs fixed: two ads funded despite a CTA violating their limit; refill deliveries pooled into A/B arms in 4 comparisons; greedy allocation of option menus; a false copy contradiction blocking causal credit in 60 comparisons |
| 13 Dec, morning | Local Ollama integration, model selection (4B vs 2B), controlled benchmarks; quality phase: typed evidence and audio facts, truncation recovery, interpretation disposition, figure tracing in test designs, clause-level summary checks, requirement-free vision prompts, deterministic lead sentences | 0 FAIL verdicts on the benchmark set |
| 13 Dec, midday (Codex) | Corroboration of model-reported violations; production schedule and admission gates; production launch 12:31 | |
| 13 Dec, afternoon | Supervision; replay tool hardened (recorded-outcome replay, per-row report); packaging validation; transcript export | 500/500 replayed identically |
