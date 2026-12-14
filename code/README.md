# Campaign allocation agent

A deterministic planning core plus a **local, credential-free** language and vision model (Qwen3-VL 4B through Ollama on 127.0.0.1). It answers each campaign request in `dataset/` and writes `output.csv` at the repository root.

Python computes every number: metrics, cutoffs, budgets, caps and allocation. The model reads the creatives and the free-text rules. It contributes only through schema-checked answers that are validated against source records.

No API key is used, and no external inference endpoint is called. API spend is $0.

## Setup

1. Python 3.12: `pip install -r code/requirements.txt`.
2. System tools: `tesseract` 5.x and `ffmpeg`/`ffprobe` 7.x.
3. Ollama 0.40.x from ollama.com (free). Model weights live in Ollama's per-user store, outside this repository:
   ```bash
   ollama pull qwen3-vl:4b-instruct      # 3.3 GB, Q4_K_M
   ollama pull qwen3-vl:2b-instruct      # optional low-memory fallback
   sh code/tools/start_local_model.sh    # 127.0.0.1 only, cloud models off, one model, one request at a time
   python3 code/tools/local_model_check.py --config code/config/inference.local.json
   ```

## Run

Recompute all 500 plans from the supplied release inputs and the recorded model responses. Extract the archive **into a directory named `code` beside `dataset`**. Run from their parent directory.

```bash
python3 code/tools/reproduce.py --out output.csv
```

