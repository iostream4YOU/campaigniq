# Examples

All examples here are **synthetic**. No challenge request, record, media file or prediction is reproduced.

## 1. Allocation under a secondary limit, a cap and pending data

[`examples/illustrative_allocation.py`](../examples/illustrative_allocation.py) builds `PairMetrics` for two ads by hand and runs the submitted `agent.allocate.allocate`. No dataset is needed. Scenario 1 (cheaper ad over the 8% return limit) is explained in the [README](../README.md#try-it-in-10-seconds-no-dataset-needed).

Scenario 2 adds a $600 scope cap: ad_B gets $600 and $400 is returned as unallocated. Scenario 3 makes ad_B's return rate pending: neither ad is fundable, so the whole $1,000 is unallocated.

```bash
python3 examples/illustrative_allocation.py
```

<img src="assets/demo.svg" alt="Excerpt of the example output" width="100%"/>

The figure is an excerpt of the real output. [`docs/assets/build_assets.py`](assets/build_assets.py) captures it by running the example.

The script reproduces the two halves of the real computation separately. In the real pipeline, `metrics.compute_pair_metrics` fills `PairMetrics` from cutoff-filtered SQLite rows and sets `meets_limit` only on confirmed, full-window data. The script sets the same fields directly, applying the same `rate <= limit` comparison.

## 2. Shape of one output row

Here is the output contract in the column order `paths.OUTPUT_HEADER` defines, filled with the synthetic scenario 1. The `decision_metrics_json` entry has the structure `planner._metric_entry` produces. The `evidence_refs_json` and `rationale` values are illustrative.

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

```json
{
  "case_id": "example_1",
  "allocations_json": [
    {"ad_variant_id": "ad_B", "scope": {"scope_id": "scope_example"}, "allocation_usd": 1000}
  ],
  "unallocated_budget_usd": 0,
  "decision_metrics_json": [
    {"ad_variant_id": "ad_A", "scope": {"scope_id": "scope_example"}, "spend_usd": 2000, "qualifying_outcomes": 100,
     "primary": {"name": "cost_per_outcome", "value": 20.0, "unit": "USD", "status": "confirmed"},
     "secondary": {"name": "return_rate", "value": 11.0, "unit": "percent", "status": "confirmed",
                   "operator": "<=", "limit": 8.0, "meets_limit": false}},
    {"ad_variant_id": "ad_B", "scope": {"scope_id": "scope_example"}, "spend_usd": 2800, "qualifying_outcomes": 100,
     "primary": {"name": "cost_per_outcome", "value": 28.0, "unit": "USD", "status": "confirmed"},
     "secondary": {"name": "return_rate", "value": 6.0, "unit": "percent", "status": "confirmed",
                   "operator": "<=", "limit": 8.0, "meets_limit": true}}
  ],
  "creative_recommendations_json": [],
  "comparisons_json": [],
  "evidence_refs_json": [{"source_id": "example_1", "detail": "Lower cost per fulfilled order. $1000 to place; return rate <= 8%. Evidence cutoff 2026-01-31."},
                         {"source_id": "delivery_ad_B", "detail": "ad_B in Example City: $2800 spend, 100 fulfilled orders, 6 returns."}],
  "rationale": "Fund ad_B: $28.00 per fulfilled order with returns at 6.0%, inside the 8% limit. ad_A is cheaper at $20.00 but returns 11.0%, so it is not funded."
}
```

In `output.csv` each `_json` column holds a single-line JSON array. A pending value is `null` and a measured zero is `0`. The challenge's field guide defines the full set of keys; this release does not redistribute it.

## 3. A trace, in outline

Every case writes a trace (`code/traces/<split>/<case_id>.json`). Its top-level keys, from the submitted traces:

```text
allocations, brief, candidates, capabilities, case_id, comparisons_analysis, constraints,
creative_checks, creative_policy, held_for_verification_usd, if_unverified_restrictions_pass,
inference, interpretation, manifest, manifest_summary, option_menu, output_row, pairs,
peer_checks, played_by_delivery, provisional_allocation, reference_checks, request, retrieval,
run_fingerprint, summary_route, test_feasibility, unallocated_budget_usd, usage_delta,
validation, video_segments, worst_case_bound, zero_settled_rule
```

The keys the evaluator relies on most:

- **`retrieval`:** every evidence query, with the IDs returned and the IDs hidden by the cutoff.
- **`candidates`:** fundability and reasons per pair, as in the example output above.
- **`provisional_allocation`, `if_unverified_restrictions_pass`:** the money at stake behind open questions.
- **`inference`:** every model call in order: task, status (`ok`, `deferred_policy`, `model_failed`), tokens, images, the answer, and any recovery.
- **`manifest`:** each semantic requirement, how it was settled, and whether it affects allocation or explanation.

## 4. Grounding in action (synthetic)

| Model proposal | Validator | Outcome |
|---|---|---|
| Recommendation quoting "Free returns for 60 days" when the ad copy says "Free returns for 30 days" | `grounding.creative_rec` (uses `verbatim`) | quote dropped; the whole proposal is rejected if it cites no sent tile either |
| Recommendation citing tile 7 when tiles 1–6 were sent | `grounding.creative_rec` | rejected: tile not sent |
| Summary saying "cost per order fell to $18" when no fact contains 18 | `grounding.numbers_traced` | rejected: untraced number |
| Summary saying "fund Denver" when Denver received $0 | `grounding.allocation_contradictions` | rejected: contradicts the allocation |
| Vision verdict "price legible: satisfied", with OCR of the cited region containing the price and a requirement-free description mentioning it | `vision_checks` corroboration | accepted: the held money can be released |

These rows illustrate rules enforced by the named functions. The unit tests in [`code/tests/`](../code/tests/) cover them with their own fixtures.
