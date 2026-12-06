"""Data contracts for parent click/group conversion estimation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from study_camp_rank.camp_profile_encoder.contracts import NormalizedCampProfile


@dataclass(frozen=True)
class EstimatorConfig:
    """Calibrated scoring and debiasing hyperparameters."""

    temperature: float = 1.15
    min_propensity_clip: float = 0.08
    position_decay_alpha: float = 0.35
    position_decay_gamma: float = 0.82
    ctr_weight: float = 0.48
    group_cvr_weight: float = 0.52
    ood_z_threshold: float = 3.2
    ood_prior_score: float = 0.18
    price_mean_yuan: float = 468.0
    price_std_yuan: float = 195.0
    quality_mean: float = 0.78
    quality_std: float = 0.11

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ParentClickEstimateItem:
    """Estimated click, group conversion, IPS weight, and calibrated logit for one camp."""

    profile: NormalizedCampProfile
    raw_logit: float
    calibrated_logit: float
    softmax_prob: float
    predicted_ctr: float
    predicted_group_cvr: float
    position_propensity: float
    ips_weight: float
    snips_weight: float
    age_match_score: float
    subject_affinity_score: float
    ood_z_score: float
    ood_rejected: bool
    ood_reasons: tuple[str, ...] = field(default_factory=tuple)
    estimator_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["ood_reasons"] = list(self.ood_reasons)
        return data


@dataclass(frozen=True)
class ParentClickEstimateBatch:
    """Batch output from parent click estimator including OOD circuit metrics."""

    items: tuple[ParentClickEstimateItem, ...]
    temperature_used: float
    ood_count: int
    ood_ratio: float
    circuit_tripped: bool
    degraded_mode: bool
    degraded_reason: str = ""
    scored_count: int = 0
    unscored_count: int = 0
    unscored_profiles: tuple[NormalizedCampProfile, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "temperature_used": self.temperature_used,
            "ood_count": self.ood_count,
            "ood_ratio": self.ood_ratio,
            "circuit_tripped": self.circuit_tripped,
            "degraded_mode": self.degraded_mode,
            "degraded_reason": self.degraded_reason,
            "scored_count": self.scored_count,
            "unscored_count": self.unscored_count,
            "unscored_profiles": [prof.to_dict() for prof in self.unscored_profiles],
        }