The reproduction command reruns retrieval, media inspection, grounding, allocation and CSV serialization, feeding the planner the model outcomes recorded in the scored traces (answers, errors and deadline deferrals, in call order). It performs zero new inference and compares every recomputed row with its source trace. `evaluation/reproduction_report.json` lists the rows reproduced exactly, any rows that differ, and rows that are identical but were reached by a slightly different call path. Known source of differences: asset records (frames, OCR, audio) are cached under a hash of the detected tool versions. The scored run found Homebrew tesseract 5.5.1 on its `PATH`; a shell that finds another tesseract (for example Anaconda's 5.2.0) re-analyses the media, and slightly different OCR text changes prompt hashes and, in a few cases, which frame descriptions are requested. Run the replay with the same tesseract for the closest match. Where a prompt hash differs from the recorded request key, the recorded outcome is replayed by position and the row comparison decides.

### Live production configuration

The original run used `PYTHON=/opt/anaconda3/bin/python3 /usr/bin/caffeinate -i sh code/tools/production.sh` on macOS. On another machine use `PYTHON=python3 sh code/tools/production.sh`. The scored input is `dataset/marketing_requests.csv`. Both model roles require a live digest from the local server. The runner writes atomic per-case checkpoints and resumes only when code, model and configuration match. Archive the original trace directory before starting a new live run.

The production configuration visits cases with open creative restrictions first, then cases with unresolved request interpretation. Further cases are ordered by the remaining comparison, peer, recommendation, design and explanation tasks. The original input order is restored by the CSV writer. A compatible response can be reused throughout. Fresh recommendation, design and summary calls begin after 25, 70 and 185 processed requests, respectively. New calls stop at 16:52 IST on December 13. Each rejected or unavailable task follows the planner's recorded fallback. A subsequent live experiment needs its own future `deadline` in a copy of the JSON configuration. Its timing, model build and cache contents can change the resulting decisions.

Then run the evaluator:

```bash
python3 code/evaluation/main.py
```

It writes `evaluation.md`, `usage_report.md` and `benchmark_summary.json`.

Other commands:
- `python3 code/main.py` with no `--inference-config` runs the deterministic core only. Model steps are then logged as deferred and the strict policy holds any money that depends on them.
- `--split sample` runs the 37 sample requests.
- `--cases case_12,case_40` runs a subset.
- `--out` and `--traces-dir` redirect output.
- `--resume` reuses finished cases only when the run fingerprint matches (agent code, inference config and model digests).
- `python3 -m unittest discover -s tests -t .`, run from `code/`, runs the unit tests (no model needed).
- `python3 code/evaluation/mutations.py` runs the evaluator mutation tests.
- `python3 code/evaluation/model_selection.py` runs the 4B vs 2B probes.
- `python3 code/evaluation/local_benchmark.py run|report` runs the controlled benchmark.

The input files under `dataset/` are opened read-only and are never modified.

**Reproducibility.** Each local model call uses temperature 0, seed 7, top_k 1 and `num_ctx` 4096, with the output capped by the schema. Answers are cached on disk under `code/.cache/`. The cache key includes the case, the cutoff, the model digest, the prompt version and the image hashes. A matching cache entry returns its recorded answer. Uncached requests also depend on server availability and the production deadline. A different model build or Ollama version can change the wording, and through the grounding rules, which creative checks pass.

## Layout

| Path | Role |
|---|---|
| `agent/store.py` | `EvidenceStore` attaches the 8 SQLite files read-only. `CaseView` is the only way the planner reads evidence. Every read applies the request's `as_of` cutoff and logs the IDs it returned and how many rows were hidden after the cutoff. |
| `agent/metrics.py` | Pools deliveries per (ad, scope) and computes spend, qualifying outcomes, the primary metric, the secondary rate and its status. |
| `agent/constraints.py` | Pattern extraction from the question: minimum outcomes, shared caps (latest value dated ≤ cutoff), contribution terms, test pricing, reference deliveries, and what the question asks for. Sentences with figures or IDs that no pattern covers are listed as `unparsed`. |
| `agent/allocate.py` | Greedy allocator and the single-block booking mode. |
| `agent/comparisons.py` | Completed A/B tests: delivery roles, exclusion of refill/off-panel deliveries the prose reports as contaminated, clean versus as-labelled pooling, a catalog diff of what changed, and a guard against crediting a single change when it is not isolated. |
| `agent/assets.py` | Asset evidence cache from local tools: frame grid, OCR (tesseract) with boxes, audio levels and silences (ffmpeg), scene changes, colours. Keyed by file SHA-256 + analysis-config hash; holds no case data. `python3 -m agent.assets` warms it. |
| `agent/creative_requirements.py` | Splits a governing ad limit (and creative conditions in the question) into atomic requirements and verifies each against ad fields, the played window and the asset cache. Unresolved atoms carry the local evidence a model needs. |
| `agent/interpretation.py` | Accounts for every question sentence: handled (by which handler), model task, informational, or uncertain. |
| `agent/options.py` | Fixed booking menus ("at most once", overlapping bundles, per-market caps, combined projected secondary). |
| `agent/bounds.py` | Worst-case secondary rate for a fixed audit cohort with unresolved items. |
| `agent/test_quotes.py` | Signed test quotes: cost, sample needed/available per arm, delivery and review days, result date, budget and deadline fit, largest feasible slot. |
| `agent/manifest.py` | Per-case inference manifest: every semantic requirement, its modality, status, what it can change and the dollars at stake. |
| `agent/creative.py` | Media kinds, copy lines, video segment retention and CTA rates, and frame extraction. |
| `agent/capabilities.py` | Decides which parts of a case need a language or vision model, and why. |
| `agent/tasks.py` | Prompt and JSON-schema definitions for the model tasks. Each returns `None` and is logged as deferred (with an estimate of the request's tokens) when no model is configured. |
| `agent/planner.py` | One case end to end in three stages: candidates, creative and semantic verification, final constrained allocation; then citations, comparisons, tests and rationale. Returns the output row and a full trace with the manifest. |
| `agent/output.py` | CSV writing (UTF-8, LF line endings, single-line JSON) and the per-row contract checker. |
| `agent/inference/` | Provider-independent gateway, the null provider, cache and usage ledger. |
| `evaluation/main.py` | Evaluator: contract checks, independent SQL recomputation, decision checks, sample regression; separate numerical and semantic verdicts. |
| `evaluation/checks.py` | Independent checks written apart from the agent's modules: structured creative violations, shared caps, citations linked to the case, block net value, A/B pooling and causal claims, worst-case bounds, signed test quotes, asked-for items. |
| `evaluation/mutations.py` | Injects 23 kinds of known faults into real output rows and reports how many the evaluator detects (`mutation_report.md`). |
| `evaluation/workload.py` | Writes `inference_manifest.json` and `inference_workload.md` (deferred requests, token estimates, cost scenarios). |

## Decision rules

These rules are implemented in code; no model is involved.

**Cutoff**
- A record is used only if it was reported or delivered on or before `as_of`.
- An ad limit must also be effective on or before `as_of`. The latest effective limit wins.
- Limits that become effective later are listed as upcoming, not applied.

**Outcomes**
- The latest snapshot of each delivery at the cutoff is used; snapshots are never summed.
- A `NULL` count is treated as pending.
- A snapshot whose measurement definition marks it as an operational export is skipped in favour of the signed reconciliation. This covers rolling windows, repeated submissions and unfinished checks.

**Secondary metric**
- The secondary metric is read only from reports of that exact metric.
- Some reports carry a related metric with a different denominator, such as a rejection rate where the request asks for an audited share. In that case the value is `unavailable` and the pair is not funded.
- The status is `partial_window` when the report window is shorter than the window named in the metric.

**Ranking**
- `cost_per_outcome` ranks by spend ÷ outcomes.
- `max_confirmed_outcomes` ranks by outcomes per dollar.
- `net_value` uses outcomes × (contribution − incentive) − spend and ranks by return per dollar. Contribution comes from the question's dated terms, then the signed limit text, then `outcome_value_usd`.

**Allocation**
- Pairs are funded greedily.
- Each allocation is capped by the smallest of:
  - the remaining budget;
  - the scope cap, which is shared by the ads in that scope;
  - the latest effective ad limit;
  - remaining capacity × cost per outcome;
  - any shared cap the question sets.
- `$0` lines are dropped. The unallocated amount is the budget minus the allocations.

**Creative restrictions gate funding (two stages)**
- A provisional allocation is computed first, only to show which dollars each open question affects.
- For every eligible pair, the ad limit governing it at the cutoff is split into requirements (CTA, media kind, played duration, language, silent cut, quoted visible text, crop, visual or copy conditions) and checked against the ad record, the played window (max segment end at the cutoff) and the asset cache.
- A pair whose restriction fails is not funded. Under the default `strict` policy a pair whose restriction is still unresolved is not funded either; the counterfactual amount is reported as held for verification.

**Fixed option menus and audit bounds**
- Signed booking options are enumerated as whole options ("at most once" allows booking none); overlaps, caps, per-market rate caps and the combined projected secondary decide feasibility.
- When the question defines a fixed audit cohort with unresolved items, the limit is checked on the worst case (every unresolved item counted as a failure).

**Proposed tests**
- Signed test quotes in limits are parsed into cost, sample per arm, daily delivery, review days and start date; result date = start + ceil(needed ÷ daily rate) + review days. The largest feasible slot is chosen; `fits_deadline` is reported when the request gives a result deadline.

**Single-block bookings**
- This mode applies to requests that say "complete block" or "full-budget alternatives".
- A block is booked whole at its signed price, or not at all, and at most one block is booked.
- Yield is projected as `floor(price × outcomes ÷ historical spend)`.
- For `net_value`, the block must also show positive projected net value.

## Inference layer

**Providers.**
- `agent/inference` defines two roles, `text` and `vision`. `config/inference.local.json` points both at `agent.inference.ollama:OllamaProvider` with `qwen3-vl:4b-instruct`.
- `config/inference.local-2b.json` is the low-memory fallback.
- The provider refuses three things:
  - a non-loopback `base_url`;
  - cloud-routed model tags;
  - any `api_key_env`.
- `evaluation/model_selection.md` records why the 4B model serves both roles. It is more accurate on the vision tasks that can change spending, it returned schema-valid JSON on every probe, and switching between models costs a reload.

**What the model does, and how each answer is checked.**

| Task | What the model contributes | What must hold before it is used |
|---|---|---|
| `verify_requirements` (vision) | One call per ad/placement pair and window. It judges every open creative restriction on contact sheets (2x2, with timestamps) or crop tiles (kept vs removed). | A model violation requires independently established evidence of the forbidden element. A missing observation leaves the restriction unresolved. A "satisfied" verdict unlocks it only if all of these hold: <ul><li>the cited tiles were sent and lie in the served window, and none is a cropped-away part;</li><li>the verdict does not contradict the model's own observation;</li><li>OCR of the cited frame or crop region, or a full-resolution description of the frame (`describe_frame`, which never sees the requirement), contains the requirement's quoted phrases and at least half its content words.</li></ul>For a crop, the OCR location of the forbidden text can establish its removal. |
| `verify_copy_requirement` (text) | Copy rules. | The quote must appear verbatim in the ad copy, the CTA or the OCR text. |
| `interpret_sentences` (text) | Question sentences no deterministic handler reads. | The quote must be in its sentence and the IDs must exist. An exclusion applies only if the sentence has exclusion wording and names the scope or ad. |
| `name_arm_difference` (vision) | What changed between A/B arms when the catalog cannot tell. | Each named change must cite tiles from every arm. It can only withdraw causal credit, never grant it. |
| `peer_idea`, `creative_recommendation` (vision) | Ideas, edits and briefs. | They must cite a sent tile inside the played window or quote copy verbatim. No untraced numbers and no causal wording. |
| `test_design` (text) | Wording of the proposed test. | It varies one element of the base ad, states the secondary limit as a percentage, and every number appears in the evidence. |
| `plan_summary` (text) | A plain-language summary placed before the deterministic rationale. Called only for plans that need review (nothing funded, budget held, completed comparison, proposed test, interpreted instruction, option menu, worst-case bound, zero-count rule, reference comparability); straightforward plans get a lead sentence composed from verified fields (goal, limit, amount committed of the budget). | Words only (no figures or IDs); no clause may tell the client to fund an unfunded market, withhold a funded one, fund anything when nothing is funded, or say a funded market misses the limit; not cut off; no causal or certainty wording. A rejected answer falls back to the composed lead. |

**Accounting.**
- The usage ledger takes token counts from the Ollama server (`prompt_eval_count`, `eval_count`).
- Cache hits are counted separately, and so are cases reused by `--resume`.
- The ledger samples memory (system and Ollama process RSS) and records the model identity: server version, digest and quantization.
- Fixture providers are flagged `real_inference: false` and are never counted as inference.
- API cost is $0. Hardware and electricity are disclosed in `usage_report.md`, not priced.

## Evaluation

`evaluation/main.py` gives each scored case two verdicts.

- **Numerical compliance** (PASS/FAIL): contract and coverage, cutoff and existence of every citation, citations linked to the case, metrics recomputed with independent SQL, eligible scopes, caps, ad limits, shared caps, single-block rules and net value, worst-case bounds, and signed test cost and deadline.
- **Semantic completeness**: COMPLETE, OPEN_ALLOCATION (an unresolved requirement could still change the allocation), OPEN_EXPLANATION (allocation settled, wording or test design open) or FAIL (a funded pair without a satisfied creative verification, a missing asked-for item, an unsupported causal claim, or contaminated pooling).

`evaluation/mutations.py` checks the checks: it injects known faults into real rows and counts detections. `evaluation/workload.py` exports the manifest and the inference workload, and records estimates for deferred requests.

### Preserved development baseline

This table records the earlier model-free development run. The final scored results appear in `evaluation/evaluation.md` and `evaluation/usage_report.md`.

| Check | Result |
|---|---|
| Scored rows | 500/500; header and coverage match the contract |
| Numerical compliance | PASS 500 |
| Semantic completeness | COMPLETE 312, OPEN_ALLOCATION 92, OPEN_EXPLANATION 96 |
| Sample allocations | 37/37 exact; unallocated 37/37 |
| Sample decision metrics | 270/270 values, statuses and limit verdicts equal |
| Sample evidence IDs | 719/752 recalled |
| Sample comparisons | Completed 2/2; proposed tests 7/7; creative recommendations 6/7 |
| Evaluator mutation tests | 3483/3483 injected faults detected across 23 fault types; see `evaluation/mutation_report.md` |
| Held for creative verification | $5,979 across 43 cases (strict policy) |
| Deferred model requests | 490 calls (449 unique), about 0.48 M input and 0.15 M output tokens; development inventory from the earlier prompts |

## Known limits

- The written parts of a test design (hypothesis, the element to vary) and of new copy or stills are templates until a text model is configured. Allocations and costs are deterministic either way.
- Creative conditions in ad limits that local tools cannot settle, such as "only the top 76% of the photo is cleared" or "the price must be legible on screen", go to the vision role. Until it is configured, the strict policy holds that money rather than funding an unverified creative, so the deterministic output under-allocates in 43 cases.
- Question sentences with constraint wording that no handler reads are recorded as uncertain and routed to the text role; 74 of them could affect allocation.
- The stored-response replay checks each recomputed row against its scored trace; request keys can differ when the OCR tool version differs from the scored run's (see Run). Live model timing and errors can change which requirements remain open.
