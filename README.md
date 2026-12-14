<div align="center">

# CampaignIQ

**Evidence-grounded marketing intelligence. Deterministic decisions. Local multimodal reasoning.**

[![tests](https://github.com/iostream4YOU/campaigniq/actions/workflows/tests.yml/badge.svg)](https://github.com/iostream4YOU/campaigniq/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![SQLite read-only](https://img.shields.io/badge/evidence-SQLite%20read--only-003B57?logo=sqlite&logoColor=white)
![Ollama](https://img.shields.io/badge/inference-Ollama%20(local)-000000?logo=ollama&logoColor=white)
![Qwen3-VL 4B](https://img.shields.io/badge/model-Qwen3--VL%204B%20Q4__K__M-6D28D9)
![Paid API spend $0](https://img.shields.io/badge/paid%20API%20spend-%240-15803D)

</div>

CampaignIQ decides where a marketing agency should spend each client's remaining budget: which ad variants to fund, in which markets, and how much. It reads the client's request and brief, performance reports, spending limits, completed A/B tests, and the ads' copy, images and video.

The design rule is strict:

- **Python computes every number and enforces every constraint.**
- **A local 4-billion-parameter vision-language model only reads.** It interprets ambiguous instructions, inspects creatives and drafts explanations.
- **No model answer reaches a decision without deterministic grounding.**
- **An independent evaluator re-derives the results** from the raw evidence.

Built for HackerRank Orchestrate (December 2026), "Are the Campaigns Working?". It runs entirely on an 8 GB laptop with no paid APIs.

### Try it in 10 seconds (no dataset needed)

```bash
git clone https://github.com/iostream4YOU/campaigniq.git && cd campaigniq
pip install -r code/requirements.txt
python3 examples/illustrative_allocation.py
```

<details>
<summary><b>What the demo shows</b>: the submitted allocator on synthetic data (click to expand)</summary>
<br/>
<img src="docs/assets/demo.svg" alt="Demo output: the cheaper ad is rejected for an 11% return rate against an 8% limit, the compliant ad is funded, a $600 cap leaves $400 unallocated, and a pending return rate leaves the whole $1,000 unallocated." width="100%"/>

The cheaper ad ($20 per order, 11% returns) is rejected for breaking the 8% return limit, and the compliant ad ($28 per order, 6% returns) receives the budget. A $600 scope cap leaves $400 unallocated. When the compliant ad's return rate is still pending, nothing is funded and the full $1,000 stays unallocated, with reasons.
</details>

## Results at a glance

| | |
|---|---|
| **500 / 500** scored requests answered | **500 / 500** internal numerical checks passed |
| **363 / 500** semantically complete (72.6%) | **37 / 37** worked-example allocations matched |
| **3,469 / 3,471** injected evaluator faults detected | **500 / 500** predictions replayed byte-identically |
| **582** local model calls, 695,300 tokens, about 4 h 7 min | **$0** paid inference API spend (Apple M2, 8 GB) |

> **Internal, not official.** These figures come from the project's own independent evaluator, run on the submitted predictions. They are not HackerRank scores, and no ranking is claimed. [What each number means →](docs/EVALUATION.md#what-these-numbers-mean)

<details>
<summary><b>All verified figures</b></summary>

| Metric | Result | Source |
|---|---|---|
| Scored marketing requests / client campaigns | 500 / 30 | challenge inputs |
| Internal numerical compliance | 500 / 500 | submitted `evaluation.md` (summary in [EVALUATION.md](docs/EVALUATION.md)) |
| Semantic completeness | 363 / 500 (72.6%); 115 open allocation, 22 open explanation | same |
| Worked examples: allocations, unallocated, decision metrics | 37/37, 37/37, 270/270 | same |
| Evidence-reference recall (worked examples) | 719 / 752 (95.6%) | same |
| Worked examples: comparisons, proposed tests, creative recommendations | 2/2, 7/7, 6/7 | same |
| Evaluator mutation tests (submitted version) | 3,469 / 3,471 detected (99.94%), 23 fault types | [rerun report](docs/results/mutation_report_rerun_2026-12-14.md) |
| Unit tests | 51 / 51 with dataset; 49 dataset-independent tests run in CI | [EVALUATION.md](docs/EVALUATION.md#engineering-validation) |
| Recorded-response replay | 500 / 500 identical, 0 differ | [`reproduction_report.json`](code/evaluation/reproduction_report.json) |
| Local model calls | 582 (326 text, 256 vision); 572 succeeded; 10 failed (output truncated) | [`usage_report.md`](code/evaluation/usage_report.md) |
| Tokens | 695,300 (608,671 in, 86,629 out); 352 image inputs; 100 cache hits | same |
| Production run time | 14,805 s (about 4 h 7 min) | same |
| Model and runtime | Qwen3-VL 4B Instruct, Q4_K_M, Ollama 0.40.22, `num_ctx` 4,096 | same |
| Hardware | Apple M2, 8 GB unified memory; peak swap 15.5 GB | same |
| Paid inference API spend | $0 (electricity and hardware not priced) | same |

</details>

## How it works

```mermaid
%%{init: {"flowchart": {"curve": "basis", "nodeSpacing": 28, "rankSpacing": 38, "subGraphTitleMargin": {"top": 4, "bottom": 10}}}}%%
flowchart TB
    subgraph S1["1 · Evidence and analytics: deterministic Python"]
        direction LR
        IN(["Request<br/>+ brief"]):::io --> EV["Evidence at as_of<br/>read-only SQLite"]:::det --> MT["Metrics and<br/>constraints"]:::det --> PV["Provisional<br/>allocation"]:::det
    end
    subgraph S2["2 · Verification of open questions"]
        direction LR
        MD["Media evidence<br/>ffmpeg · OpenCV · OCR"]:::det --> RQ["Requirement<br/>checks"]:::det -- "unresolved" --> VLM["Local Qwen3-VL 4B<br/>schema-bound tasks"]:::llm --> GR["Grounding and<br/>corroboration"]:::grd
    end
    subgraph S3["3 · Decision and independent audit"]
        direction LR
        FA["Final constrained<br/>allocation"]:::grd --> OUT["Plan, citations<br/>and trace"]:::grd --> EVAL["Independent<br/>evaluator"]:::evl
    end
    S1 --> S2 --> S3

    classDef io fill:#F1F5F9,stroke:#64748B,color:#0F172A
    classDef det fill:#DBEAFE,stroke:#2563EB,color:#0F172A
    classDef llm fill:#EDE9FE,stroke:#7C3AED,color:#0F172A
    classDef grd fill:#CCFBF1,stroke:#0D9488,color:#0F172A
    classDef evl fill:#DCFCE7,stroke:#16A34A,color:#0F172A
    style S1 fill:transparent,stroke:#2563EB,stroke-dasharray:4 3
    style S2 fill:transparent,stroke:#7C3AED,stroke-dasharray:4 3
    style S3 fill:transparent,stroke:#0D9488,stroke-dasharray:4 3
```

Each request goes through `plan_case` ([`code/agent/planner.py`](code/agent/planner.py)) in three stages.

1. **Candidates.**
   - `CaseView` reads only evidence reported on or before the request's `as_of` date, and logs every record it hides.
   - `compute_pair_metrics` builds metrics per (ad, scope) pair.
   - A provisional allocation records which dollars each open question puts at stake.
2. **Verification.**
   - Creative restrictions are split into atomic requirements and settled deterministically where possible.
   - Only unresolved requirements and unparsed question sentences go to the local model.
   - A model answer counts only if `grounding.py` and `vision_checks.py` accept it.
3. **Decision.**
   - Pairs whose restriction failed are excluded, and so are pairs still unverified. The held amount is reported.
   - The remaining money goes through `allocate` (greedy by efficiency within every cap), `options.choose` (exhaustive search over fixed booking menus) or `allocate_blocks` (one whole signed block).
   - The evaluator then recomputes every number with its own SQL.

[Full architecture with file and function references →](docs/ARCHITECTURE.md)

### Why not just ask an LLM?

| Concern | LLM-only planner | CampaignIQ |
|---|---|---|
| Arithmetic and caps | generated, unverifiable | computed in Python, recomputed by an independent evaluator |
| Future data | depends on the prompt | every query filtered to `as_of`; hidden record IDs logged |
| Hallucinated evidence | hard to detect | IDs, verbatim quotes, sent tiles, timestamps and numbers validated |
| Uncertain evidence | fluent guesses | pending ≠ zero; unverified creatives hold money, with the amount stated |
| Audit | free text | per-case trace and manifest; byte-identical replay |
| Resources | large hosted model | 4B model on 8 GB, 582 calls, $0 API spend |

This comparison describes design properties. No LLM-only baseline was benchmarked.

## What the model adds: an ablation

The submitted code and evaluator were run again with no model configured, and the result was compared with the submitted hybrid run.

<img src="docs/assets/ablation.svg" alt="Stacked bars: deterministic only 312 complete, 92 open allocation, 96 open explanation; hybrid 363 complete, 115 open allocation, 22 open explanation." width="100%"/>

| Same code, same evaluator | Deterministic only | With local LLM |
|---|---:|---:|
| Numerical PASS | 500 | 500 |
| Semantic COMPLETE | 312 (62.4%) | **363 (72.6%)** |
| OPEN_ALLOCATION | 92 | 115 |
| OPEN_EXPLANATION | 96 | **22** |
| Total allocated (of $70,136) | $57,404 | $57,568 |
| Held for unverified creative restrictions | $5,979 | $5,569 |

- **The deterministic engine alone passes every numerical check.** The model's contribution is semantic: +51 complete cases, which is +10.2 percentage points or 16.3% relative. Most of those gains are creative recommendations, test designs and explanations.
- **The model moved money in only 3 of 500 cases.** Corroborated vision checks released $150 and $130. In the third case, one model interpretation withdrew $116, which appears to be an **over-exclusion**.
- **OPEN_ALLOCATION rose from 92 to 115** because in 27 cases the model flagged a sentence as allocation-relevant without resolving it.

[Method and case-by-case transitions →](docs/EVALUATION.md#with-and-without-the-model-measured-2026-12-14)

## How a candidate is decided

```mermaid
%%{init: {"flowchart": {"curve": "basis", "nodeSpacing": 22, "rankSpacing": 30}}}%%
flowchart TD
    C(["Candidate: one ad in one scope"]):::io --> QX{{"Excluded by a<br/>question sentence?"}}:::det
    QX -- yes --> X1["Not funded"]:::stop
    QX -- no --> CR{{"Creative restriction<br/>at the cutoff"}}:::grd
    CR -- failed --> X2["Not funded"]:::stop
    CR -- unresolved --> H["Held for verification<br/>amount reported"]:::hold
    CR -- "satisfied or none" --> MODE{{"Allocation mode<br/>stated in the request"}}:::det
    MODE -- "fixed booking menu" --> MENU["options.choose<br/>whole options, every combination,<br/>caps + projected secondary"]:::det
    MODE -- "one complete block" --> BLK["allocate_blocks<br/>one signed block, whole or none"]:::det
    MODE -- "standard" --> G1{{"Eligible scope, primary<br/>metric confirmed?"}}:::det
    G1 -- no --> X3["Not funded"]:::stop
    G1 -- yes --> G2{{"Secondary metric confirmed,<br/>full window, within limit?"}}:::det
    G2 -- "misses limit" --> X4["Not funded"]:::stop
    G2 -- "pending, partial or<br/>not the exact metric" --> X5["Not funded<br/>(pending is not zero)"]:::hold
    G2 -- yes --> G3{{"Minimum outcomes,<br/>positive net value, cap > 0?"}}:::det
    G3 -- no --> X6["Not funded"]:::stop
    G3 -- yes --> RANK["allocate: rank by efficiency,<br/>fund up to the tightest cap"]:::grd
    MENU --> LEFT(["Budget left = unallocated_budget_usd,<br/>with reasons"]):::evl
    BLK --> LEFT
    RANK --> LEFT

    classDef io fill:#F1F5F9,stroke:#64748B,color:#0F172A
    classDef det fill:#DBEAFE,stroke:#2563EB,color:#0F172A
    classDef grd fill:#CCFBF1,stroke:#0D9488,color:#0F172A
    classDef evl fill:#DCFCE7,stroke:#16A34A,color:#0F172A
    classDef stop fill:#FEE2E2,stroke:#B91C1C,color:#0F172A
    classDef hold fill:#FEF3C7,stroke:#B45309,color:#0F172A
```

The secondary-metric check is per (ad, scope) pair. An ad that breaks the return limit in one market can still be funded in another market where it passes.

The tightest cap is the smallest of:
- the remaining budget;
- the scope cap;
- the latest ad limit published and effective by the cutoff;
- remaining capacity × cost per outcome;
- any shared cap.

Greedy-by-efficiency is not claimed to be globally optimal when caps interact. Only fixed menus are searched exhaustively.

## Engineering highlights

| Problem | Approach | Where |
|---|---|---|
| Temporal leakage | All databases attached read-only; every query filtered to `as_of`, with hidden IDs logged | `store.py`: `EvidenceStore`, `CaseView` |
| Revised reports | Latest snapshot per delivery, never summed; operational exports yield to signed reconciliations | `metrics.py`: `_latest`, `compute_pair_metrics` |
| Pending vs zero | `NULL` with a settlement date is *pending*; a measured `0` stays `0`; the limit is checked only on confirmed, full-window, exact-metric data | `metrics.py` |
| Hard constraints | Scope, ad, capacity and shared caps; minimum outcomes; net value; whole-option menus; signed blocks | `allocate.py`, `options.py`, `constraints.py` |
| Creative restrictions | Atomic requirements checked against ad fields, the played window and OCR boxes; unverified means not funded | `creative_requirements.py`: `decompose`, `verify` |
| Visual claims | Numbered tiles with provenance; a "satisfied" verdict needs corroboration from OCR and a requirement-free frame description | `vision_checks.py`: `verify_pair`, `describe_frame` |
| Audio | Silence and level measured with ffmpeg; speech is never assumed | `audio_checks.py` |
| A/B evidence | Contaminated refill deliveries excluded; causal credit only for single-element, clean tests | `comparisons.py`: `analyze` |
| Model output | Schema-bound tasks; IDs, quotes, tiles, timestamps and numbers validated; truncation retried once | `tasks.py`: `run_task`, `grounding.py` |
| Inference budget | Digest-keyed cache, shared asset-level answers, case ordering and admission gates | `inference/gateway.py`: `InferenceGateway.complete` |
| Trust in results | Evaluator with independent SQL, mutation-tested; recorded-response replay | `evaluation/`, `tools/reproduce.py` |

[Rationale and trade-offs for each decision →](docs/ENGINEERING_DECISIONS.md)

## Running it

| Goal | Command | Needs |
|---|---|---|
| Synthetic demo | `python3 examples/illustrative_allocation.py` | nothing else |
| Dataset-independent tests | `cd code && python3 -m unittest tests.test_grounding tests.test_quality_phase tests.test_inference_layer.LocalOnly tests.test_inference_layer.CacheScope` | nothing else |
| All 500 requests, deterministic | `python3 code/main.py` (or `--split sample`, `--cases case_12`) | challenge `dataset/` |
| Evaluator / mutation tests | `python3 code/evaluation/main.py` / `python3 code/evaluation/mutations.py` | dataset + a run's output and traces |
| With the local model | `sh code/tools/start_local_model.sh` then `python3 code/main.py --inference-config code/config/inference.local.json` | dataset, Ollama, `qwen3-vl:4b-instruct` |
| Replay the submitted run | `python3 code/tools/reproduce.py --out output.csv` | dataset + the submitted scored traces |

Requirements: Python 3.12, plus `tesseract` 5.x and `ffmpeg` 7.x for media analysis. The challenge inputs are **not redistributed**. Obtain them through the [official challenge repository](https://github.com/interviewstreet/hackerrank-orchestrate-december26) under its terms, and place `dataset/` at the repository root. Every option and decision rule is documented in the submission's own [`code/README.md`](code/README.md).

**Reproducibility.** Replaying recorded responses reproduced all 500 submitted rows byte for byte, with zero model calls. A fresh model run uses the same decoding settings, but it can differ if the model build, OCR build or timing differ. [Details →](docs/REPRODUCIBILITY.md)

## Known limitations

- **137 cases are not semantically complete**: 115 hold money behind unresolved requirements and 22 have incomplete explanations.
- **Caution has a cost.** $12,568 of $70,136 (17.9%) stayed unallocated, $5,569 of it held for creative verification. Its opportunity cost was not quantified.
- **The model is small.** It scored 12/21 on hand-checked probes. 10 calls failed when their output was truncated, and one interpretation withdrew $116, which looks like a misreading.
- **Resources were tight.** On an 8 GB machine, swap peaked at 15.5 GB. Admission gates deferred 223 lower-priority calls to deterministic fallbacks.
- **The evaluator cannot see.** It verifies grounding and corroboration, not visual meaning. Mutation testing missed 2 of 3,471 faults (causal credit on confounded tests).

[All limitations and future work →](docs/LIMITATIONS.md)

## Documentation

| Document | Contents |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Layer-by-layer walkthrough with module and function references |
| [Evaluation](docs/EVALUATION.md) | Method, results, ablation, mutation tests, inference usage, corrected figures |
| [Reproducibility](docs/REPRODUCIBILITY.md) | Replay vs fresh inference; what each needs; artifact hashes |
| [Engineering decisions](docs/ENGINEERING_DECISIONS.md) | Why each design choice was made, what it cost, and development history |
| [Limitations](docs/LIMITATIONS.md) | Known weaknesses and future work |
| [Examples](docs/EXAMPLES.md) | Synthetic allocation, output row shape, trace outline, grounding rules |
| [Release manifest](docs/RELEASE_MANIFEST.md) | What is and is not in this repository, and why |

## Repository structure

```text
campaigniq/
├── code/                  # the submitted solution, byte-identical to the submitted code.zip (traces excluded)
│   ├── main.py            # entry point: plans every request, writes output.csv and per-case traces
│   ├── agent/             # planner, evidence store, metrics, allocation, media analysis, grounding
│   │   └── inference/     # gateway (cache, admission, usage), Ollama, null and fixture providers
│   ├── evaluation/        # independent evaluator, checks, mutation tests, model-selection probes, reports
│   ├── tools/             # production runner, replay tool, local model scripts
│   ├── tests/             # 51 unit tests
│   └── config/            # inference configurations; recorded request keys for replay
├── docs/                  # architecture, evaluation, reproducibility, decisions, limitations, examples
│   ├── assets/            # figures and the script that builds them
│   └── results/           # mutation-test rerun on the submitted version
├── examples/              # synthetic, dataset-free demo
└── .github/workflows/     # CI: dataset-independent tests and the demo
```

## About this project

**Competition.** CampaignIQ was built for HackerRank Orchestrate, December 2026, "Are the Campaigns Working?": 500 scored requests across 30 synthetic client campaigns, plus 37 worked examples. The submission was finalised for the 13 December 2026 deadline. This repository is a portfolio release prepared afterwards from the submitted archive. The `code/` directory is unchanged from what was submitted.

**AI-assisted development.** This project demonstrates directing AI coding agents to build and validate a reliable system.

- **My role:**
  - set the requirements and constraints (local inference only, $0 paid spend, conservative handling of uncertain evidence, honest reporting);
  - made the architecture and resource trade-offs, including summary routing and the production schedule;
  - reviewed results and coordinated testing across two agents;
  - supervised the production run, reviewed the submission and prepared this release.
- **Claude Code (Anthropic, Claude Opus 5.5)** wrote most of the implementation: the deterministic core, inference layer, media analysis, grounding, evaluator, mutation tests, benchmarks and quality iterations. It also handled production supervision, replay validation and release preparation.
- **OpenAI Codex** took over when Claude Code hit a usage limit on the final day. It added corroboration of model-reported violations, configured the deadline-aware production schedule, launched the production run, and wrote the first packaging and transcript-export scripts.

The code was generated or co-written by AI agents, not hand-written line by line. Confidence in it rests on independent evaluation, mutation testing, worked-example regression and byte-identical replay.

**Attribution and licence.** The challenge, its problem statement, dataset and media belong to HackerRank and their respective owners, and none of them are redistributed here. No open-source licence has been granted yet. See [NOTICE.md](NOTICE.md).
