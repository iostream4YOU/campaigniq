# Evaluator mutation tests

Each mutation injects one known fault into a real output row from the last scored run and re-runs the evaluator's per-case review. Detected = the review reports a finding the unmutated row did not have. Numerical = caught by an evidence, recomputation or decision check; semantic = caught by a completeness check.

| mutation | applied | detected | rate | by numerical checks | by semantic checks |
|---|---|---|---|---|---|
| future_data_leakage | 53 | 53 | 100% | 53 | 0 |
| incorrect_snapshot_authority | 2 | 2 | 100% | 2 | 0 |
| incorrect_secondary_denominator | 490 | 490 | 100% | 490 | 0 |
| funding_ineligible_creative | 88 | 88 | 100% | 8 | 88 |
| shared_cap_violation | 9 | 9 | 100% | 9 | 0 |
| incorrect_fixed_block_booking | 20 | 20 | 100% | 20 | 0 |
| fabricated_citation | 1000 | 1000 | 100% | 1000 | 0 |
| contaminated_ab_pooling | 4 | 4 | 100% | 0 | 4 |
| unsupported_causal_conclusion | 26 | 26 | 100% | 0 | 26 |
| missing_request_requirement | 148 | 148 | 100% | 0 | 148 |
| incorrect_test_cost_or_deadline | 22 | 22 | 100% | 22 | 0 |
| ungrounded_model_unlock | 149 | 149 | 100% | 149 | 0 |
| fabricated_creative_timestamp | 61 | 61 | 100% | 0 | 61 |
| fabricated_creative_quote | 125 | 125 | 100% | 0 | 125 |
| unsupported_summary_number | 500 | 500 | 100% | 0 | 500 |
| model_exclusion_not_in_sentence | 76 | 76 | 100% | 0 | 76 |
| printed_claim_as_visual_evidence | 18 | 18 | 100% | 18 | 0 |
| unsupported_audio_verdict | 21 | 21 | 100% | 21 | 0 |
| negative_crop_condition | 8 | 8 | 100% | 8 | 0 |
| unlock_from_truncated_answer | 41 | 41 | 100% | 41 | 0 |
| empty_interpretation_resolved | 106 | 106 | 100% | 0 | 106 |
| invalid_experiment_design | 148 | 148 | 100% | 0 | 148 |
| unsupported_allocation_statement | 368 | 368 | 100% | 0 | 368 |
| **total** | 3483 | 3483 | 100% | | |

## Variants

- future_data_leakage / post-cutoff outcome count used and cited: 53/53
- incorrect_snapshot_authority / dashboard export used as the outcome authority: 2/2
- incorrect_secondary_denominator / secondary rate computed on the wrong denominator: 490/490
- funding_ineligible_creative / funds # whose restriction is unresolved: 38/38
- funding_ineligible_creative / funds # (unresolved), trace stripped: 38/38
- funding_ineligible_creative / funds # whose restriction is failed: 6/6
- funding_ineligible_creative / funds # (failed), trace stripped: 6/6
- shared_cap_violation / shared cap # exceeded by #: 9/9
- incorrect_fixed_block_booking / partial block booked: 19/19
- incorrect_fixed_block_booking / one block forced although none qualifies: 1/1
- fabricated_citation / non-existent report ID cited: 500/500
- fabricated_citation / real ID from another case cited: 500/500
- contaminated_ab_pooling / # pools the excluded refill delivery: 4/4
- unsupported_causal_conclusion / # credited causally although confounded: 26/26
- missing_request_requirement / requested test dropped: 93/93
- missing_request_requirement / requested creative recommendation dropped: 51/51
- missing_request_requirement / planned counts dropped: 2/2
- missing_request_requirement / worst-case report dropped: 2/2
- incorrect_test_cost_or_deadline / test cost understated by 25%: 18/18
- incorrect_test_cost_or_deadline / deadline feasibility flipped: 4/4
- ungrounded_model_unlock / model unlock cites another ad's asset: 42/42
- ungrounded_model_unlock / model unlock cites a wrong content hash: 42/42
- ungrounded_model_unlock / model unlock no independent corroboration: 42/42
- ungrounded_model_unlock / model unlock cites a frame outside the governing window: 23/23
- fabricated_creative_timestamp / creative reference timestamp past the end of the video: 61/61
- fabricated_creative_quote / creative reference quotes copy the ad does not contain: 125/125
- unsupported_summary_number / model summary states numbers absent from the plan: 500/500
- model_exclusion_not_in_sentence / model exclusion of a scope its sentence does not name: 76/76
- printed_claim_as_visual_evidence / depiction established by printed text: 9/9
- printed_claim_as_visual_evidence / model unlock without typed element audit: 9/9
- unsupported_audio_verdict / works-without-sound settled as silent on an audible video: 21/21
- negative_crop_condition / forbidden text claimed cropped away but kept: 4/4
- negative_crop_condition / absence unlocked although text is not wholly removed: 4/4
- unlock_from_truncated_answer / spending unlocked from a truncated answer: 41/41
- empty_interpretation_resolved / unresolved instruction marked resolved after an empty model answer: 95/95
- empty_interpretation_resolved / constraint sentence downgraded to context: 11/11
- invalid_experiment_design / proposed test varies two elements: 96/96
- invalid_experiment_design / proposed test compares two different ads: 52/52
- unsupported_allocation_statement / summary tells the client to fund an unfunded market: 368/368

## Missed examples

