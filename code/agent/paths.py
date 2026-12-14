"""Filesystem locations. Everything is resolved relative to the repository."""
from __future__ import annotations

import os
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = CODE_DIR.parent
DATASET_DIR = Path(os.environ.get("ORCHESTRATE_DATASET_DIR", REPO_ROOT / "dataset"))

SCORED_REQUESTS = DATASET_DIR / "marketing_requests.csv"
SAMPLE_REQUESTS = DATASET_DIR / "sample_marketing_requests.csv"
SAMPLE_OUTPUT = DATASET_DIR / "sample_output.csv"
BRIEFS_DIR = DATASET_DIR / "campaign_briefs"

DEFAULT_OUTPUT = REPO_ROOT / "output.csv"
TRACES_DIR = CODE_DIR / "traces"
EVALUATION_DIR = CODE_DIR / "evaluation"
CACHE_DIR = CODE_DIR / ".cache"

DATABASES = (
    "ab_tests",
    "ad_limits",
    "ads",
    "case_scopes",
    "delivery_report",
    "outcome_reports",
    "secondary_reports",
    "video_segment_metrics",
)

OUTPUT_HEADER = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]
