# Evaluation

Every figure on this page comes from a report produced by the submitted code. The source is named next to each table. Figures that changed during the release audit are listed under [corrections](#corrections-to-historical-figures).

## What these numbers mean

| Kind of result | What it measures | What it does **not** measure |
|---|---|---|
| Numerical compliance | Plans are consistent with the evidence available at the cutoff and with the stated rules, as re-derived by an independent evaluator | Whether the decision is the official intended answer |
| Semantic completeness | No requirement in the case's manifest is left open, and asked-for items are present and grounded | Whether the creative judgments are visually correct (the evaluator cannot see) |
| Worked-example regression | Agreement with the 37 official worked plans in the sample split | Performance on the 500 scored cases, whose answers are not public |
| Mutation testing | Whether the evaluator notices 23 kinds of injected faults in real output rows | Correctness on every possible input |
| Replay | That the submitted predictions follow deterministically from the code, data and recorded model outputs | That those decisions are optimal |
| Official HackerRank score | – | **Not available here.** Nothing on this page is an official score. |

## Method

[`code/evaluation/main.py`](../code/evaluation/main.py) reviews each output row together with its trace (`review_case`).

**Contract.** The header, 500 unique case IDs, valid single-line JSON arrays, `null` for pending and `0` for measured zero.

**Evidence.**
- The brief and the case's scopes were retrieved.
- Post-cutoff records were hidden.
- Every cited source ID exists, belongs to the case, and is dated on or before `as_of`.

**Reasoning.**
- Every reported decision metric is recomputed with **independent SQL**: latest snapshot at the cutoff, pooled per ad and scope, exact secondary metric. The result is compared field by field.
- Proposed tests are checked against signed quotes (cost, result date, deadline fit).

**Decision.**
- Allocations use eligible scopes and ads that ran there.
- They respect the scope cap, the latest effective ad limit and shared caps.
- They fund only pairs whose recomputed secondary metric meets the limit.
- Fixed blocks and menus are booked whole.
- The budget reconciles.

**Semantic** ([`checks.py`](../code/evaluation/checks.py)).
- Creative restrictions that govern funded pairs are verified.
- Asked-for items (comparison, proposed test, creative citation) are present.
- Causal claims are made only for clean single-element comparisons.
- A/B pools exclude contaminated deliveries.
- Model-sourced unlocks are grounded and not taken from truncated answers.
- Summaries contain only traceable numbers and do not contradict the allocation.

A case is **PASS** when it is numerically PASS and semantically COMPLETE, and **PASS_WITH_GAPS** when it is numerically PASS with open items. Anything else is **FAIL**. Open items are split into `OPEN_ALLOCATION`, where an unresolved item could still change the money (which the plan holds), and `OPEN_EXPLANATION`, where the money is settled but wording, a recommendation or a test design is incomplete.

## Submitted production run

Source: the submitted `evaluation/evaluation.md` (per-case table not published) and [`code/evaluation/usage_report.md`](../code/evaluation/usage_report.md).

| Metric | Value |
|---|---|
| Header matches contract | yes |
| Coverage | 500 rows, 0 missing, 0 unexpected, 0 duplicated |
| Numerical compliance | **PASS 500**, FAIL 0 |
| Semantic completeness | **COMPLETE 363 (72.6%)**, OPEN_ALLOCATION 115, OPEN_EXPLANATION 22 |
| Combined verdicts | PASS 363, PASS_WITH_GAPS 137, FAIL 0 |
| Capability still needed for open items | deterministic 363, language model 86, vision model 51 |

Most common open items, by type: choosing a single element to vary in a proposed test (41 cases); naming a creative element with a timestamp or image detail (29); completed A/B interpretation (13).

## Worked-example regression

The evaluator regenerates the 37 sample plans with the deterministic core (no model) and compares them with the official worked plans (`sample_regression`).

| Check | Result |
|---|---|
| Allocations exactly equal | **37 / 37** |
| Unallocated budget equal | **37 / 37** |
| Decision-metric entries found | **270 / 270** (0 extra); primary value and status equal 270; secondary value, status and limit equal 270 |
| Evidence IDs recalled | **719 / 752 (95.6%)** |
| Completed comparisons reported | 2 / 2 (0 extra) |
| Proposed tests | 7 / 7 (0 extra) |
| Creative recommendation present where the worked plan has one | 6 / 7 |

The sample split was used during development to check the implementation, as the challenge intends. It is therefore a regression check, not a held-out test.

## With and without the model (measured 2026-12-14)

The submitted code was run with no inference configuration (deterministic core only, 4 s, zero model calls). The submitted evaluator was then run on that output. Both runs below use identical code and identical evaluator definitions, so they are directly comparable.

| | No model | Local model (submitted) | Change |
|---|---|---|---|
| Numerical PASS | 500 | 500 | – |
| COMPLETE | 312 (62.4%) | 363 (72.6%) | **+51** (+10.2 points, 16.3% relative) |
| OPEN_ALLOCATION | 92 | 115 | +23 |
| OPEN_EXPLANATION | 96 | 22 | **−74** |
| Total allocated (budget $70,136) | $57,404 | $57,568 | +$164 |
| Unallocated | $12,732 | $12,568 | −$164 |
| Held for unverified creative restrictions | $5,979 | $5,569 | −$410 |
| Cases with any unallocated budget | 185 | 183 | −2 |

<img src="assets/ablation.svg" alt="Stacked bars of semantic verdicts with and without the local model" width="100%"/>

Case transitions (no model → model):

| Transition | Cases | Cause |
|---|---|---|
| OPEN_EXPLANATION → COMPLETE | 48 | recommendations, test designs and summaries completed and grounded |
| OPEN_ALLOCATION → COMPLETE | 3 | creative restrictions verified or interpretation resolved |
| OPEN_EXPLANATION → OPEN_ALLOCATION | 27 | the model classified a question sentence as allocation-relevant but did not resolve it; under the disposition rule, an "applies" answer without an applied exclusion stays open |
| OPEN_ALLOCATION → OPEN_EXPLANATION | 1 | |
| unchanged | 421 | |

Allocations changed in 3 of 500 cases. In two, a corroborated vision verdict released held money ($150 and $130). In the third, the model's interpretation excluded both placements in a market where the request allowed one booking, withdrawing $116 that the deterministic run had funded. That looks like an over-exclusion that the grounding rules accepted; see [LIMITATIONS.md](LIMITATIONS.md).

**Takeaway.** The deterministic core produces every number and passes every numerical check on its own. The local model's measurable contribution is semantic completeness (+51 complete cases), mostly in explanation tasks, plus a small and mixed effect on money.

## Mutation testing of the evaluator

[`code/evaluation/mutations.py`](../code/evaluation/mutations.py) takes real output rows and traces, injects one known fault at a time, and re-runs `review_case`. A fault counts as detected if a new finding appears. Some faults could be masked by the agent's own trace; those are also run with the creative checks stripped from the trace.

**Submitted version, rerun on 2026-12-14** against the submitted `output.csv` and traces ([full report](results/mutation_report_rerun_2026-12-14.md)):

| Fault type | Applied | Detected |
|---|---|---|
| future_data_leakage | 53 | 53 |
| incorrect_snapshot_authority | 2 | 2 |
| incorrect_secondary_denominator | 490 | 490 |
| funding_ineligible_creative | 86 | 86 |
| shared_cap_violation | 9 | 9 |
| incorrect_fixed_block_booking | 19 | 19 |
| fabricated_citation | 1,000 | 1,000 |
| contaminated_ab_pooling | 4 | 4 |
| **unsupported_causal_conclusion** | 28 | **26** |
| missing_request_requirement | 148 | 148 |
| incorrect_test_cost_or_deadline | 22 | 22 |
| ungrounded_model_unlock | 146 | 146 |
| fabricated_creative_timestamp | 61 | 61 |
| fabricated_creative_quote | 125 | 125 |
| unsupported_summary_number | 500 | 500 |
| model_exclusion_not_in_sentence | 76 | 76 |
| printed_claim_as_visual_evidence | 16 | 16 |
| unsupported_audio_verdict | 22 | 22 |
| negative_crop_condition | 8 | 8 |
| unlock_from_truncated_answer | 41 | 41 |
| empty_interpretation_resolved | 99 | 99 |
| invalid_experiment_design | 148 | 148 |
| unsupported_allocation_statement | 368 | 368 |
| **Total** | **3,471** | **3,469 (99.94%)** |

The two misses are causal credit injected into two confounded comparisons in the production output (`case_241`, `case_579`). The evaluator's causal-claim check did not flag them. The detection rate shows only that these specific faults are caught; it does not prove correctness on all inputs.

## Engineering validation

| Check | Result | Notes |
|---|---|---|
| Unit tests | **51 / 51 pass** | Rerun 2026-12-14 on the submitted code with the dataset present |
| Unit tests without the dataset | 49 / 51 | `EvidenceImages` (2 tests) needs challenge media; this is what CI runs |
| Replay | **500 / 500 identical**, 0 differ, 0 prompt-hash mismatches | [`reproduction_report.json`](../code/evaluation/reproduction_report.json); see [REPRODUCIBILITY.md](REPRODUCIBILITY.md) |
| Extracted-archive check | case_52 replayed from a clean extraction of `code.zip` | packaging validation log |

## Model selection

Source: the submitted `evaluation/model_selection.md`, produced by [`model_selection.py`](../code/evaluation/model_selection.py). It covers 21 typed probes with hand-checked ground truth, uncached, at temperature 0. The per-probe table quotes challenge content and is not published.

| Model (Q4_K_M) | Correct | Valid JSON | Unsupported claims | Mean wall s | Min free RAM | Max swap |
|---|---|---|---|---|---|---|
| qwen3-vl:4b-instruct | **12 / 21** | 21 / 21 | 1 | 13.2 | 0.46 GB | 4.15 GB |
| qwen3-vl:2b-instruct | 10 / 21 | 18 / 21 | 1 | 8.1 | 0.68 GB | 2.56 GB |

The 4B model was chosen for its valid-JSON rate and its accuracy on crop and product probes. Neither model is accurate enough to trust without the grounding layer.

## Production inference usage

Source: [`code/evaluation/usage_report.md`](../code/evaluation/usage_report.md) (run fingerprint `9f2c56187ac1af2f`).

| | Text | Vision | Total |
|---|---|---|---|
| Fresh model calls | 326 | 256 | **582** |
| Succeeded / failed | 319 / 7 | 253 / 3 | 572 / 10 |
| Cache hits (not counted in tokens) | 30 | 70 | 100 |
| Image inputs | 0 | 352 | 352 |
| Input tokens | 136,009 | 472,662 | 608,671 |
| Output tokens | 40,609 | 46,020 | 86,629 |
| Model wall time | 4,445 s | 10,003 s | 14,449 s |

- **Total tokens:** 695,300, an average of 1,390.6 per request. Token counts are Ollama's own `prompt_eval_count` and `eval_count` for every attempt, including failed attempts.
- **Run time:** 14,804.72 s wall clock (4 h 07 min), 13 December 2026, 12:31–16:37 IST.
- **Failures:** all 10 failed calls were invalid JSON because the output was cut at the `num_predict` limit, even after the bounded retries (7 `interpret_sentences`, 2 `describe_frame`, 1 `verify_requirements`). The traces also record 8 explicit output-cap retries.
- **Deferrals:** 223 calls were withheld by the production admission policy: `plan_summary` 169, `test_design` 36, `creative_recommendation` 18. The run finished at 16:37:52, before the 16:52 inference cutoff, so **every deferral came from the case-count admission gates, not from the clock.** The planner's recorded deterministic fallback was used for each.
- **Cost:** $0.00 in paid API fees. Electricity and hardware are not priced.
- **Hardware:** Apple M2, 8 GB unified memory. Peak memory use was 95.2%, minimum free memory 0.38 GB, **peak swap 15.54 GB**, and peak Ollama process RSS 3.49 GB. The run did not fit in physical memory.

## Corrections to historical figures

| Earlier claim | Verified value | Why |
|---|---|---|
| 3,483 / 3,483 mutations detected | **3,469 / 3,471** on the submitted version | The 3,483 report in the archive was generated at 11:41 on 13 Dec against an earlier output. The evaluator was changed at 12:38 and 12:46, before production. The rerun on the submitted code and output is the correct figure for this release. |
| 312 → 363 complete cases as an improvement | Confirmed, but only through the 2026-12-14 same-code comparison above | The earlier 312 (12 Dec) came from an older evaluator. The 2026-12-14 no-model run under the final evaluator also gives 312, so the +51 is like-for-like. |
| 223 "deadline-policy" deferrals | 223 **admission-gate** deferrals | Production finished before the 16:52 cutoff. |
| 10 failed or truncated calls | 10 failed calls, all truncation-caused invalid JSON | Verified per call in the traces. |
| 4 h 06 min runtime | 14,804.72 s, i.e. 4 h 06 min 45 s (4 h 07 min rounded) | `_run_summary.json` |
