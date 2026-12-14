# Limitations

These limits come from the submitted implementation and its measured results. None of the improvements listed at the end are implemented in this release.

## Results

- **Not every case is semantically complete.** 137 of 500 cases pass the numerical checks but still have open items:
  - 115 `OPEN_ALLOCATION`: an unresolved item, usually a creative restriction or a question sentence, could change the money, so the plan holds it;
  - 22 `OPEN_EXPLANATION`: the allocation is settled, but a recommendation, test design or wording is incomplete.
- **Internal is not official.** 500/500 numerical compliance means consistency with the evidence and rules as this project's evaluator reads them. It does not mean 100% agreement with HackerRank's answers, and no official score is reported here.
- **The worked-example match is not a held-out test.** The 37 sample plans guided development.

## Conservative decisions

- **Unverified creative restrictions block funding.** Under the `strict` policy, a pair whose governing restriction is unresolved is not funded. In the submitted run, $5,569 was held for verification.
- **Pending or partial reporting withholds budget.** A pending secondary metric, a window shorter than the metric's definition, or a related metric with a different denominator makes the pair unfundable. In total, $12,568 of $70,136 (17.9%) was unallocated. The run did not quantify how much of this was withheld specifically because of pending secondary metrics, or what that caution cost the client.
- **The greedy allocator is not provably optimal.** Funding by efficiency within caps is optimal for one shared budget with linear returns. With overlapping scope, ad and shared caps it is a heuristic. Only fixed booking menus are searched exhaustively.

## The local model

- **Small models miss and misread.** On 21 hand-checked probes, Qwen3-VL 4B was correct 12 times (2B: 10). It did poorly on A/B, peer and video probes.
- **One interpretation error reached the money.** In one case, the model read a sentence that allowed one of two bookings in a market as excluding both. The grounding rule accepted the exclusion because it was tied to that sentence, so $116 that the deterministic run funded was withheld. Grounding checks that an exclusion is *anchored* in a sentence, not that it is the *right* reading.
- **Reclassification without resolution.** In 27 cases the model marked a question sentence as allocation-relevant without resolving it. That raises `OPEN_ALLOCATION` from 92 to 115 compared with the no-model run.
- **Truncation and failures.** 10 of 582 calls failed because output was cut at the `num_predict` limit, even after retry. The affected tasks fell back to deterministic defaults.
- **Audio is measured, not understood.** There is no speech recognition. Requirements about what is said stay unresolved unless the window is silent.

## Production constraints

- **Memory pressure.** On an 8 GB Apple M2, peak memory use was 95.2%, minimum free memory 0.38 GB and peak swap 15.54 GB. Latency per vision verification often exceeded a minute.
- **Scheduled deferrals.** 223 calls (169 summaries, 36 test designs, 18 recommendations) were withheld by admission gates and replaced by deterministic fallbacks. Several of the 22 `OPEN_EXPLANATION` cases are among these.
- **Ordering affects coverage.** The production `case_order` decided which cases got model attention early. A different order or faster hardware would give different coverage.

## Evaluation and reproducibility

- **The evaluator cannot see.** It checks that visual claims are grounded in sent tiles, OCR and independent descriptions. It cannot judge whether an image actually satisfies a requirement.
- **Mutation testing is finite.** 3,469 of 3,471 injected faults were detected. The two misses were causal credit on confounded comparisons. Faults outside the 23 types were not tested.
- **Replay proves determinism, not quality.** 500/500 identical rows show the predictions follow from the code, data and recorded outputs. They say nothing about whether the decisions are optimal.
- **This repository cannot run the full benchmark on its own.** The dataset, media and scored traces are not redistributed. Without them, only the dataset-free tests and the synthetic example run.
- **The source is tuned to the challenge.** Constraint patterns follow the challenge's question templates, so new request phrasings would need new patterns or more model interpretation.

## Future work (not implemented)

- Confidence-bound allocation (for example, funding on an upper bound of a pending rate) where a client's rules permit it.
- Counterfactual evaluation of withheld budget: what the held money would have bought, and at what risk.
- Better visual grounding (region-level detection and stronger OCR), and an independent visual evaluator.
- Calibrated uncertainty for model verdicts instead of three-way labels.
- Routing models by measured value per call, including when a larger model is worth its cost.
- Attributing each inference failure or deferral to the decisions it affected.
- Benchmarking context size, quantisation and output caps against memory and accuracy.
- Automated regression on a synthetic, redistributable dataset.
