"""Read-only, cutoff-aware access to the supplied SQLite databases.

All databases are attached read-only (``mode=ro``) to one in-memory
connection. ``CaseView`` wraps the store for a single request: every query is
filtered to records visible on the request's ``as_of`` date, and every call is
written to the case trace together with the IDs it hid because they were
reported after the cutoff.
"""
from __future__ import annotations

import csv
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import paths


def load_requests(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


class EvidenceStore:
    def __init__(self, dataset_dir: Path | None = None):
        self.dataset_dir = Path(dataset_dir or paths.DATASET_DIR)
        self.con = sqlite3.connect("file::memory:", uri=True)
        self.con.row_factory = sqlite3.Row
        for name in paths.DATABASES:
            db = (self.dataset_dir / f"{name}.sqlite").resolve()
            self.con.execute(f"ATTACH DATABASE ? AS {name}", (f"file:{db}?mode=ro",))
        self._briefs = self._index_briefs()

    # -- generic helpers -------------------------------------------------
    def q(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.con.execute(sql, tuple(args))]

    def _index_briefs(self) -> dict[str, tuple[str, str]]:
        index: dict[str, tuple[str, str]] = {}
        briefs = self.dataset_dir / "campaign_briefs"
        for path in sorted(briefs.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            m = re.search(r"campaign_\d+", text)
            if m:
                index[m.group(0)] = (path.name, text)
        return index

    def cta_vocabulary(self) -> list[str]:
        """Every CTA label used in the ad catalog (a closed vocabulary for parsing restrictions)."""
        if not hasattr(self, "_cta"):
            self._cta = sorted({r["cta"] for r in self.q("SELECT DISTINCT cta FROM ads.ads WHERE cta IS NOT NULL AND cta<>''")},
                               key=lambda c: (-len(c), c))
        return self._cta

    def brief(self, campaign_id: str) -> tuple[str, str] | None:
        return self._briefs.get(campaign_id)

    # -- lookups used by the evaluator -----------------------------------
    _ID_TABLES = {
        "scope": ("case_scopes.case_scopes", "scope_id", None),
        "delivery": ("delivery_report.delivery_report", "delivery_id", "delivery_date"),
        "outcome-report": ("outcome_reports.outcome_reports", "report_id", "reported_on"),
        "secondary-report": ("secondary_reports.secondary_reports", "report_id", "reported_on"),
        "ad-limit": ("ad_limits.ad_limits", "limit_id", "reported_on"),
        "ad": ("ads.ads", "ad_id", None),
        "ab-test": ("ab_tests.ab_tests", "comparison_id", "reported_on"),
        "video-segment": ("video_segment_metrics.video_segment_metrics", "segment_report_id", "reported_on"),
    }

    def lookup(self, source_id: str) -> tuple[bool, str | None]:
        """Return (exists, visible_date) for a cited source ID."""
        prefix = source_id.rsplit("_", 1)[0]
        spec = self._ID_TABLES.get(prefix)
        if spec is None:
            return False, None
        table, col, date_col = spec
        sel = f"MAX({date_col})" if date_col else "NULL"
        row = self.con.execute(f"SELECT COUNT(*), {sel} FROM {table} WHERE {col}=?", (source_id,)).fetchone()
        return bool(row[0]), row[1]


@dataclass
class CaseView:
    """Store view restricted to one request and its reporting cutoff."""

    store: EvidenceStore
    request: dict[str, str]
    log: list[dict[str, Any]] = field(default_factory=list)

    @property
    def case_id(self) -> str:
        return self.request["case_id"]

    @property
    def as_of(self) -> str:
        return self.request["as_of"]

    def _record(self, tool: str, args: dict, returned: list[str], hidden: list[str] | None = None) -> None:
        entry: dict[str, Any] = {"tool": tool, "args": args, "returned": returned}
        if hidden:
            entry["hidden_after_cutoff"] = hidden
        self.log.append(entry)

    # -- retrieval tools ---------------------------------------------------
    def brief(self) -> tuple[str, str] | None:
        b = self.store.brief(self.request["campaign_id"])
        self._record("get_brief", {"campaign_id": self.request["campaign_id"]}, [b[0]] if b else [])
        return b

    def scopes(self) -> list[dict]:
        rows = self.store.q(
            "SELECT * FROM case_scopes.case_scopes WHERE case_id=? ORDER BY scope_id", (self.case_id,)
        )
        self._record("get_case_scopes", {"case_id": self.case_id}, [r["scope_id"] for r in rows])
        return rows

    def deliveries(self, scope_ids: list[str]) -> list[dict]:
        if not scope_ids:
            return []
        ph = ",".join("?" * len(scope_ids))
        rows = self.store.q(
            f"SELECT * FROM delivery_report.delivery_report WHERE scope_id IN ({ph}) ORDER BY scope_id, delivery_date, delivery_id",
            scope_ids,
        )
        kept = [r for r in rows if r["delivery_date"] <= self.as_of]
        hidden = [r["delivery_id"] for r in rows if r["delivery_date"] > self.as_of]
        self._record("get_deliveries", {"scope_ids": scope_ids}, [r["delivery_id"] for r in kept], hidden)
        return kept

    def delivery(self, delivery_id: str) -> dict | None:
        rows = self.store.q("SELECT * FROM delivery_report.delivery_report WHERE delivery_id=?", (delivery_id,))
        visible = [r for r in rows if r["delivery_date"] <= self.as_of]
        self._record("get_delivery", {"delivery_id": delivery_id}, [r["delivery_id"] for r in visible],
                     [r["delivery_id"] for r in rows if r not in visible])
        return visible[0] if visible else None

    def scope(self, scope_id: str) -> dict | None:
        rows = self.store.q("SELECT * FROM case_scopes.case_scopes WHERE scope_id=?", (scope_id,))
        return rows[0] if rows else None

    def outcome_reports(self, delivery_ids: list[str]) -> list[dict]:
        """All outcome/funnel snapshots visible at the cutoff."""
        if not delivery_ids:
            return []
        ph = ",".join("?" * len(delivery_ids))
        rows = self.store.q(
            f"SELECT * FROM outcome_reports.outcome_reports WHERE delivery_id IN ({ph}) ORDER BY delivery_id, event, reported_on",
            delivery_ids,
        )
        kept = [r for r in rows if r["reported_on"] <= self.as_of]
        hidden = [r["report_id"] for r in rows if r["reported_on"] > self.as_of]
        self._record("get_outcome_reports", {"delivery_ids": delivery_ids}, [r["report_id"] for r in kept], hidden)
        return kept

    def secondary_reports(self, delivery_ids: list[str]) -> list[dict]:
        if not delivery_ids:
            return []
        ph = ",".join("?" * len(delivery_ids))
        rows = self.store.q(
            f"SELECT * FROM secondary_reports.secondary_reports WHERE delivery_id IN ({ph}) ORDER BY delivery_id, metric, reported_on",
            delivery_ids,
        )
        kept = [r for r in rows if r["reported_on"] <= self.as_of]
        hidden = [r["report_id"] for r in rows if r["reported_on"] > self.as_of]
        self._record("get_secondary_reports", {"delivery_ids": delivery_ids}, [r["report_id"] for r in kept], hidden)
        return kept

    def ad_limits(self, scope_ids: list[str]) -> list[dict]:
        """Limits published by the cutoff (effective date is checked by the caller)."""
        if not scope_ids:
            return []
        ph = ",".join("?" * len(scope_ids))
        rows = self.store.q(
            f"SELECT * FROM ad_limits.ad_limits WHERE scope_id IN ({ph}) ORDER BY scope_id, ad_id, effective_on, reported_on",
            scope_ids,
        )
        kept = [r for r in rows if r["reported_on"] <= self.as_of]
        hidden = [r["limit_id"] for r in rows if r["reported_on"] > self.as_of]
        self._record("get_ad_limits", {"scope_ids": scope_ids}, [r["limit_id"] for r in kept], hidden)
        return kept

    def ads(self, ad_ids: list[str]) -> list[dict]:
        if not ad_ids:
            return []
        ph = ",".join("?" * len(ad_ids))
        rows = self.store.q(f"SELECT * FROM ads.ads WHERE ad_id IN ({ph}) ORDER BY ad_id", ad_ids)
        self._record("get_ads", {"ad_ids": ad_ids}, [r["ad_id"] for r in rows])
        return rows

    def peer_ads(self) -> list[dict]:
        rows = self.store.q(
            "SELECT * FROM ads.ads WHERE campaign_id=? AND ad_source='peer' ORDER BY ad_id",
            (self.request["campaign_id"],),
        )
        self._record("get_peer_ads", {"campaign_id": self.request["campaign_id"]}, [r["ad_id"] for r in rows])
        return rows

    def peer_deliveries(self, ad_ids: list[str]) -> list[dict]:
        if not ad_ids:
            return []
        ph = ",".join("?" * len(ad_ids))
        rows = self.store.q(
            f"SELECT d.*, c.region, c.audience, c.channel FROM delivery_report.delivery_report d "
            f"JOIN case_scopes.case_scopes c USING(scope_id) WHERE d.ad_id IN ({ph}) ORDER BY d.delivery_id",
            ad_ids,
        )
        kept = [r for r in rows if r["delivery_date"] <= self.as_of]
        self._record("get_peer_deliveries", {"ad_ids": ad_ids}, [r["delivery_id"] for r in kept],
                     [r["delivery_id"] for r in rows if r["delivery_date"] > self.as_of])
        return kept

    def ab_tests(self, delivery_ids: list[str]) -> list[dict]:
        """All arms of every comparison that touches the given deliveries."""
        if not delivery_ids:
            return []
        ph = ",".join("?" * len(delivery_ids))
        ids = [r["comparison_id"] for r in self.store.q(
            f"SELECT DISTINCT comparison_id FROM ab_tests.ab_tests WHERE delivery_id IN ({ph})", delivery_ids)]
        if not ids:
            self._record("get_ab_tests", {"delivery_ids": delivery_ids}, [])
            return []
        ph2 = ",".join("?" * len(ids))
        rows = self.store.q(
            f"SELECT * FROM ab_tests.ab_tests WHERE comparison_id IN ({ph2}) ORDER BY comparison_id, arm_id, delivery_id",
            ids,
        )
        kept = [r for r in rows if r["reported_on"] <= self.as_of]
        hidden = sorted({r["comparison_id"] for r in rows if r["reported_on"] > self.as_of})
        self._record("get_ab_tests", {"delivery_ids": delivery_ids},
                     sorted({r["comparison_id"] for r in kept}), hidden)
        return kept

    def video_segments(self, delivery_ids: list[str]) -> list[dict]:
        if not delivery_ids:
            return []
        ph = ",".join("?" * len(delivery_ids))
        rows = self.store.q(
            f"SELECT * FROM video_segment_metrics.video_segment_metrics WHERE delivery_id IN ({ph}) "
            f"ORDER BY delivery_id, segment_start_ms",
            delivery_ids,
        )
        kept = [r for r in rows if r["reported_on"] <= self.as_of]
        hidden = [r["segment_report_id"] for r in rows if r["reported_on"] > self.as_of]
        self._record("get_video_segments", {"delivery_ids": delivery_ids},
                     [r["segment_report_id"] for r in kept], hidden)
        return kept
