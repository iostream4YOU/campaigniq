# Requirements traceability

Each official requirement is listed with:
- where it is implemented;
- how it is tested or checked;
- the evidence produced;
- known limits.

Sources:
- `problem_statement.md` (PS), `SUBMISSION.md` (SUB) and `AGENTS.md` (AG);
- the participant's own turn-4 and turn-5 constraints (U): local, credential-free inference at zero external expenditure. Deadline-limited tasks and validator rejections remain visible in the scored traces.

Paths are relative to `code/`.

## Agent

| Requirement | Implementation | Tests / checks | Evidence | Limits |
|---|---|---|---|---|
| PS: tools to retrieve the brief, query performance, inspect creative details | `agent/store.py` `CaseView` (`brief`, `scopes`, `deliveries`, `outcome_reports`, `secondary_reports`, `ad_limits`, `ads`, `peer_ads`, `peer_deliveries`, `ab_tests`, `video_segments`), `agent/assets.py` (frames, contact sheets, OCR, audio), `agent/inference/ollama.py` (local vision/text model) | `evaluation/main.py` evidence checks; `tests/test_inference_layer.py` (`EvidenceImages`) | trace `retrieval`: each tool call with returned IDs and `hidden_after_cutoff` | OCR is tesseract; image text the model reads is used only after OCR or a requirement-free description confirms it |
| AG/PS: `as_of` cutoff for all historical evidence | every `CaseView` read filters `reported_on`/`delivery_date` ≤ `as_of` and logs hidden IDs; model cache keys include `case_id`+`as_of` (`gateway._cache_key`) | `future_data_leakage` mutation 53/53; `tests/test_inference_layer.py` `CacheScope` (separate cutoffs never share an answer) | `retrieval[*].hidden_after_cutoff` in traces | Asset-scoped frame descriptions are shared across cases. They hold no case data: they are keyed by file hash, time and crop only |
| PS: eligible markets, audiences, channels; client vs peer ads | `agent/planner.py` stage 1 candidates (`case_scopes` eligibility, `ad_source`), `agent/constraints.py`, model `interpret_sentences` exclusions limited by `grounding.exclusion` | evaluator decision checks (eligible scopes); `model_exclusion_not_in_sentence` mutation 76/76; `tests/test_grounding.py` `Interpretation` | trace `candidates`, `excluded_pairs` with reasons | A model exclusion is applied only if its sentence contains exclusion wording and names the scope, region or ad |
| PS: primary metric, secondary limit, budget | `agent/metrics.py` (deterministic), `agent/allocate.py` | independent SQL recompute in `evaluation/main.py`; `incorrect_secondary_denominator` 490/490, `shared_cap_violation` 9/9, `incorrect_fixed_block_booking` 20/20 | `decision_metrics_json`; evaluator numerical verdicts | No model output changes a number |
| PS: match the creative to the placement; cite timestamp / image detail / copy line | `agent/creative_requirements.py` (deterministic atoms) then `agent/vision_checks.py` `verify_pair` before final allocation; `grounding.creative_rec` | `evaluation/model_checks.py` `unlock_checks`, `reference_checks`; mutations `ungrounded_model_unlock` 149/149, `fabricated_creative_timestamp` 61/61, `fabricated_creative_quote` 125/125, `funding_ineligible_creative` 88/88 | trace `creative_checks[*].verdicts[*].evidence.model_check` (asset, sha256, t_ms, crop box, corroboration) | A model block requires positive evidence establishing the forbidden element. Absence from sampled frames leaves a positive requirement unresolved. It can unlock spending only when the cited tiles are valid and in the window, and OCR or a requirement-free description confirms them. OCR box positions can establish that identified text lies in a cropped-away region |
| PS: window bounds when the request depends on which portion played | `creative_requirements` played window from `video_segment_metrics`; `assets.evidence_images` sends only frames inside the window | `tests/test_inference_layer.py` (tiles inside window); `model_checks.unlock_checks` (t_ms within duration and window) | contact sheets labelled `[n] t s` | none known |
| PS: completed A/B: both arms, what changed, how both metrics moved, credit only if isolated | `agent/comparisons.py` (deterministic arms, contamination, catalog + played-span diff); `name_arm_difference` vision task can only narrow causal credit | `evaluation/checks.py` `comparison_checks` (independent catalog and segment-span diff); `contaminated_ab_pooling` 4/4, `unsupported_causal_conclusion` 26/26 | `comparisons_json` findings | Model selection showed both local models fail A/B arithmetic (0/2), so numbers and verdicts stay deterministic |
| PS: propose a follow-up test: what changes, what is fixed, result on both metrics that changes the plan; price and timing | `agent/test_quotes.py` (cost, sample, days, fits budget/deadline); `test_design` text task validated by `grounding.test_design` | `incorrect_test_cost_or_deadline` 22/22; `missing_request_requirement` 148/148; `tests/test_grounding.py` `TestDesign` | `comparisons_json` status `proposed` | Model wording is used only if it varies one element of the base ad, states the limit as a percentage, and every number in it appears in the packet |
| PS: peer ads as ideas; benchmark only if goal, audience, window are comparable | `planner` peer block: deterministic comparability; `peer_idea` vision task needs a sent tile or verbatim peer copy | `evaluation/checks.py` citation scope | trace `peer_checks` | Both local models were unreliable on comparability (0/2), so that decision stays deterministic |
| PS: new-creative brief (scene, copy, CTA) citing details and results | `creative_recommendation` vision task + `grounding.creative_rec` | `model_checks.reference_checks`; mutations above | `creative_recommendations_json` with reference | Brief included only when the request asks for new creative |
| PS: rationale (goal, budget, secondary limit) | every rationale opens with a statement of goal, limit and budget committed: composed from verified fields for straightforward plans (213/500), or a `plan_summary` model statement for plans needing review (287/500), accepted only if `grounding.summary` passes (words only, `allocation_contradictions` clause check) and otherwise replaced by the composed lead; deterministic detail follows | `model_checks.summary_checks`, `allocation_statement_checks`; mutations `unsupported_summary_number` 500/500, `unsupported_allocation_statement` 368/368; `tests/test_quality_phase.py` `Statements` | `rationale` ("<lead> Detail: <deterministic>"), trace `summary_route` | Rule-based statement checks cover funding, withholding and limit claims about named markets, not every paraphrase |

