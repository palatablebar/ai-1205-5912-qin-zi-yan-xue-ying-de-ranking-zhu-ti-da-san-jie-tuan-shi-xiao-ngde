"""Data contracts for camp profile normalization and session context."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

CANONICAL_SUBJECTS: tuple[str, ...] = (
    "astronomy",
    "intangible_heritage",
    "natural_history",
    "field_robotics",
    "marine_ecology",
)

CANONICAL_AGE_BANDS: tuple[str, ...] = ("4-6", "7-9", "10-12", "13-15")

SUBJECT_ALIASES: dict[str, str] = {
    "天文科普": "astronomy",
    "观星": "astronomy",
    "astronomy": "astronomy",
    "非遗手作": "intangible_heritage",
    "非遗": "intangible_heritage",
    "intangible_heritage": "intangible_heritage",
    "自然博物": "natural_history",
    "博物": "natural_history",
    "natural_history": "natural_history",
    "田野科考": "field_robotics",
    "工程科学": "field_robotics",
    "field_robotics": "field_robotics",
    "海洋生物": "marine_ecology",
    "marine_ecology": "marine_ecology",
}


@dataclass(frozen=True)
class ProfileSanitizeIssue:
    """Audit record describing a rejected or clamped camp field."""

    camp_id: str
    code: str
    field_name: str
    severity: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class NormalizedCampProfile:
    """Validated and normalized parent-child study camp candidate."""

    camp_id: str
    title: str
    subject_theme: str
    age_band: str
    remaining_seats: int
    min_group_size: int
    enrolled_count: int
    open_epoch: float
    cutoff_epoch: float
    open_ts: str
    cutoff_ts: str
    price_yuan: float
    location_district: str
    instructor_rating: float
    base_quality: float
    historical_ctr: float
    historical_group_cvr: float
    logged_position: int
    seat_pressure_ratio: float
    group_completion_ratio: float
    was_clamped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ParentSessionContext:
    """Normalized parent search query context for camp ranking."""

    session_id: str
    parent_id: str
    child_age: int
    preferred_age_band: str
    preferred_subjects: tuple[str, ...]
    district: str
    budget_yuan: float
    query_now_epoch: float
    query_now_ts: str
    slate_size: int

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["preferred_subjects"] = list(self.preferred_subjects)
        return data


@dataclass(frozen=True)
class NormalizedCampBatch:
    """Output batch produced by M1 encoder with  empty-batch protection."""

    profiles: tuple[NormalizedCampProfile, ...]
    issues: tuple[ProfileSanitizeIssue, ...] = field(default_factory=tuple)
    raw_count: int = 0
    valid_count: int = 0
    rejected_count: int = 0
    is_empty: bool = False
    degraded_mode: bool = False
    degraded_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "profiles": [item.to_dict() for item in self.profiles],
            "issues": [issue.to_dict() for issue in self.issues],
            "raw_count": self.raw_count,
            "valid_count": self.valid_count,
            "rejected_count": self.rejected_count,
            "is_empty": self.is_empty,
            "degraded_mode": self.degraded_mode,
            "degraded_reason": self.degraded_reason,
        }
