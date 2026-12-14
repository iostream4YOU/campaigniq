# Reproducibility

There are three ways to run this system. They need different inputs and prove different things.

| Mode | Command | Needs | Model calls | What it shows |
|---|---|---|---|---|
| Dataset-free checks | `python3 examples/illustrative_allocation.py`; `cd code && python3 -m unittest discover -s tests -t .` | This repository | 0 | The allocator, grounding validators, inference-layer policies and cache scoping behave as documented (49 of 51 tests) |
| Deterministic run | `python3 code/main.py` | Authorised challenge `dataset/` | 0 | Every number, constraint and allocation the core produces. In this mode the 500-case run takes seconds once media is analysed |
| Fresh local inference | `python3 code/main.py --inference-config code/config/inference.local.json` | Dataset, Ollama, `qwen3-vl:4b-instruct` (digest `84f7ed80…`) | Hundreds; hours on 8 GB | A new run. Same decoding settings, but results can differ (see below) |
| Recorded-response replay | `python3 code/tools/reproduce.py --out output.csv` | Dataset, **the 500 scored traces**, `code/config/recorded_request_keys.json` | 0 | That the submitted predictions follow byte-for-byte from the code, data and recorded model outputs |

> **This public release cannot replay the submitted predictions by itself.** The scored traces embed challenge data, so they are excluded. They remain in the submitted `code.zip`. Running `reproduce.py` needs those traces in `code/traces/scored/` and the dataset in `dataset/`.

## How the replay works

```mermaid
%%{init: {"flowchart": {"curve": "basis", "nodeSpacing": 22, "rankSpacing": 34}}}%%
flowchart LR
    P["Production run<br/>local Qwen3-VL<br/>temp 0 · seed 7"]:::llm --> T["500 scored traces<br/>request key + outcome<br/>for every model call"]:::det
    P --> O["Submitted<br/>output.csv"]:::io
    D["Dataset +<br/>asset cache"]:::io --> RG
    T --> RG["RecordedGateway<br/>tools/reproduce.py<br/>zero model calls"]:::grd --> R["Recomputed rows<br/>unchanged planner"]:::det --> CMP{{"Same as the<br/>submitted row?"}}:::evl --> REP["reproduction_report.json<br/>500 identical · 0 differ"]:::evl
    O -.-> CMP

    classDef io fill:#F1F5F9,stroke:#64748B,color:#0F172A
    classDef det fill:#DBEAFE,stroke:#2563EB,color:#0F172A
    classDef llm fill:#EDE9FE,stroke:#7C3AED,color:#0F172A
    classDef grd fill:#CCFBF1,stroke:#0D9488,color:#0F172A
    classDef evl fill:#DCFCE7,stroke:#16A34A,color:#0F172A
```

Replay proves that the predictions follow deterministically from the code, the data and the **recorded** model outputs. It does not show that a **fresh** model run would produce the same rows. That depends on the model build, the OCR build and timing ([below](#what-makes-fresh-runs-differ)).

```mermaid
sequenceDiagram
    autonumber
    box rgba(13,148,136,0.10) Replay harness
        participant R as reproduce.py
        participant G as RecordedGateway
    end
    box rgba(37,99,235,0.10) Unchanged agent
        participant P as plan_case
    end
    box rgba(100,116,139,0.10) Submitted evidence
        participant T as Scored traces
    end
    R->>T: Load recorded model events per case and task
    R->>P: Plan the request (same store, same asset cache)
    loop every model call the planner makes
        P->>G: complete(role, request)
        G->>G: Compute request key, compare with recorded key
        G-->>P: Recorded answer, error or deferral (no inference)
    end
    P-->>R: Output row
    R->>T: Compare with the trace's output_row
    Note over R: Write reproduction_report.json
```

`RecordedGateway` in [`code/tools/reproduce.py`](../code/tools/reproduce.py) subclasses the production `InferenceGateway`. For each call it returns the next recorded outcome for that case and task: an answer, a provider failure or a deferral. It never contacts a model.

- **Hash mismatch.** If the prompt hash differs from the recorded request key (`config/recorded_request_keys.json`), the call is counted and replayed by position. The row comparison then decides whether anything changed.
- **Unrecorded call.** If the planner asks for a call that the scored run never made, the gateway raises `InferenceUnavailable` and counts it as unrecorded.
- **Cache restore.** Where a cached answer exists and differs from the trace's stored copy, the cached original is used. The `interpret_sentences` answers in traces carry an `applied` annotation added by the planner; `_as_returned` strips it to recover the model's raw answer.

With `--report`, each case is classified as reproduced, differing (with the differing fields), or identical but reached by a different call path.

**Submitted result** ([`reproduction_report.json`](../code/evaluation/reproduction_report.json)): `rows_reproduced: 500`, `differs: {}`, `row_identical_path_differs: {}`, `prompt_hash_mismatches: 0`. The packaging step also extracted `code.zip` into a clean directory and replayed `case_52` there successfully.

## What makes fresh runs differ

- **Model build.** The cache key and the run fingerprint include the model **digest**. A re-pulled model with a different digest misses the cache and can phrase answers differently. Through the grounding rules, that can change which creative checks pass.
- **OCR tool version.** Asset records are cached under a hash that includes the detected `tesseract` and `ffmpeg` versions (`assets.config_hash`). Production found Homebrew tesseract 5.5.1. A shell that finds another build, such as Anaconda's 5.2.0, re-analyses media. Slightly different OCR text changes prompts and, rarely, which frame descriptions are requested. Run with the same tesseract build to get the closest match.
- **Scheduling.** `inference.production.json` admits tasks by processed-case count and stops uncached calls at a fixed `deadline`, which is now in the past. A copied configuration with a new deadline and the same `case_order` reproduces the admission pattern. Wall-clock speed still decides how much fits.
- **Server and hardware.** Ollama version, memory pressure and timeouts (240 s text, 300 s vision, one retry) affect which calls succeed.

## Deterministic guarantees

- Decoding uses temperature 0, seed 7, top_k 1 and `num_ctx` 4096. Calls run sequentially, one model is loaded, and the server handles one request at a time.
- Every per-case checkpoint stores a run fingerprint (agent code, `main.py`, inference config, model digests). `--resume` refuses to mix runs.
- The deterministic core gives the same output on repeated runs. During development, repeated deterministic runs were confirmed byte-identical.
- Input databases are opened read-only and never modified.

## Hashes of the submitted artifacts

Recorded before and after preparing this release; unchanged.

| File | SHA-256 |
|---|---|
| `code.zip` | `63050d86f15f56dea639c67b66b7ed6ad807c5b020173513967a9b0c95f17182` |
| `output.csv` | `ce8e125d3c781df143de03442c1b390e062e7e40e3187d7f54ddc4a5b0bb1d61` |
| `chat_transcript.zip` | `4d71df993679273c37c935339dcae892dcb0bc55b6e61954d47865ffd87549f6` |

Every file under `code/` in this repository is byte-identical to the same path in the submitted `code.zip`. The submitted archive also contains 500 scored traces, `evaluation/evaluation.md`, `evaluation/hard_cases.json` and `evaluation/model_selection.md`, which are withheld here; see the [release manifest](RELEASE_MANIFEST.md).
