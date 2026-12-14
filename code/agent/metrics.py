"""Deterministic metric calculation for each (ad, scope) pair.

Rules (all applied at the request's ``as_of`` cutoff):

* Only deliveries dated on or before the cutoff count.
* For each delivery, the latest outcome snapshot reported on or before the
  cutoff is used. Snapshots are revised (usually downward after returns), so
  they are never summed.
* A NULL count or numerator with a ``settles_on`` date is *pending*.
* Several deliveries of the same ad in the same scope are pooled (sum of
  spend, outcomes, numerators and denominators); if any is pending, the pooled
  value is pending.
* Outcome snapshots whose measurement definition marks them as operational
  exports (rolling windows, repeated submissions, unfinished checks) are not
  qualifying counts and are skipped in favour of the signed snapshot.
* The secondary metric is read only from reports of that exact metric. A
  related metric (for example a rejection rate reported where the request
  asks for an audited share) has a different denominator, so it is not
  converted; the value is ``unavailable`` instead.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any

PCT = 100.0
NON_QUALIFYING_DEFINITION = re.compile(
    r"operational dashboard|dashboard export|includes repeated|pending model checks|rolling \d+-day", re.I)


def r2(x: float | None) -> float | None:
    return None if x is None else round(x + 0.0, 2)


@dataclass
class PairMetrics:
    ad_id: str
    scope_id: str
    region: str | None
    eligible: bool
    deliveries: list[str] = field(default_factory=list)
    spend: float = 0.0
    outcomes: int | None = None
    outcome_status: str = "unavailable"
    outcome_reports: list[str] = field(default_factory=list)
    outcome_pending_until: str | None = None
    skipped_outcome_reports: list[str] = field(default_factory=list)
    funnel: dict[str, int] = field(default_factory=dict)
    secondary_metric_reported: str | None = None
    secondary_num: int | None = None
    secondary_den: int | None = None
    secondary_window_days: int | None = None
    secondary_value: float | None = None
    secondary_status: str = "unavailable"
    secondary_reports: list[str] = field(default_factory=list)
    secondary_pending_until: str | None = None
    meets_limit: bool | None = None
    primary_name: str = ""
    primary_unit: str = ""
    primary_value: float | None = None
    primary_status: str = "unavailable"
    efficiency: float | None = None  # higher is better, used for ranking
    unit_value_usd: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def implied_window_days(metric: str) -> int | None:
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "ten": 10, "fourteen": 14, "thirty": 30}
    m = re.match(r"(\w+)_day_", metric)
    if m and m.group(1) in words:
        return words[m.group(1)]
    m = re.match(r"(\d+)_day_", metric)
    return int(m.group(1)) if m else None


def _latest(rows: list[dict], key: str) -> dict[str, dict]:
    """Latest snapshot per key (rows are visible at the cutoff already)."""
    best: dict[str, dict] = {}
    for r in rows:
        k = r[key]
        if k not in best or (r["reported_on"], r.get("report_id", "")) > (best[k]["reported_on"], best[k].get("report_id", "")):
            best[k] = r
    return best


def compute_pair_metrics(
    request: dict[str, str],
    scopes: list[dict],
    deliveries: list[dict],
    outcome_rows: list[dict],
    secondary_rows: list[dict],
    unit_values: dict[str, float] | None = None,
) -> list[PairMetrics]:
    success_event = request["success_event"]
    sec_metric = request["secondary_metric"]
    op = request["secondary_operator"]
    limit = float(request["secondary_limit_pct"])
    objective = request["objective"]
    scope_by_id = {s["scope_id"]: s for s in scopes}

    out_by_delivery: dict[str, list[dict]] = defaultdict(list)
    for r in outcome_rows:
        out_by_delivery[r["delivery_id"]].append(r)
    sec_by_delivery: dict[str, list[dict]] = defaultdict(list)
    for r in secondary_rows:
        sec_by_delivery[r["delivery_id"]].append(r)

    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for d in deliveries:
        groups[(d["ad_id"], d["scope_id"])].append(d)

    results: list[PairMetrics] = []
    for (ad_id, scope_id), ds in groups.items():
        s = scope_by_id.get(scope_id, {})
        pm = PairMetrics(ad_id=ad_id, scope_id=scope_id, region=s.get("region"),
                         eligible=bool(s.get("eligible")))
        pm.deliveries = [d["delivery_id"] for d in ds]
        pm.spend = round(sum(float(d["spend_usd"]) for d in ds), 2)

        # primary outcome -------------------------------------------------
        total, statuses, pend = 0, [], []
        for d in ds:
            rows_d = []
            for r in out_by_delivery.get(d["delivery_id"], []):
                if r["event"] == success_event and NON_QUALIFYING_DEFINITION.search(r.get("measurement_definition") or ""):
                    pm.skipped_outcome_reports.append(r["report_id"])
                    continue
                rows_d.append(r)
            latest = _latest(rows_d, "event")
            for ev, row in latest.items():
                if row["stage"] == "funnel" and row["count"] is not None:
                    pm.funnel[ev] = pm.funnel.get(ev, 0) + int(row["count"])
            row = latest.get(success_event)
            if row is None:
                statuses.append("unavailable")
                continue
            pm.outcome_reports.append(row["report_id"])
            if row["count"] is None:
                statuses.append("pending")
                if row.get("settles_on"):
                    pend.append(row["settles_on"])
            else:
                statuses.append("confirmed")
                total += int(row["count"])
        if statuses and all(x == "confirmed" for x in statuses):
            pm.outcomes, pm.outcome_status = total, "confirmed"
        elif "pending" in statuses:
            pm.outcome_status = "pending"
            pm.outcome_pending_until = max(pend) if pend else None
        else:
            pm.outcome_status = "unavailable"

        # secondary metric -------------------------------------------------
        num = den = 0
        sstat, spend_until, windows = [], [], []
        for d in ds:
            rows = sec_by_delivery.get(d["delivery_id"], [])
            exact = [r for r in rows if r["metric"] == sec_metric]
            latest = _latest(exact, "metric")
            if not latest:
                if rows:
                    pm.secondary_metric_reported = rows[-1]["metric"]  # related metric only; not converted
                sstat.append("unavailable")
                continue
            row = next(iter(latest.values()))
            pm.secondary_metric_reported = row["metric"]
            pm.secondary_reports.append(row["report_id"])
            windows.append(int(row["window_days"]))
            if row["numerator"] is None:
                sstat.append("pending")
                if row.get("settles_on"):
                    spend_until.append(row["settles_on"])
            elif not row["denominator"]:
                sstat.append("unavailable")
            else:
                sstat.append("confirmed")
                num += int(row["numerator"])
                den += int(row["denominator"])
        pm.secondary_window_days = min(windows) if windows else None
        required = implied_window_days(sec_metric)
        if sstat and all(x == "confirmed" for x in sstat):
            rate = PCT * num / den
            pm.secondary_num, pm.secondary_den = num, den
            pm.secondary_value = rate
            if required and pm.secondary_window_days is not None and pm.secondary_window_days < required:
                pm.secondary_status = "partial_window"
                pm.meets_limit = None
            else:
                pm.secondary_status = "confirmed"
                pm.meets_limit = rate <= limit + 1e-9 if op == "<=" else rate >= limit - 1e-9
        elif "pending" in sstat:
            pm.secondary_status = "pending"
            pm.secondary_pending_until = max(spend_until) if spend_until else None
        else:
            pm.secondary_status = "unavailable"

        # primary metric by objective -------------------------------------
        pm.primary_name = objective
        unit_values = unit_values or {}
        if pm.outcome_status != "confirmed":
            pm.primary_status = pm.outcome_status
            pm.primary_unit = "count" if objective == "max_confirmed_outcomes" else "USD"
        elif objective == "cost_per_outcome":
            pm.primary_unit = "USD"
            if pm.outcomes:
                pm.primary_value = pm.spend / pm.outcomes
                pm.primary_status = "confirmed"
                pm.efficiency = pm.outcomes / pm.spend if pm.spend else None
            else:
                pm.primary_status = "unavailable"  # zero outcomes: cost per outcome undefined
        elif objective == "max_confirmed_outcomes":
            pm.primary_unit = "count"
            pm.primary_value = pm.outcomes
            pm.primary_status = "confirmed"
            pm.efficiency = pm.outcomes / pm.spend if pm.spend else None
        elif objective == "net_value":
            pm.primary_unit = "USD"
            value = unit_values.get(ad_id, unit_values.get("*"))
            incentive = float(request["incentive_cost_usd"]) if request.get("incentive_cost_usd") else 0.0
            pm.unit_value_usd = value
            if value is None:
                pm.primary_status = "unavailable"
            else:
                net = pm.outcomes * (value - incentive) - pm.spend
                pm.primary_value = net
                pm.primary_status = "confirmed"
                pm.efficiency = net / pm.spend if pm.spend else None
        results.append(pm)

    results.sort(key=lambda p: (p.scope_id, p.ad_id))
    return results
