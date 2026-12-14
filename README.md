# CampaignIQ

**An evidence-grounded, local-first multimodal agent that decides where marketing budgets go and shows its work.**

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![SQLite](https://img.shields.io/badge/evidence-SQLite%20(read--only)-003B57?logo=sqlite&logoColor=white)
![Ollama](https://img.shields.io/badge/local%20LLM-Ollama%200.40-000000)
![Qwen3-VL 4B](https://img.shields.io/badge/model-Qwen3--VL%204B%20Q4__K__M-6E56CF)
![Paid API spend](https://img.shields.io/badge/paid%20API%20spend-%240-2E7D32)

CampaignIQ is my solution to **HackerRank Orchestrate (December 2026), "Are the Campaigns Working?"**. The agent reads a client's request, the campaign brief, delivery and outcome reports, spending limits, completed A/B tests and the ads' copy, images and video. It then decides which ad variants to fund, in which markets, and how much to spend.

Python computes every number and enforces every constraint. A 4-billion-parameter vision-language model runs on a laptop and only reads text and media, never doing the arithmetic. Every model answer must pass deterministic grounding checks before it can change a decision. An independent evaluator then re-derives the results from the raw evidence.

### Verified results at a glance

| | Result | Source |
|---|---|---|
| Scored requests answered | **500 / 500**, one plan per request, contract-valid | [`code/evaluation/usage_report.md`](code/evaluation/usage_report.md) |
| Internal numerical compliance | **500 / 500 PASS** (cutoffs, citations, recomputed metrics, caps, budget reconciliation) | [Evaluation](docs/EVALUATION.md) |
| Internal semantic completeness | **363 / 500 complete (72.6%)**; 137 pass the numerical checks with open items | [Evaluation](docs/EVALUATION.md) |
| Worked-example regression (37 official samples) | **37/37** allocations, **270/270** decision metrics, 719/752 evidence references | [Evaluation](docs/EVALUATION.md#worked-example-regression) |
| Evaluator mutation testing (submitted version) | **3,469 / 3,471** injected faults detected (23 fault types) | [Rerun report](docs/results/mutation_report_rerun_2026-12-14.md) |
| Replay of production decisions | **500 / 500** rows reproduced byte-identically from recorded model outputs | [`reproduction_report.json`](code/evaluation/reproduction_report.json) |
| Production inference | 582 local model calls, 695,300 tokens, 4 h 07 min wall clock on an 8 GB Apple M2, **$0 paid API spend** | [`usage_report.md`](code/evaluation/usage_report.md) |

> These are **internal** results from the project's own evaluator. They are not official HackerRank scores, and no official score is reported in this repository. See [what the numbers do and do not mean](docs/EVALUATION.md#what-these-numbers-mean).

---

## Contents

- [The business problem](#the-business-problem)
- [Solution overview](#solution-overview)
- [Architecture](#architecture)
- [How a candidate is decided](#how-a-candidate-is-decided)
- [Budget allocation example](#budget-allocation-example)
- [Multimodal creative verification](#multimodal-creative-verification)
- [A/B tests and experiment design](#ab-tests-and-experiment-design)
- [Evaluation and results](#evaluation-and-results)
- [What the model added: measured](#what-the-model-added-measured)
- [Engineering decisions](#engineering-decisions)
- [Getting started](#getting-started)
- [Reproducibility](#reproducibility)
- [Repository structure](#repository-structure)
- [Known limitations](#known-limitations)
- [Future work](#future-work)
- [Competition context, AI-assisted development and attribution](#competition-context)

---

## The business problem

An agency runs several ads for each client across markets, audiences and placements. Each client has a fixed remaining budget, one result to improve (for example cost per fulfilled order, confirmed sign-ups or net value), and a limit on a second metric they must protect (for example returns at or below 8%, or uninstalls under a threshold).

Surface metrics mislead. An ad can lead on clicks or first-day conversions and still lose once returns, cancellations or rejected sign-ups settle. Evidence also arrives over time: outcome counts are revised in later snapshots, secondary metrics stay pending until a settlement date, and spending limits change on given dates. A sound decision has to account for:

- the client's objective and the definition of a qualifying outcome;
- cost per confirmed outcome, or net value where contribution terms exist;
- the secondary-metric limit, measured on the right numerator and denominator;
- eligible markets, audiences and placements;
- ad-level, scope-level and shared spending caps, and remaining fulfilment capacity;
- reporting and settlement dates, using only evidence available on the decision date (`as_of`);
- creative restrictions such as "the CTA must be legible", "works without sound" or "only the cropped render is approved";
- completed A/B tests, and whether a new test is affordable and finishes in time.

When the evidence does not support spending, the right answer is to leave money unallocated and say why, not to fund the ad that looks best.

## Solution overview

| Layer | Responsibility | Implemented in |
|---|---|---|
| Evidence | Read-only SQLite access; every query is filtered to the request's `as_of` cutoff, and hidden post-cutoff IDs are logged | [`code/agent/store.py`](code/agent/store.py) (`EvidenceStore`, `CaseView`) |
| Metrics | Latest snapshot per delivery, pooling per (ad, scope), pending vs. confirmed zero, exact-metric secondary rates, net value | [`code/agent/metrics.py`](code/agent/metrics.py) (`compute_pair_metrics`) |
| Constraints | Caps, shared caps, minimum outcomes, contribution terms, test quotes, booking menus, audit bounds | [`constraints.py`](code/agent/constraints.py), [`options.py`](code/agent/options.py), [`bounds.py`](code/agent/bounds.py), [`test_quotes.py`](code/agent/test_quotes.py) |
| Media evidence | ffmpeg frames and audio levels, OpenCV, tesseract OCR with boxes, crop regions, contact sheets | [`code/agent/assets.py`](code/agent/assets.py), [`audio_checks.py`](code/agent/audio_checks.py) |
| Creative eligibility | Splits restrictions into atomic requirements and settles them deterministically where possible | [`code/agent/creative_requirements.py`](code/agent/creative_requirements.py) |
| Local model | Interprets free-text rules, checks visual requirements, names A/B differences, drafts recommendations, test designs and summaries | [`code/agent/tasks.py`](code/agent/tasks.py), [`vision_checks.py`](code/agent/vision_checks.py), [`inference/`](code/agent/inference/) |
| Grounding | Rejects model answers whose IDs, quotes, tiles, timestamps or numbers are not in the evidence | [`code/agent/grounding.py`](code/agent/grounding.py) |
| Allocation | Greedy funding by efficiency within all caps; exhaustive search over fixed booking menus; whole-block bookings | [`code/agent/allocate.py`](code/agent/allocate.py), [`options.py`](code/agent/options.py) |
| Independent evaluation | Recomputes metrics with separate SQL, checks every citation and decision, scores semantic completeness, mutation-tests itself | [`code/evaluation/`](code/evaluation/) |

## Architecture

```mermaid
flowchart TD
    REQ["Marketing request + campaign brief<br/>(case_id, as_of, budget, objective, secondary limit, question)"]
    subgraph DET["Deterministic core (Python)"]
        STORE["CaseView: read-only SQLite<br/>as_of cutoff, hidden-ID log"]
        MET["compute_pair_metrics<br/>latest snapshots, pooling, pending vs zero"]
        CON["Constraint extraction<br/>caps, shared caps, menus, quotes, bounds"]
        PROV["Provisional allocation<br/>(shows money at stake)"]
        CRQ["Creative requirements<br/>atomic checks vs ad fields, played window, asset cache"]
        ASSET["Asset cache<br/>ffmpeg frames + audio, OpenCV, tesseract OCR"]
    end
    subgraph LLM["Local model (Qwen3-VL 4B via Ollama, 127.0.0.1)"]
        GW["InferenceGateway<br/>cache, admission gates, usage ledger"]
        TASKS["Schema-bound tasks<br/>interpret, verify, describe, recommend, design, summarise"]
    end
    GRD["Grounding validators<br/>IDs, verbatim quotes, sent tiles, timestamps, traced numbers"]
    FIN["Final allocation<br/>failed or unverified restrictions not funded"]
    OUT["output.csv row + full trace + inference manifest"]
    EVAL["Independent evaluator<br/>separate SQL recomputation, citation and decision checks,<br/>semantic completeness, mutation tests"]

    REQ --> STORE --> MET --> PROV
    STORE --> CON --> PROV
    PROV --> CRQ
    ASSET --> CRQ
    CRQ -- "unresolved requirements" --> GW
    CON -- "unparsed sentences" --> GW
    GW --> TASKS --> GRD
    GRD -- "accepted answers only" --> FIN
    CRQ -- "settled verdicts" --> FIN
    MET --> FIN
    FIN --> OUT --> EVAL
```

The planner ([`code/agent/planner.py`](code/agent/planner.py), `plan_case`) runs each request in three stages:

1. **Candidates:** cutoff-filtered evidence, then per-pair metrics, then a provisional allocation that ignores creative restrictions. It is kept only in the trace, to show which dollars each open question affects.
2. **Verification:** the restriction governing each eligible pair is split into atomic requirements. Deterministic checks settle what they can, and the rest go to the model when one is configured.
3. **Final allocation:** pairs whose restriction failed are excluded. Under the default `strict` policy, pairs whose restriction is still unresolved are excluded too, and the held amount is reported.

More detail, with file and function references: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## How a candidate is decided

```mermaid
flowchart TD
    A["Candidate: (ad, scope) pair"] --> B{"Scope eligible?"}
    B -- no --> X1["Rejected: scope not eligible"]
    B -- yes --> C{"Primary metric confirmed<br/>at the cutoff?"}
    C -- "pending / unavailable" --> X2["Rejected: primary metric pending"]
    C -- yes --> D{"Secondary metric confirmed,<br/>full window, within limit?"}
    D -- "misses limit" --> X3["Rejected: secondary metric misses the limit"]
    D -- "pending / partial / unavailable" --> X4["Rejected: secondary metric pending"]
    D -- yes --> E{"Minimum confirmed outcomes,<br/>positive net value (if required)?"}
    E -- no --> X5["Rejected"]
    E -- yes --> F{"Creative restriction<br/>verified?"}
    F -- failed --> X6["Excluded: restriction failed"]
    F -- unresolved --> X7["Held for verification<br/>(strict policy)"]
    F -- "satisfied / none" --> G["Fundable"]
    G --> H["Rank by efficiency:<br/>outcomes per $ or net value per $"]
    H --> I["Fund up to the tightest of: remaining budget,<br/>scope cap, latest effective ad limit,<br/>capacity x cost per outcome, shared cap"]
    I --> J["Budget left after all fundable pairs<br/>= unallocated_budget_usd, with reasons"]
```

The check happens per (ad, scope) pair. An ad that fails the return limit in one market can still be funded in another market where it passes.

## Budget allocation example

> **Illustrative example with synthetic numbers.** It is not challenge data. The output below comes from running [`examples/illustrative_allocation.py`](examples/illustrative_allocation.py), which calls the submitted `allocate()` unchanged.

A retailer wants the lowest cost per fulfilled order while keeping returns at or below **8%**. The budget is $1,000.

| Ad | Spend | Fulfilled orders | Cost per order | Returns | Return rate |
|---|---|---|---|---|---|
| ad_A | $2,000 | 100 | **$20.00** | 11 | 11.0%, above the 8% limit |
| ad_B | $2,800 | 100 | $28.00 | 6 | 6.0%, within the limit |

```text
## 1. Cheaper ad breaks the 8% return limit
  candidate ad_A: fundable=False reasons=['secondary metric misses the limit']
  candidate ad_B: fundable=True reasons=[]
  allocations_json = [{"ad_variant_id": "ad_B", "scope": {"scope_id": "scope_example"}, "allocation_usd": 1000}]
  unallocated_budget_usd = 0

## 2. Scope cap of $600 leaves the rest unallocated
  allocations_json = [{"ad_variant_id": "ad_B", "scope": {"scope_id": "scope_example"}, "allocation_usd": 600}]
  unallocated_budget_usd = 400

## 3. Compliant ad's return rate is still pending
  candidate ad_A: fundable=False reasons=['secondary metric misses the limit']
  candidate ad_B: fundable=False reasons=['secondary metric pending']
  allocations_json = []
  unallocated_budget_usd = 1000
```

The cheaper ad is never funded, because the secondary limit is a hard constraint and not something traded off against cost. When no pair is fundable, the budget is returned as unallocated and the reasons appear in the rationale. This conservative behaviour costs opportunity, and [the limitations](docs/LIMITATIONS.md) cover that.

## Multimodal creative verification

Some ad limits restrict the creative itself, for example "the price must be legible", "only the cropped render is approved" or "the message must work without sound". These checks run in order of increasing cost:

1. **Deterministic first.** CTA labels, media kind, played duration (from segment reports at the cutoff), language, quoted visible text (OCR with normalised boxes, so "the top 76% of the frame" can be evaluated) and audio facts (ffmpeg `volumedetect` and `silencedetect`). See [`creative_requirements.py`](code/agent/creative_requirements.py) and [`audio_checks.py`](code/agent/audio_checks.py).
2. **Model check on numbered tiles.** The model sees video frames from the window that actually played, or the kept and removed parts of a crop. It returns `satisfied`, `violated` or `uncertain`, plus the tiles it relied on ([`vision_checks.py`](code/agent/vision_checks.py)).
3. **Corroboration the requirement cannot steer.** A `satisfied` verdict releases money only when every quoted phrase is found in tesseract OCR of the cited frame or region, and at least half of the requirement's content words appear in an open-ended frame description. That description comes from a prompt that never mentions the requirement. Agreement between two leading questions does not count as proof.

Audio is **measured, not transcribed**. The system knows whether a window is silent or audible. It does not know what is said, so speech-dependent requirements stay unresolved unless the window is silent.

## A/B tests and experiment design

[`code/agent/comparisons.py`](code/agent/comparisons.py) handles completed comparisons in three layers. **Pooling:** refill or off-panel deliveries that the report marks as contaminated are excluded, and both the clean pool and the as-labelled pool are kept. **What changed:** the arms' catalog entries are diffed, and a different media file needs a vision check to name the difference. **What can be claimed:** a causal claim is allowed only when exactly one element differs and no selection problem is reported.

Proposed tests are priced from signed quotes ([`code/agent/test_quotes.py`](code/agent/test_quotes.py)): cost, sample needed per arm, delivery and review days, result date, and whether the result arrives before the client's deadline.

## Evaluation and results

The evaluator ([`code/evaluation/main.py`](code/evaluation/main.py), [`checks.py`](code/evaluation/checks.py)) is written apart from the agent: `checks.py` imports none of the agent's planning modules, and every metric is recomputed with separate SQL. Each case gets two verdicts.

- **Numerical:** evidence retrieved, post-cutoff records hidden, every citation exists and is dated on or before the cutoff, metrics match recomputation, allocations respect eligibility, caps and limits, and the budget reconciles.
- **Semantic:** creative restrictions verified, everything the request asks for is present, causal claims are supported, pooling is clean, and no requirement is left open.

| Production run (submitted) | Count |
|---|---|
| Numerical PASS | 500 |
| Semantic COMPLETE | 363 |
| OPEN_ALLOCATION (an unresolved item could still change the money; it is held) | 115 |
| OPEN_EXPLANATION (allocation settled; wording, recommendation or test design incomplete) | 22 |
| FAIL | 0 |

Full methodology, the worked-example regression, mutation testing and corrected historical figures are in [docs/EVALUATION.md](docs/EVALUATION.md).

## What the model added: measured

On 2026-12-14, the **submitted code and evaluator** were run once more with **no model configured** (4 seconds, no inference) and compared with the submitted production output:

| Same code, same evaluator | No model | Local model (submitted) |
|---|---|---|
| Numerical PASS | 500 | 500 |
| Semantic COMPLETE | 312 | **363** |
| OPEN_ALLOCATION | 92 | 115 |
| OPEN_EXPLANATION | 96 | **22** |
| Total allocated (of $70,136) | $57,404 | $57,568 |
| Held for unverified creative restrictions | $5,979 | $5,569 |
| Cases whose allocation changed | – | 3 |

The model mostly completed explanations, recommendations and test designs: 48 cases moved from OPEN_EXPLANATION to COMPLETE. It changed money in only 3 cases. Vision verification released $150 and $130. In the third case, the model's reading of a sentence withdrew $116, which looks like an over-exclusion (see [limitations](docs/LIMITATIONS.md)). In 27 cases the model reclassified a sentence as allocation-relevant without resolving it, which is why OPEN_ALLOCATION rises. The deterministic core alone already passes every numerical check.

## Engineering decisions

- **Python for numbers, the model for meaning.** A 4B model is unreliable at arithmetic and constraint bookkeeping, and the evaluator could not trust it. Every figure in the output is computed in Python and recomputed by the evaluator.
- **Local inference.** It needs no credentials, costs nothing in API fees, and is fully logged. The gateway refuses non-loopback endpoints, cloud-routed model tags and API keys ([`ollama.py`](code/agent/inference/ollama.py)).
- **Conservative by default.** Unverified evidence never unlocks money. The held amount is reported, so the cost of caution stays visible.
- **Budgeted inference.** Answers are cached on disk, and prompts that do not mention the requirement are shared across cases. Production ordered cases by how much a model answer could change, and admitted lower-value tasks only after set case counts.

Rationale and trade-offs: [docs/ENGINEERING_DECISIONS.md](docs/ENGINEERING_DECISIONS.md).

---

## Getting started

### Requirements

- Python 3.12 and `pip install -r code/requirements.txt` (jsonschema, psutil, pytesseract, Pillow, numpy, opencv-python-headless).
- For media analysis: `tesseract` 5.x and `ffmpeg`/`ffprobe` 7.x on `PATH`.
- For model inference (optional): [Ollama](https://ollama.com) 0.40.x and the open-weight `qwen3-vl:4b-instruct` model (about 3.3 GB).
- **The challenge inputs are not included.** Obtain them through the official challenge ([`interviewstreet/hackerrank-orchestrate-december26`](https://github.com/interviewstreet/hackerrank-orchestrate-december26)), subject to its terms. Place the `dataset/` folder at this repository's root, or set `ORCHESTRATE_DATASET_DIR`.

### Run without any dataset

```bash
python3 examples/illustrative_allocation.py          # synthetic allocation example
cd code && python3 -m unittest discover -s tests -t .  # 49 of 51 tests need no dataset (2 need its media)
```

### Run the agent (with authorised challenge inputs)

```bash
python3 code/main.py                                 # deterministic core, all 500 requests -> ./output.csv
python3 code/main.py --split sample                  # the 37 worked examples -> code/runs/sample_output.csv
python3 code/main.py --cases case_12,case_40         # selected cases only
python3 code/evaluation/main.py                      # evaluator -> code/evaluation/evaluation.md, usage_report.md
python3 code/evaluation/mutations.py                 # evaluator mutation tests
```

### Local model setup

```bash
ollama pull qwen3-vl:4b-instruct
sh code/tools/start_local_model.sh                   # 127.0.0.1 only, cloud models off, one request at a time
python3 code/tools/local_model_check.py --config code/config/inference.local.json
python3 code/main.py --inference-config code/config/inference.local.json
```

A full model run took about 4 hours on an 8 GB M2. `code/config/inference.production.json` is the exact production configuration, including its case order, admission gates and a deadline that has now passed. Copy it and change the `deadline` before reusing it.

The submitted solution's own README, with every command-line option and decision rule, is at [`code/README.md`](code/README.md).

## Reproducibility

```mermaid
flowchart LR
    P["Production run<br/>Ollama, temp 0, seed 7, top_k 1"] --> T["500 scored traces<br/>(each model call: request key,<br/>answer / error / deferral, in order)"]
    P --> O["output.csv<br/>SHA-256 ce8e125d…"]
    T --> RG["RecordedGateway<br/>code/tools/reproduce.py"]
    D["Dataset + asset cache"] --> RG
    RG --> R["Recomputed rows<br/>(zero new inference)"]
    R --> C{"Row-by-row comparison<br/>with each trace's output_row"}
    O --> C
    C --> REP["reproduction_report.json<br/>500 reproduced, 0 differ"]
```

[`code/tools/reproduce.py`](code/tools/reproduce.py) reruns retrieval, media inspection, grounding, allocation and CSV serialisation. Model calls are answered from the outcomes recorded in the production traces, in call order, so it makes zero new model calls. The submitted run reproduced **500/500 rows identically**. The replay needs the scored traces, which contain challenge data and are not published here. See [docs/REPRODUCIBILITY.md](docs/REPRODUCIBILITY.md) for what can be reproduced with which inputs.

## Repository structure

```text
campaigniq/
├── code/                       # the submitted solution, byte-identical to the submitted code.zip (traces excluded)
│   ├── main.py                 # entry point: plans every request, writes output.csv and traces
│   ├── agent/                  # planner, evidence store, metrics, allocation, media analysis, grounding
│   │   └── inference/          # provider-independent gateway, Ollama provider, null and fixture providers
│   ├── evaluation/             # independent evaluator, checks, mutation tests, model-selection probes, reports
│   ├── tools/                  # production runner, replay tool, local model start and check scripts
│   ├── tests/                  # 51 unit tests
│   ├── config/                 # inference configurations and recorded request keys used by the replay
│   ├── requirements.txt
│   └── README.md               # the submission README (commands and decision rules)
├── docs/                       # architecture, evaluation, reproducibility, decisions, limitations, examples, manifest
│   └── results/                # mutation-test rerun on the submitted version
├── examples/                   # synthetic, dataset-free example
├── .github/workflows/tests.yml # dataset-free tests and the example
└── NOTICE.md                   # attribution and licensing status
```

## Known limitations

- **137 of 500 cases are not semantically complete.** Most are held allocations behind unverified creative restrictions (115) or explanations the model could not complete in time (22).
- **Internal evaluation is not official accuracy.** 500/500 numerical compliance means the plans are consistent with the evidence and rules as this project's evaluator reads them, not that they match the official answers.
- **Conservatism costs money.** $12,568 of $70,136 (17.9%) was left unallocated, $5,569 of it held for unverified creative restrictions. The value of that withheld budget was not quantified.
- **A small local model misses things.** In the model-selection probes, the 4B model answered 12/21 correctly. 10 production calls failed because output was cut at the token limit, and in one case the model's interpretation withdrew funding that a plain reading would allow.
- **8 GB was tight.** Peak swap reached 15.5 GB, and minimum free memory 0.38 GB.
- **Production scheduling withheld calls.** 223 summary, test-design and recommendation calls were skipped by admission gates, and the planner's deterministic fallbacks were used instead.
- **The evaluator cannot independently see.** It checks that visual claims are grounded and corroborated, but it cannot verify visual semantics itself.

Full list: [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Future work

Confidence-bound allocation where clients allow it, counterfactual valuation of withheld budget, stronger visual grounding and an independent visual evaluator, calibrated uncertainty, routing models by measured value per call, attributing each inference failure to the decisions it affected, and benchmarking context size against hardware. None of these is implemented in this release.

---

<a id="competition-context"></a>
## Competition context

Built for **HackerRank Orchestrate, December 2026: "Are the Campaigns Working?"** (500 scored requests across 30 synthetic client campaigns, plus 37 worked examples). The submission (`code.zip`, `output.csv`, `chat_transcript.zip`) was made for the 13 December 2026 deadline. This repository is a portfolio release prepared afterwards from the submitted archive. It does not include the challenge dataset, media, problem statement, per-case traces, predictions or development transcripts. **No official ranking or score is claimed.**

## AI-assisted development

This project was built by directing AI coding agents, and that is a central part of what it demonstrates.

- **Participant:** set the requirements and priorities (local inference only, zero paid spend, conservative handling of uncertain evidence, honest reporting), approved design choices such as summary routing and production scheduling, supervised the production run, reviewed and submitted the artifacts.
- **Claude Code (Anthropic, Claude Opus 5.5):** wrote most of the implementation. That covers the deterministic core, the inference layer, the media analysis, grounding, the evaluator and mutation tests, the local-model benchmarks and the quality iterations. It also supervised production, built the packaging and replay validation, and prepared this release.
- **OpenAI Codex (model recorded as `gpt-6.2-astra`):** took over when Claude Code hit a usage limit on the final day. It fixed model-violation corroboration, configured the deadline-aware production schedule (case ordering, admission gates, cutoff), launched the production run, and wrote the first packaging and transcript-export scripts.

The code was generated or co-written by AI agents, not hand-written line by line. Correctness rests on the independent evaluator, mutation tests, regression against the worked examples, and byte-identical replay, not on authorship.

## Attribution and licence

The challenge, its problem statement, dataset and media belong to HackerRank and their respective owners, and none of them are redistributed here. **No open-source licence has been granted for this repository yet.** See [NOTICE.md](NOTICE.md).
