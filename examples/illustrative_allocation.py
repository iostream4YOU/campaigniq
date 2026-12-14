"""Illustrative allocation with SYNTHETIC numbers (no challenge data, no model, no dataset).

Two ads compete for one market. Ad A has the cheaper cost per fulfilled order but
returns above the client's 8% limit; ad B is more expensive and inside the limit.
The script calls the submitted allocator (code/agent/allocate.py: allocate) and the
submitted decision-metric serializer (code/agent/planner.py: _metric_entry) unchanged.

In the real pipeline, metrics.compute_pair_metrics builds each PairMetrics from the
latest snapshots visible at the cutoff and sets ``meets_limit`` only when every
secondary snapshot is confirmed. Here those fields are filled in by hand with the same
comparison (rate <= limit) so the allocator can be exercised without the dataset.

    python3 examples/illustrative_allocation.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))

from agent.allocate import allocate  # noqa: E402
from agent.constraints import Constraints  # noqa: E402
from agent.metrics import PairMetrics  # noqa: E402
from agent.planner import _metric_entry  # noqa: E402

LIMIT_PCT = 8.0
REQUEST = {
    "case_id": "example_1",
    "as_of": "2026-01-31",
    "budget_usd": "1000",
    "objective": "cost_per_outcome",
    "secondary_metric": "return_rate",
    "secondary_operator": "<=",
    "secondary_limit_pct": str(LIMIT_PCT),
}
SCOPE = {"scope_id": "scope_example", "eligible": 1, "max_spend_usd": None}


def pair(ad_id: str, spend: float, orders: int, returns: int | None, settles_on: str | None = None) -> PairMetrics:
    p = PairMetrics(ad_id=ad_id, scope_id=SCOPE["scope_id"], region="Example City", eligible=True,
                    deliveries=[f"delivery_{ad_id}"], spend=spend, outcomes=orders, outcome_status="confirmed",
                    primary_name="cost per fulfilled order", primary_unit="USD",
                    primary_value=spend / orders, primary_status="confirmed", efficiency=orders / spend)
    if returns is None:  # report published, numerator not settled yet
        p.secondary_status, p.secondary_pending_until = "pending", settles_on
    else:
        p.secondary_num, p.secondary_den = returns, orders
        p.secondary_value = 100.0 * returns / orders
        p.secondary_status = "confirmed"
        p.meets_limit = p.secondary_value <= LIMIT_PCT + 1e-9
    return p


def run(title: str, pairs: list[PairMetrics], scope: dict = SCOPE) -> None:
    allocations, unallocated, candidates = allocate(REQUEST, pairs, [scope], [], Constraints(budget_usd=1000.0))
    print(f"\n## {title}")
    for p in pairs:
        m = _metric_entry(REQUEST, p)
        print(f"  {p.ad_id}: ${m['primary']['value']}/order, return rate "
              f"{m['secondary']['value']}% ({m['secondary']['status']}), meets_limit={m['secondary']['meets_limit']}")
    for c in candidates:
        print(f"  candidate {c.ad_id}: fundable={c.fundable} reasons={c.reasons}")
    print("  allocations_json =", json.dumps(allocations))
    print("  unallocated_budget_usd =", unallocated)


if __name__ == "__main__":
    ad_a = pair("ad_A", spend=2000, orders=100, returns=11)   # $20.00 per order, 11% returns
    ad_b = pair("ad_B", spend=2800, orders=100, returns=6)    # $28.00 per order, 6% returns
    run("1. Cheaper ad breaks the 8% return limit", [ad_a, ad_b])
    run("2. Scope cap of $600 leaves the rest unallocated", [ad_a, ad_b],
        {**SCOPE, "max_spend_usd": 600})
    run("3. Compliant ad's return rate is still pending", [ad_a, pair("ad_B", 2800, 100, None, "2026-02-14")])
