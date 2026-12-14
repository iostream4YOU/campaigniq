# Usage report

Run: `output.csv`, split `scored`, 500 requests, 14804.72 s wall clock. Run fingerprint `9f2c56187ac1af2f`.

## Models

| role | provider | server | model | digest | quantization | parameters |
|---|---|---|---|---|---|---|
| text | ollama (local, 127.0.0.1) | 0.40.22 | qwen3-vl:4b-instruct | 84f7ed8042fa7cdbd902f7dcb7d0370e032095047cc3244179f263b77b5bc318 | Q4_K_M | 4.0B |
| vision | ollama (local, 127.0.0.1) | 0.40.22 | qwen3-vl:4b-instruct | 84f7ed8042fa7cdbd902f7dcb7d0370e032095047cc3244179f263b77b5bc318 | Q4_K_M | 4.0B |

## Calls and tokens

Token counts are the server's own `prompt_eval_count` (input, images included) and `eval_count` (output) for every attempt, failed attempts included. Cache hits are answers re-read from the on-disk cache; their tokens are listed apart and not added to the totals.

| role | provider | model | real inference | calls | succeeded | failed | cache hits | images | input tokens | output tokens | cache-hit tokens (in/out) | wall s | cost (USD) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| text | OllamaProvider | qwen3-vl:4b-instruct | yes | 326 | 319 | 7 | 30 | 0 | 136009 | 40609 | 10585/2735 | 4445 | 0.0000 |
| vision | OllamaProvider | qwen3-vl:4b-instruct | yes | 256 | 253 | 3 | 70 | 352 | 472662 | 46020 | 89031/10686 | 10003 | 0.0000 |

Cache misses sent for inference in this process: 582. Transport retries: 0. Resumed cases: 0.

## Totals (real local inference only)

- Model calls: 582 (572 succeeded, 10 failed after bounded retries; 100 further answers served from cache)
- Total tokens: 695300 (input 608671, output 86629); image inputs on successful fresh calls: 352
- Average tokens per request: 1390.6 over 500 requests
- Model time: 14449 s (28.9 s per request)
- API cost: $0.0000 total, $0.000000 per request. The models run locally through Ollama with open weights; no API, cloud model or paid service was called and no credential was used.
- Not priced: the local machine's electricity and hardware wear (Apple M2, 8 GB unified memory).

## By task

| task | role | calls | succeeded | failed | cache hits | images | input tokens | output tokens | wall s |
|---|---|---|---|---|---|---|---|---|---|
| creative_recommendation | text | 85 | 85 | 0 | 1 | 118 | 163766 | 13749 | 2210 |
| describe_frame | vision | 63 | 61 | 2 | 62 | 61 | 73058 | 10168 | 2118 |
| establish_elements | text | 58 | 58 | 0 | 4 | 0 | 28314 | 12676 | 1378 |
| interpret_sentences | text | 97 | 90 | 7 | 3 | 0 | 53029 | 15288 | 1659 |
| name_arm_difference | vision | 14 | 14 | 0 | 2 | 28 | 32942 | 1952 | 538 |
| peer_idea | vision | 23 | 23 | 0 | 3 | 23 | 30794 | 2490 | 438 |
| plan_summary | text | 100 | 100 | 0 | 18 | 0 | 26822 | 5522 | 620 |
| test_design | text | 56 | 56 | 0 | 4 | 0 | 25352 | 5646 | 655 |
| verify_copy_requirement | text | 11 | 11 | 0 | 0 | 0 | 1365 | 1035 | 96 |
| verify_requirements | vision | 75 | 74 | 1 | 3 | 122 | 173229 | 18103 | 4737 |

## Memory

582 samples during model calls: total 8.0 GB, minimum available 0.38 GB, peak used 95.2%, peak swap 15.54 GB, peak Ollama process RSS 3.49 GB.

## Deferred steps

Requests deferred by the production policy or an unavailable provider. Token figures are estimates of the requests that would have been sent, not usage.

| task | role | calls | unique requests | images | est. input tokens | est. output tokens |
|---|---|---|---|---|---|---|
| creative_recommendation | vision | 18 | 16 | 32 | 36826 | 5400 |
| plan_summary | text | 169 | 160 | 0 | 79833 | 27040 |
| test_design | text | 36 | 36 | 0 | 29890 | 9360 |

Scored traces record 10 truncated responses, 8 explicit output-cap retries, 4 image inputs on failed tasks, and 223 deadline-policy deferrals.
