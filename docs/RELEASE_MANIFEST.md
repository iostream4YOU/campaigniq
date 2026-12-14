# Release manifest

Prepared on 2026-12-14 from the submitted archive. Every file under `code/` matches the same path in the submitted `code.zip` byte for byte; the comparison was run file by file.

## Included (69 files)

| File | Origin |
|---|---|
| `.github/workflows/tests.yml` | written for this release |
| `.gitignore` | written for this release |
| `NOTICE.md` | written for this release |
| `README.md` | written for this release |
| `code/README.md` | submitted `code.zip`, byte-identical |
| `code/agent/__init__.py` | submitted `code.zip`, byte-identical |
| `code/agent/allocate.py` | submitted `code.zip`, byte-identical |
| `code/agent/assets.py` | submitted `code.zip`, byte-identical |
| `code/agent/audio_checks.py` | submitted `code.zip`, byte-identical |
| `code/agent/bounds.py` | submitted `code.zip`, byte-identical |
| `code/agent/capabilities.py` | submitted `code.zip`, byte-identical |
| `code/agent/comparisons.py` | submitted `code.zip`, byte-identical |
| `code/agent/constraints.py` | submitted `code.zip`, byte-identical |
| `code/agent/creative.py` | submitted `code.zip`, byte-identical |
| `code/agent/creative_requirements.py` | submitted `code.zip`, byte-identical |
| `code/agent/grounding.py` | submitted `code.zip`, byte-identical |
| `code/agent/inference/__init__.py` | submitted `code.zip`, byte-identical |
| `code/agent/inference/base.py` | submitted `code.zip`, byte-identical |
| `code/agent/inference/fixture.py` | submitted `code.zip`, byte-identical |
| `code/agent/inference/gateway.py` | submitted `code.zip`, byte-identical |
| `code/agent/inference/null.py` | submitted `code.zip`, byte-identical |
| `code/agent/inference/ollama.py` | submitted `code.zip`, byte-identical |
| `code/agent/interpretation.py` | submitted `code.zip`, byte-identical |
| `code/agent/manifest.py` | submitted `code.zip`, byte-identical |
| `code/agent/metrics.py` | submitted `code.zip`, byte-identical |
| `code/agent/options.py` | submitted `code.zip`, byte-identical |
| `code/agent/output.py` | submitted `code.zip`, byte-identical |
| `code/agent/paths.py` | submitted `code.zip`, byte-identical |
| `code/agent/planner.py` | submitted `code.zip`, byte-identical |
| `code/agent/store.py` | submitted `code.zip`, byte-identical |
| `code/agent/tasks.py` | submitted `code.zip`, byte-identical |
| `code/agent/test_quotes.py` | submitted `code.zip`, byte-identical |
| `code/agent/vision_checks.py` | submitted `code.zip`, byte-identical |
| `code/config/inference.example.json` | submitted `code.zip`, byte-identical |
| `code/config/inference.local-2b.json` | submitted `code.zip`, byte-identical |
| `code/config/inference.local.json` | submitted `code.zip`, byte-identical |
| `code/config/inference.production.json` | submitted `code.zip`, byte-identical |
| `code/config/recorded_request_keys.json` | submitted `code.zip`, byte-identical |
| `code/evaluation/checks.py` | submitted `code.zip`, byte-identical |
| `code/evaluation/local_benchmark.py` | submitted `code.zip`, byte-identical |
| `code/evaluation/main.py` | submitted `code.zip`, byte-identical |
| `code/evaluation/model_checks.py` | submitted `code.zip`, byte-identical |
| `code/evaluation/model_selection.py` | submitted `code.zip`, byte-identical |
| `code/evaluation/mutation_report.md` | submitted `code.zip`, byte-identical |
| `code/evaluation/mutations.py` | submitted `code.zip`, byte-identical |
| `code/evaluation/reproduction_report.json` | submitted `code.zip`, byte-identical |
| `code/evaluation/requirements_traceability.md` | submitted `code.zip`, byte-identical |
| `code/evaluation/usage_report.md` | submitted `code.zip`, byte-identical |
| `code/evaluation/workload.py` | submitted `code.zip`, byte-identical |
| `code/main.py` | submitted `code.zip`, byte-identical |
| `code/requirements.txt` | submitted `code.zip`, byte-identical |
| `code/tests/__init__.py` | submitted `code.zip`, byte-identical |
| `code/tests/test_grounding.py` | submitted `code.zip`, byte-identical |
| `code/tests/test_inference_layer.py` | submitted `code.zip`, byte-identical |
| `code/tests/test_quality_phase.py` | submitted `code.zip`, byte-identical |
| `code/tools/local_model_check.py` | submitted `code.zip`, byte-identical |
| `code/tools/production.sh` | submitted `code.zip`, byte-identical |
| `code/tools/reproduce.py` | submitted `code.zip`, byte-identical |
| `code/tools/start_local_model.sh` | submitted `code.zip`, byte-identical |
| `docs/ARCHITECTURE.md` | written for this release |
| `docs/ENGINEERING_DECISIONS.md` | written for this release |
| `docs/EVALUATION.md` | written for this release |
| `docs/EXAMPLES.md` | written for this release |
| `docs/LIMITATIONS.md` | written for this release |
| `docs/RELEASE_MANIFEST.md` | written for this release |
| `docs/REPRODUCIBILITY.md` | written for this release |
| `docs/results/mutation_report_rerun_2026-12-14.md` | generated 2026-12-14 by the submitted `evaluation/mutations.py` on the submitted output |
| `docs/results/mutation_summary_rerun_2026-12-14.json` | generated 2026-12-14 by the submitted `evaluation/mutations.py` on the submitted output |
| `examples/illustrative_allocation.py` | written for this release |

