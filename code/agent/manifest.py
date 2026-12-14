"""Per-case inference manifest: every semantic requirement, how it was settled, and what it can change.

Each item records the requirement text, where it came from (structured field,
question sentence, ad limit, A/B prose, media, outcome definition), the
modality that settles it (deterministic, local media analysis, text model,
vision model), its status, whether it can change the allocation or only the
explanation, the dollars at stake when it gates a funded pair, the model task
it maps to, and the evidence IDs behind it. Unresolved items are exactly the
model requests the run issued (or deferred), so the manifest and the usage
ledger reconcile item by item.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Item:
    item_id: str
    category: str          # creative_requirement | question_sentence | ab_comparison | test_design | creative_recommendation | peer | reference | measurement_definition
    requirement: str
    source_type: str       # structured | question | ad_limit | ab_test | media | outcome_report
    source_ids: list[str]
    modality: str          # deterministic | local_media | text | vision
    status: str            # resolved | failed | unresolved | resolved_by_model
    affects: str           # allocation | comparison | creative_recommendation | explanation
    task: str | None = None
    at_stake_usd: float | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class Manifest:
    def __init__(self, case_id: str):
        self.case_id = case_id
        self.items: list[Item] = []

    def add(self, category: str, requirement: str, source_type: str, source_ids: list[str], modality: str,
            status: str, affects: str, task: str | None = None, at_stake_usd: float | None = None,
            **detail: Any) -> Item:
        it = Item(f"{self.case_id}/m{len(self.items) + 1}", category, requirement, source_type, source_ids, modality,
                  status, affects, task, at_stake_usd, detail)
        self.items.append(it)
        return it

    def unresolved(self) -> list[Item]:
        return [i for i in self.items if i.status == "unresolved"]

    def summary(self) -> dict[str, Any]:
        un = self.unresolved()
        modalities = {i.modality for i in un}
        tier = "vision" if "vision" in modalities else ("text" if "text" in modalities else "deterministic")
        return {
            "tier": tier,
            "items": len(self.items),
            "unresolved": len(un),
            "unresolved_affecting_allocation": sum(1 for i in un if i.affects == "allocation"),
            "allocation_at_stake_usd": round(sum({(i.source_ids[1], i.source_ids[2]) if len(i.source_ids) > 2 else i.item_id:
                                                  i.at_stake_usd or 0 for i in un if i.affects == "allocation"}.values()), 2),
            "by_modality": {m: sum(1 for i in un if i.modality == m) for m in sorted(modalities)},
            "by_category": {c: sum(1 for i in un if i.category == c) for c in sorted({i.category for i in un})},
        }

    def to_list(self) -> list[dict[str, Any]]:
        return [asdict(i) for i in self.items]
