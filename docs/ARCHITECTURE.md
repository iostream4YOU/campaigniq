# Architecture

This document follows one request through the submitted code. Paths are relative to the repository root, and every function named here exists in [`code/`](../code/). The decision rules themselves (cutoffs, ranking, caps) are listed in the submission README, [`code/README.md`](../code/README.md#decision-rules). This page explains how the pieces fit together and why.

## Entry point and run loop

[`code/main.py`](../code/main.py) loads the requests (`agent.store.load_requests`), builds one `EvidenceStore` and one `InferenceGateway`, and calls `agent.planner.plan_case` for each request.

- **Order.** If the inference configuration has a `case_order`, requests run in that order. The CSV writer restores the input order.
- **Checkpoints.** Each case gets an atomic checkpoint in `code/traces/<split>/<case_id>.json`. The checkpoint holds the output row, the full trace, the usage delta and a **run fingerprint**: a hash of the agent code, `main.py`, the inference configuration and the model digests. `--resume` reuses a checkpoint only when the fingerprint matches, so a code or model change can never be silently mixed into a finished run.
- **Outputs.** `output.csv`, written by `agent.output.write_csv` (UTF-8, LF line endings, single-line JSON cells), plus `_run_summary.json` with usage totals.

Options: `--split scored|sample`, `--cases`, `--out`, `--traces-dir`, `--inference-config`, `--resume`.

## Layer 1: evidence ([`code/agent/store.py`](../code/agent/store.py))

`EvidenceStore` attaches the eight challenge SQLite databases **read-only** (`mode=ro`) to a single in-memory connection, and indexes the campaign briefs.

`CaseView` is the only way the planner reads evidence. Every method filters to the request's `as_of`:

| Method | Cutoff rule | Logged |
|---|---|---|
| `scopes`, `deliveries` | deliveries dated on or before `as_of` | returned IDs |
| `outcome_reports`, `secondary_reports` | `reported_on <= as_of` | returned IDs **and the IDs hidden because they were reported later** |
| `ad_limits` | `reported_on <= as_of`; `allocate.select_ad_limit` then also requires `effective_on <= as_of` | returned, hidden and upcoming limit IDs |
| `ab_tests`, `video_segments`, `peer_deliveries` | `reported_on <= as_of` | returned and hidden IDs |

Each call is written to the trace's `retrieval` list. That lets the evaluator prove, case by case, that no post-cutoff record reached a decision.

## Layer 2: metrics ([`code/agent/metrics.py`](../code/agent/metrics.py))

`compute_pair_metrics` builds one `PairMetrics` for each (ad, scope) pair.

- **Snapshots are revisions, not increments.** `_latest` keeps the newest snapshot per delivery at the cutoff, breaking ties by report ID. Summing snapshots would double-count.
- **Pooling.** Several deliveries of the same ad in the same scope are summed (spend, outcomes, numerators, denominators). If any delivery is pending, the pooled value is pending.
- **Pending is not zero.** A `NULL` count with a `settles_on` date is `pending`, and a measured `0` stays `0`. The output contract uses `null` and `0` for these.
- **Operational exports are skipped.** Snapshots whose measurement definition marks them as rolling windows, repeated submissions or unfinished checks yield to the signed reconciliation (`NON_QUALIFYING_DEFINITION`).
- **The secondary metric must be the exact metric.** A related metric with a different denominator, such as a rejection rate where the request asks for an audited share, is never converted; it is recorded as `unavailable`. If the report window is shorter than the metric's implied window (`implied_window_days`), the status is `partial_window`.
- **The limit is checked only on confirmed data.** `meets_limit` is set to `True` or `False` only when every secondary snapshot is confirmed and the window is complete; otherwise it stays `None`.
- **Efficiency** (higher is better) drives ranking: outcomes per dollar, or net value per dollar for `net_value` objectives.

[`code/agent/bounds.py`](../code/agent/bounds.py) adds a worst-case secondary rate when a request defines a fixed audit cohort with unresolved items (every unresolved item counted as a failure).

## Layer 3: constraints ([`code/agent/constraints.py`](../code/agent/constraints.py) and companions)

Scored questions follow templates, so `extract` reads most numeric constraints with patterns. It covers minimum confirmed outcomes, shared caps across ads (latest value dated on or before the cutoff), contribution terms, test pricing, reference deliveries, and what the question asks for (`asks`).

- Sentences containing figures or IDs that no pattern covers are listed as `unparsed`. [`interpretation.py`](../code/agent/interpretation.py) accounts for **every** question sentence: handled (and by which handler), sent to the model, informational, or uncertain.
- [`options.py`](../code/agent/options.py) (`parse_menu`, `choose`) handles signed fixed booking menus. It enumerates **every combination** of whole options (`itertools.combinations`), keeps those that fit the budget, scope and ad caps, per-market rate caps and the combined projected secondary limit, and picks by the objective. Booking nothing is a valid plan.
- [`test_quotes.py`](../code/agent/test_quotes.py) prices proposed tests from signed quotes. It computes cost, sample per arm, daily delivery, review days, and a result date of start + ceil(needed / daily) + review. It chooses the largest feasible slot and reports `fits_deadline`.

## Layer 4: allocation ([`code/agent/allocate.py`](../code/agent/allocate.py))

**`allocate`** first marks each pair fundable or not, recording reasons. A pair must be eligible, have a confirmed primary metric, have `meets_limit is True`, meet any minimum outcome count, show positive net value where that is the objective, and have a cap above $0.

It then funds fundable pairs **greedily in order of efficiency** (ties broken by the better secondary value, then by scope and ad ID). Each pair gets the tightest of:

- the remaining budget;
- the scope's unused `max_spend_usd`, shared by all ads in that scope;
- the latest ad limit published **and** effective by the cutoff;
- `remaining_capacity` × the pair's observed cost per outcome;
- the unused part of a shared cap stated in the request.

The leftover is `unallocated_budget_usd`.

Greedy-by-efficiency is optimal only for a single shared budget with linear returns. It is **not** guaranteed optimal under all cap interactions, and this project makes no global optimality claim. Where indivisible choices exist, fixed menus are searched exhaustively in `options.choose`. **`allocate_blocks`** handles "book at most one complete block": a block is booked whole or not at all, its yield is projected as `floor(price × outcomes ÷ historical spend)`, and net-value requests require a positive projection.

## Layer 5: creative evidence and eligibility

**Asset cache ([`code/agent/assets.py`](../code/agent/assets.py)).** `analyse` runs once per media file. The result is cached by the file's SHA-256 plus `config_hash()`, which covers the sampling plan **and the detected tool versions**. It records:

- size, kind, duration and frame rate;
- audio stream presence, mean and peak level, and silent intervals (ffmpeg `volumedetect`, `silencedetect`);
- frames on a fixed time grid, each with tesseract OCR lines and boxes, a difference hash and scene changes;
- for stills, normalised OCR boxes and dominant colours.

The cache holds no case data. Case-specific views, such as which window actually played, are applied at query time (`window_text`, `frame_files`, `evidence_images`). `evidence_images` renders numbered tiles and contact sheets that carry provenance: asset path, content hash, timestamp and crop box.

**Requirements ([`code/agent/creative_requirements.py`](../code/agent/creative_requirements.py)).** `decompose` splits the ad limit governing a pair at the cutoff, plus any creative condition in the question, into atomic `Requirement`s (CTA, media kind, played duration, language, silent cut, quoted visible text, crop, visual, copy). `verify` settles each against the ad record, the played window (the maximum segment end at the cutoff) and the asset cache. `pair_status` combines them into `satisfied`, `failed` or `unresolved`.

**Audio ([`code/agent/audio_checks.py`](../code/agent/audio_checks.py)).** This module derives separate facts: `stream_present`, `audible_in_window`, `silent_in_window`, `message_on_screen` (OCR), and `spoken_content`, which is **always `unknown`** because no speech recognition runs. "Works without sound" is satisfied only when the window is silent and the message is on screen. Audible sound leaves it unresolved rather than failed.

## Layer 6: local model

**Gateway ([`code/agent/inference/gateway.py`](../code/agent/inference/gateway.py), `InferenceGateway.complete`).**

1. **Cache.** The cache key hashes the provider, model, **model digest**, decoding parameters, prompt version, task, system prompt, prompt, schema, output cap, image labels, image bytes and a scope. Case-scoped answers include `(case_id, as_of)`, so they never leak across cases or cutoffs. Asset-scoped answers, such as requirement-free frame descriptions, are shared.
2. **Admission.** An uncached call is refused with `InferenceUnavailable("production priority or time budget")` if the configured `deadline` has passed, or if fewer requests have been processed than the task's `admit_after_cases` gate.
3. **Provider call and accounting.** The `UsageLedger` records tokens, wall time, failures, deferrals (with token estimates) and memory samples.

**Provider ([`code/agent/inference/ollama.py`](../code/agent/inference/ollama.py)).** `OllamaProvider` accepts only loopback endpoints, refuses cloud-routed model tags and `api_key_env`, and decodes deterministically: temperature 0, seed 7, top_k 1, `num_ctx` 4096, and `num_predict` set from the task's output cap. JSON is validated against the task schema. Output cut at `num_predict` is detected and reported. `start_local_model.sh` runs Ollama with one model, one request at a time, flash attention and a q8_0 KV cache.

**Tasks ([`code/agent/tasks.py`](../code/agent/tasks.py), `run_task`).** Ten schema-bound tasks are registered:

| Task | Role | Purpose | Registered in |
|---|---|---|---|
| `interpret_sentences` | text | read question sentences no pattern handled (exclusions, conditions) | `grounding.py` |
| `verify_requirements` | vision | check an unresolved creative requirement on numbered tiles | `vision_checks.py` |
| `establish_elements` | text | pin each requirement element to cited evidence | `vision_checks.py` |
| `describe_frame` | vision | requirement-free description of a frame (corroboration) | `vision_checks.py` |
| `verify_copy_requirement` | text | copy and message requirements | `vision_checks.py` |
| `name_arm_difference` | vision | name what differs between A/B arms' media | `grounding.py` |
| `peer_idea` | vision | idea from a peer (competitor) ad | `grounding.py` |
| `creative_recommendation` | text | recommendation with cited timestamp, image detail or copy line | `grounding.py` |
| `test_design` | text | single-element test proposal | `grounding.py` |
| `plan_summary` | text | rationale wording | `grounding.py` |

Each task returns `None` when it is deferred or fails, and the caller uses its deterministic fallback. Truncated output is discarded and asked again **once** with a doubled output cap. Every attempt and outcome is written to the trace.

## Layer 7: grounding ([`code/agent/grounding.py`](../code/agent/grounding.py))

Nothing a model writes reaches the plan unless a validator accepts it.

- IDs must exist in the case, and quotes must occur **verbatim** in a source (`verbatim`).
- Tiles must be ones that were actually sent, and timestamps must lie inside the asset and window.
- Every number in generated prose must trace to the facts (`numbers_traced`).
- A summary may not contradict the allocation (`allocation_contradictions`, `summary`).
- An interpretation counts as *resolved* only if an exclusion was actually applied (`disposition`, `exclusion`).

Vision verdicts go through `vision_checks.verify_pair`. A `satisfied` verdict releases money only after **independent corroboration**: OCR of the cited region and a requirement-free frame description must both support it. A `violated` verdict needs its own corroboration too (`_corroborate_violation`).

## Layer 8: final plan

`plan_case` assembles:

- the allocations;
- decision metrics for every pair (`_metric_entry`: spend, outcomes, primary and secondary values with status, operator, limit and `meets_limit`);
- the evidence citations;
- completed comparisons ([`comparisons.py`](../code/agent/comparisons.py): role-aware pooling, contamination exclusion, catalog diff, causal-claim guard);
- proposed tests, creative recommendations and the rationale.

For 213 straightforward plans the rationale's lead sentence is written deterministically and no summary call is made. The trace also carries the **inference manifest** ([`manifest.py`](../code/agent/manifest.py)): every semantic requirement, how it was settled, and what it could change, including the dollars at stake.

## Independent evaluator

See [EVALUATION.md](EVALUATION.md). The evaluator's checks ([`code/evaluation/checks.py`](../code/evaluation/checks.py)) do not import the agent's planning modules (`planner`, `creative_requirements`, `comparisons`, `test_quotes`, `options`, `bounds`). The evaluator also recomputes metrics with its own SQL, so a bug in the agent is not silently repeated.