## Evaluator

| Requirement | Implementation | Tests / checks | Evidence | Limits |
|---|---|---|---|---|
| PS: evals for the whole agent: evidence, reasoning, decision | `evaluation/main.py` `review_case` (contract, cutoff, citation existence and scope, SQL recompute, caps, limits, blocks, worst-case, test quotes), `evaluation/checks.py`, `evaluation/model_checks.py` (model-derived claims) | `evaluation/mutations.py`: 23 fault types, 3483/3483 detected (7 families added in the quality phase: printed claims, audio verdicts, negative crops, truncated answers, empty interpretations, invalid designs, allocation statements); `model_checks` re-measures audio (ffmpeg) and crop text (own tesseract) from the original media | `evaluation/mutation_report.md`, `mutation_summary.json` | Semantic checks are rule-based. They catch the injected fault families, not every possible wording |
| PS/SUB: one verdict per scored `case_id` with reason and steps | `write_reports` → `evaluation/evaluation.md` | coverage check vs `marketing_requests.csv` | `evaluation/evaluation.md` | Must be regenerated from the final run |
| U: don't mark complete because the JSON is valid | semantic verdict needs verified creative eligibility, asked-for items present, no unsupported causal claims, model claims grounded | `ungrounded_model_unlock` variants (wrong asset, wrong hash, no corroboration, out-of-window) | per-case semantic findings | none known |
| Sample development | `sample_regression` against `dataset/sample_output.csv` | — | `benchmark_summary.json`; `evaluation/local_benchmark.md` | 37 samples |

## Local inference and cost

| Requirement | Implementation | Tests / checks | Evidence | Limits |
|---|---|---|---|---|
| U: genuine local LLM + multimodal, no cloud, no credentials | `agent/inference/ollama.py` (`_check_local` refuses non-loopback hosts, cloud tags, API-key variables); Ollama 0.40.22 on 127.0.0.1 with `OLLAMA_NO_CLOUD=1` | `tests/test_inference_layer.py` `LocalOnly` | `identity` (server version, model, digest, quantization) in run summary and usage report | 8 GB M2: one model loaded at a time, calls run one after another |
| U: model choice from measured, task-specific accuracy | `evaluation/model_selection.py` (21 probes, ground truth checked against media) | — | `evaluation/model_selection.md/json` | Small probe set: 2–4 probes per category |
| U: weights outside the repo, excluded from archives | weights in the per-user Ollama store | `git status` shows no weight files | — | none known |
| PS/U: token usage, calls, cost from the run that made `output.csv`; no fixture calls counted | `gateway.Ledger` (server `prompt_eval_count`/`eval_count`, `real_inference` flag, cache-hit tokens separate, resumed cases separate) | `tests/test_inference_layer.py` (fixture is not real inference) | `evaluation/usage_report.md` | API cost is $0. Hardware and electricity are disclosed, not priced |
| U: caching without cross-case contamination; checkpoint/resume | case-scoped keys (case_id, as_of, model digest, prompt version, image hashes); `--resume` reuses rows only when the run fingerprint matches | `CacheScope` tests; resumed sample run byte-identical | `run_fingerprint`, `resumed_cases` | none known |
| U: deterministic numbers unchanged | model outputs never write metrics, budgets or caps | no-model sample run byte-identical to the stored baseline | `local_benchmark.md` deterministic vs local | none known |

## Submission artifacts

| Requirement | Implementation | Status |
|---|---|---|
| `output.csv` at repo root, header, one row per scored case, compact JSON, LF | `agent/output.py` writer + contract checker; evaluator header/coverage check | regenerated by the final full run |
| `code.zip`: agent, evaluator, tools, prompts, config templates, dependency manifest, README | `code/` tree; prompts in `agent/tasks.py`, `agent/vision_checks.py`, `agent/grounding.py`; configs in `config/` | staged at submission time |
| Scored agent traces | `traces/scored/*.json` | from the final run |
| `evaluation/evaluation.md`, `evaluation/usage_report.md` | `evaluation/main.py` | from the final run |
| `log.txt` (append-only, one entry per user turn) | repo root, not in version control | updated each turn |
| Coding-agent traces | per `agent_trace_instructions.md` | exported at submission |
| Dataset unchanged | read-only SQLite `mode=ro` URIs; no writes under `dataset/` | `git status dataset/` clean |