## Excluded, kept only in the original submission workspace

| Item | Reason |
|---|---|
| `dataset/` (8 SQLite databases, campaign briefs, sample and scored requests, worked plans, ad media) | Organizer-provided. The upstream repository states no licence, and the media are third-party brand creatives. Obtain through the official challenge. |
| `problem_statement.md`, `SUBMISSION.md`, `AGENTS.md`, `agent_trace_instructions.md`, upstream `README.md` | Organizer-provided challenge materials; linked, not copied |
| `code/traces/scored/` (500 traces + run summary, in `code.zip`) | Contain request text, evidence records and model answers derived from challenge data |
| `code/evaluation/evaluation.md` (in `code.zip`) | The per-case table quotes request text; aggregate results are reproduced in [EVALUATION.md](EVALUATION.md) |
| `code/evaluation/model_selection.md` (in `code.zip`) | Per-probe table quotes challenge sentences and model answers about challenge media; aggregates are in [EVALUATION.md](EVALUATION.md#model-selection) |
| `code/evaluation/hard_cases.json` (in `code.zip`) | Case list for development benchmarks; no use outside the dataset |
| `output.csv` (500 predictions) | Full scored predictions for the challenge |
| `code.zip`, `chat_transcript.zip`, `agent-trace/`, `agent-trace.zip` | Original submission archives and raw Claude Code and Codex session exports |
| `log.txt`, `DEV_CHECKPOINT.md` | Development transcript; contains local paths and full prompts. Summarised in [ENGINEERING_DECISIONS.md](ENGINEERING_DECISIONS.md#history-of-key-changes) |
| `handover/` | Internal production-supervision, packaging and export scripts and logs |
| `code/.cache/`, `code/runs/`, benchmark reports (`local_benchmark*.md`, `provider_readiness.md`, `inference_workload.md`, …) | Generated caches, scratch runs and development reports derived from challenge data, not part of the submitted archive |
| Model weights, Ollama blobs, virtual environments, `__pycache__` | Not source; obtained or rebuilt locally |

## Content review notes

- **Secrets and credentials:** none found. Searched for API keys, tokens, private keys and password assignments. The configuration files contain only local loopback endpoints and `null` key fields.
- **Personal data:** none found. Searched for names, usernames, e-mail addresses, phone numbers and absolute local paths.
- **Large or binary files:** none (largest file under 200 KB; release about 0.9 MB).
- **Challenge-derived content inside the source.** Constraint patterns, unit-test fixtures (`code/tests/`), probe definitions (`code/evaluation/model_selection.py`), `code/config/inference.production.json` (case order) and `code/config/recorded_request_keys.json` (per-case request hashes) reference challenge case IDs, media file names, brand names and some phrasing from the synthetic requests. They are kept because the submitted solution needs them to run and to be verified. **Review them before any public release.**
