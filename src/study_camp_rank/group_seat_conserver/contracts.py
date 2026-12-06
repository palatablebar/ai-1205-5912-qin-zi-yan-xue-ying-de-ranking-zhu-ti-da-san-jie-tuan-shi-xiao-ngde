"""Data contracts for subject quota conservation via Largest Remainder Method."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class SeatConserverConfig:
    """Subject quota weights, floors, and caps for slate slot conservation."""

    default_min_floor: int = 1
    default_max_cap: int = 3
    subject_weights: dict[str, float] = field(
        default_factory=lambda: {
            "astronomy": 0.24,
            "intangible_heritage": 0.22,
            "natural_history": 0.22,
            "field_robotics": 0.17,
            "marine_ecology": 0.15,
        }
    )

    def normalized_weights(self) -> dict[str, float]:
        """Return weights scaled to sum to 1.0."""
        total = sum(max(0.0, float(v)) for v in self.subject_weights.values())
        if total <= 0.0:
            return {}
        return {k: round(max(0.0, float(v)) / total, 6) for k, v in self.subject_weights.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_min_floor": self.default_min_floor,
            "default_max_cap": self.default_max_cap,
            "subject_weights": dict(self.subject_weights),
        }


@dataclass(frozen=True)
class SubjectQuotaAllocation:
    """Allocated slate slots and conservation audit metrics for one subject."""

    subject_theme: str
    available_candidates: int
    normalized_weight: float
    exact_quota: float
    floor_slots: int
    remainder: float
    allocated_slots: int
    total_remaining_seats: int

    def utilization_ratio(self) -> float:
        """Return ratio of allocated slots over available candidates for this subject."""
        if self.available_candidates <= 0:
            return 0.0
        return round(self.allocated_slots / float(self.available_candidates), 4)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SubjectQuotaPlan:
    """Complete slate slot allocation plan guaranteeing quota conservation."""

    requested_slate_size: int
    target_allocated_total: int
    actual_allocated_total: int
    total_available_candidates: int
    quota_conserved: bool
    deficit_slots: int
    allocations: tuple[SubjectQuotaAllocation, ...]
    allocated_by_subject: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_slate_size": self.requested_slate_size,
            "target_allocated_total": self.target_allocated_total,
            "actual_allocated_total": self.actual_allocated_total,
            "total_available_candidates": self.total_available_candidates,
            "quota_conserved": self.quota_conserved,
            "deficit_slots": self.deficit_slots,
            "allocations": [item.to_dict() for item in self.allocations],
            "allocated_by_subject": dict(self.allocated_by_subject),
        }
