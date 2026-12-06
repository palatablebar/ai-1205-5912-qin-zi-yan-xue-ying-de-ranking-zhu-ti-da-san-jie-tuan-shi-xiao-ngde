"""Data contracts for sliding-window subject scatter reranking."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostedCamp


@dataclass(frozen=True)
class ScatterGuardConfig:
    """Sliding window diversity and repeat-suppression hyperparameters."""

    scatter_window: int = 2
    max_consecutive_same_subject: int = 1
    repeat_penalty: float = 0.22
    age_band_diversity_bonus: float = 0.05

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ScatteredCampSlot:
    """Final ranked camp slot with scatter penalty/bonus diagnostics."""

    rank_position: int
    camp: CutoffBoostedCamp
    effective_score: float
    scatter_penalty_applied: float
    diversity_bonus_applied: float
    violated_scatter_window: bool
    config_hash: str

    def to_dict(self) -> dict[str, Any]:
        prof = self.camp.estimated.profile
        return {
            "rank_position": self.rank_position,
            "camp_id": prof.camp_id,
            "title": prof.title,
            "subject_theme": prof.subject_theme,
            "age_band": prof.age_band,
            "remaining_seats": prof.remaining_seats,
            "enrolled_count": prof.enrolled_count,
            "min_group_size": prof.min_group_size,
            "cutoff_ts": prof.cutoff_ts,
            "seconds_to_cutoff": self.camp.seconds_to_cutoff,
            "price_yuan": prof.price_yuan,
            "boosted_score": self.camp.boosted_score,
            "effective_score": self.effective_score,
            "scatter_penalty_applied": self.scatter_penalty_applied,
            "diversity_bonus_applied": self.diversity_bonus_applied,
            "violated_scatter_window": self.violated_scatter_window,
            "ood_rejected": self.camp.estimated.ood_rejected,
            "config_hash": self.config_hash,
        }


@dataclass(frozen=True)
class ScatteredSlateResult:
    """Reranked slate output from subject scatter guard."""

    slots: tuple[ScatteredCampSlot, ...]
    config_hash: str
    scatter_window_used: int
    consecutive_violations: int
    unique_subjects_count: int
    cache_hit: bool
    degraded_mode: bool = False
    degraded_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "slots": [slot.to_dict() for slot in self.slots],
            "config_hash": self.config_hash,
            "scatter_window_used": self.scatter_window_used,
            "consecutive_violations": self.consecutive_violations,
            "unique_subjects_count": self.unique_subjects_count,
            "cache_hit": self.cache_hit,
            "degraded_mode": self.degraded_mode,
            "degraded_reason": self.degraded_reason,
        }
