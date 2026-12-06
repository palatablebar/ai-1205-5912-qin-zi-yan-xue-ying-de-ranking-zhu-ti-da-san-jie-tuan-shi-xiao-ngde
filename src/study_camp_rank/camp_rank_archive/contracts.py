"""Data contracts for study camp rank audit archives."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class CampRankArchiveEntry:
    """Full audit record for one study camp reranking execution."""

    archive_id: str
    session_id: str
    parent_id: str
    config_hash: str
    strategy_revision: int
    requested_slate_size: int
    allocated_total: int
    quota_conserved: bool
    scatter_window_used: int
    consecutive_violations: int
    excluded_expired_count: int
    ood_rejected_count: int
    degraded_mode: bool
    degraded_reason: str
    created_at: str
    ranked_slots: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    quota_allocations: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    excluded_summaries: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def subject_distribution(self) -> dict[str, int]:
        """Count ranked slots grouped by subject_theme."""
        counts: dict[str, int] = {}
        for slot in self.ranked_slots:
            subj = str(slot.get("subject_theme") or "unknown")
            counts[subj] = counts.get(subj, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["ranked_slots"] = list(self.ranked_slots)
        data["quota_allocations"] = list(self.quota_allocations)
        data["excluded_summaries"] = list(self.excluded_summaries)
        data["subject_distribution"] = self.subject_distribution()
        return data


@dataclass(frozen=True)
class ArchiveRecordSummary:
    """Lightweight summary row returned when listing recent archives."""

    archive_id: str
    session_id: str
    config_hash: str
    strategy_revision: int
    slate_size: int
    allocated_total: int
    degraded_mode: bool
    created_at: str
    payload: dict[str, Any] = field(default_factory=dict)

    def matches_hash(self, expected_hash: str) -> bool:
        """Check whether this archive snapshot belongs to expected_hash."""
        return self.config_hash == expected_hash

    def to_dict(self) -> dict[str, Any]:
        return {
            "archive_id": self.archive_id,
            "session_id": self.session_id,
            "config_hash": self.config_hash,
            "strategy_revision": self.strategy_revision,
            "slate_size": self.slate_size,
            "allocated_total": self.allocated_total,
            "degraded_mode": self.degraded_mode,
            "created_at": self.created_at,
            "payload": self.payload,
        }
