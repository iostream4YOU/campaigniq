"""output.csv writer and deterministic contract / evidence checks."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from . import paths
from .store import EvidenceStore

JSON_COLS = [c for c in paths.OUTPUT_HEADER if c.endswith("_json")]


def dumps(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def serialize(row: dict[str, Any]) -> dict[str, str]:
    out = {}
    for col in paths.OUTPUT_HEADER:
        v = row[col]
        out[col] = dumps(v) if col in JSON_COLS else (dumps(v) if col == "unallocated_budget_usd" else str(v))
    return out


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=paths.OUTPUT_HEADER, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(serialize(r))
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(path, encoding="utf-8", newline="") as fh:
        rd = csv.DictReader(fh)
        return list(rd.fieldnames or []), list(rd)


def check_row(raw: dict[str, str], request: dict[str, str], store: EvidenceStore) -> list[str]:
    """Contract and evidence checks for one serialized row. Returns problems."""
    problems: list[str] = []
    parsed: dict[str, Any] = {}
    for col in JSON_COLS:
        try:
            v = json.loads(raw[col])
        except (TypeError, ValueError):
            problems.append(f"{col}: not valid JSON")
            continue
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            problems.append(f"{col}: not an array of objects")
        if "\n" in raw[col]:
            problems.append(f"{col}: JSON spans several lines")
        parsed[col] = v if isinstance(v, list) else []
    try:
        unalloc = float(raw["unallocated_budget_usd"])
    except (TypeError, ValueError):
        problems.append("unallocated_budget_usd: not a number")
        unalloc = None
    budget = float(request["budget_usd"])
    allocs = parsed.get("allocations_json", [])
    total = 0.0
    scopes = {s["scope_id"]: s for s in store.q("SELECT * FROM case_scopes.case_scopes WHERE case_id=?", (request["case_id"],))}
    per_scope: dict[str, float] = {}
    for a in allocs:
        try:
            amt = float(a["allocation_usd"])
            sid = a["scope"]["scope_id"]
            aid = a["ad_variant_id"]
        except (KeyError, TypeError, ValueError):
            problems.append("allocation entry missing ad_variant_id/scope.scope_id/allocation_usd")
            continue
        total += amt
        if amt <= 0:
            problems.append(f"non-positive allocation for {aid}/{sid}")
        s = scopes.get(sid)
        if s is None:
            problems.append(f"{sid} is not a scope of {request['case_id']}")
            continue
        if not s["eligible"]:
            problems.append(f"{sid} is not eligible")
        per_scope[sid] = per_scope.get(sid, 0.0) + amt
        ran = store.q("SELECT COUNT(*) n FROM delivery_report.delivery_report WHERE scope_id=? AND ad_id=? AND delivery_date<=?",
                      (sid, aid, request["as_of"]))[0]["n"]
        if not ran:
            problems.append(f"{aid} has no delivery in {sid} by the cutoff")
    for sid, amt in per_scope.items():
        cap = scopes[sid]["max_spend_usd"]
        if cap is not None and amt > cap + 1e-6:
            problems.append(f"{sid} allocated ${amt:.2f} above its ${cap:.2f} cap")
    if total > budget + 1e-6:
        problems.append(f"allocations ${total:.2f} exceed budget ${budget:.2f}")
    if unalloc is not None and abs(budget - total - unalloc) > 0.005:
        problems.append(f"unallocated ${unalloc} != budget ${budget} - allocated ${total:.2f}")
    for col, keys in (("decision_metrics_json", ("ad_variant_id", "scope", "primary", "secondary")),
                      ("evidence_refs_json", ("source_id", "detail")),
                      ("creative_recommendations_json", ("ad_variant_id", "element", "proposed_change")),
                      ("comparisons_json", ("status", "comparison_id", "arms", "varied", "held_fixed"))):
        for x in parsed.get(col, []):
            missing = [k for k in keys if k not in x]
            if missing:
                problems.append(f"{col}: entry missing {missing}")
    for x in parsed.get("comparisons_json", []):
        for k in ("arms", "varied", "held_fixed"):
            if k in x and not (isinstance(x[k], list) and all(isinstance(s, str) for s in x[k])):
                problems.append(f"comparisons_json.{k} must be a list of strings")
        if x.get("status") == "proposed" and x.get("comparison_id") is not None:
            problems.append("proposed comparison must have comparison_id null")
        if x.get("status") == "analyzed" and not x.get("finding"):
            problems.append("analyzed comparison lacks a finding")
    for e in parsed.get("evidence_refs_json", []):
        sid = e.get("source_id", "")
        if sid == request["case_id"]:
            continue
        exists, visible = store.lookup(sid)
        if not exists:
            problems.append(f"evidence {sid} does not exist")
        elif visible and visible > request["as_of"]:
            problems.append(f"evidence {sid} is dated {visible}, after the {request['as_of']} cutoff")
    if not raw.get("rationale", "").strip():
        problems.append("rationale is empty")
    return problems
