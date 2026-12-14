# Evaluator mutation tests

Each mutation injects one known fault into a real output row from the last scored run and re-runs the evaluator's per-case review. Detected = the review reports a finding the unmutated row did not have. Numerical = caught by an evidence, recomputation or decision check; semantic = caught by a completeness check.

| mutation | applied | detected | rate | by numerical checks | by semantic checks |
|---|---|---|---|---|---|
| future_data_leakage | 53 | 53 | 100% | 53 | 0 |
| incorrect_snapshot_authority | 2 | 2 | 100% | 2 | 0 |
| incorrect_secondary_denominator | 490 | 490 | 100% | 490 | 0 |
| funding_ineligible_creative | 86 | 86 | 100% | 10 | 86 |
| shared_cap_violation | 9 | 9 | 100% | 9 | 0 |
| incorrect_fixed_block_booking | 19 | 19 | 100% | 19 | 0 |
| fabricated_citation | 1000 | 1000 | 100% | 1000 | 0 |
| contaminated_ab_pooling | 4 | 4 | 100% | 0 | 4 |
| unsupported_causal_conclusion | 28 | 26 | 93% | 0 | 26 |
| missing_request_requirement | 148 | 148 | 100% | 0 | 148 |
| incorrect_test_cost_or_deadline | 22 | 22 | 100% | 22 | 0 |
| ungrounded_model_unlock | 146 | 146 | 100% | 146 | 0 |
| fabricated_creative_timestamp | 61 | 61 | 100% | 0 | 61 |
| fabricated_creative_quote | 125 | 125 | 100% | 0 | 125 |
| unsupported_summary_number | 500 | 500 | 100% | 0 | 500 |
| model_exclusion_not_in_sentence | 76 | 76 | 100% | 0 | 76 |
| printed_claim_as_visual_evidence | 16 | 16 | 100% | 16 | 0 |
| unsupported_audio_verdict | 22 | 22 | 100% | 22 | 0 |
| negative_crop_condition | 8 | 8 | 100% | 8 | 0 |
| unlock_from_truncated_answer | 41 | 41 | 100% | 41 | 0 |
| empty_interpretation_resolved | 99 | 99 | 100% | 0 | 99 |
| invalid_experiment_design | 148 | 148 | 100% | 0 | 148 |
| unsupported_allocation_statement | 368 | 368 | 100% | 0 | 368 |
| **total** | 3471 | 3469 | 100% | | |

## Variants

- future_data_leakage / post-cutoff outcome count used and cited: 53/53
- incorrect_snapshot_authority / dashboard export used as the outcome authority: 2/2
- incorrect_secondary_denominator / secondary rate computed on the wrong denominator: 490/490
- funding_ineligible_creative / funds # whose restriction is unresolved: 36/36
- funding_ineligible_creative / funds # (unresolved), trace stripped: 36/36
- funding_ineligible_creative / funds # whose restriction is failed: 7/7
- funding_ineligible_creative / funds # (failed), trace stripped: 7/7
- shared_cap_violation / shared cap # exceeded by #: 9/9
- incorrect_fixed_block_booking / partial block booked: 18/18
- incorrect_fixed_block_booking / one block forced although none qualifies: 1/1
- fabricated_citation / non-existent report ID cited: 500/500
- fabricated_citation / real ID from another case cited: 500/500
- contaminated_ab_pooling / # pools the excluded refill delivery: 4/4
- unsupported_causal_conclusion / # credited causally although confounded: 26/28
- missing_request_requirement / requested test dropped: 93/93
- missing_request_requirement / requested creative recommendation dropped: 51/51
- missing_request_requirement / planned counts dropped: 2/2
- missing_request_requirement / worst-case report dropped: 2/2
- incorrect_test_cost_or_deadline / test cost understated by 25%: 18/18
- incorrect_test_cost_or_deadline / deadline feasibility flipped: 4/4
- ungrounded_model_unlock / model unlock cites another ad's asset: 41/41
- ungrounded_model_unlock / model unlock cites a wrong content hash: 41/41
- ungrounded_model_unlock / model unlock no independent corroboration: 41/41
- ungrounded_model_unlock / model unlock cites a frame outside the governing window: 23/23
- fabricated_creative_timestamp / creative reference timestamp past the end of the video: 61/61
- fabricated_creative_quote / creative reference quotes copy the ad does not contain: 125/125
- unsupported_summary_number / model summary states numbers absent from the plan: 500/500
- model_exclusion_not_in_sentence / model exclusion of a scope its sentence does not name: 76/76
- printed_claim_as_visual_evidence / depiction established by printed text: 8/8
- printed_claim_as_visual_evidence / model unlock without typed element audit: 8/8
- unsupported_audio_verdict / works-without-sound settled as silent on an audible video: 22/22
- negative_crop_condition / forbidden text claimed cropped away but kept: 4/4
- negative_crop_condition / absence unlocked although text is not wholly removed: 4/4
- unlock_from_truncated_answer / spending unlocked from a truncated answer: 41/41
- empty_interpretation_resolved / unresolved instruction marked resolved after an empty model answer: 90/90
- empty_interpretation_resolved / constraint sentence downgraded to context: 9/9
- invalid_experiment_design / proposed test varies two elements: 96/96
- invalid_experiment_design / proposed test compares two different ads: 52/52
- unsupported_allocation_statement / summary tells the client to fund an unfunded market: 368/368

## Missed examples

- unsupported_causal_conclusion: case_241: ab-test_241 credited causally although confounded
- unsupported_causal_conclusion: case_579: ab-test_579 credited causally although confounded
