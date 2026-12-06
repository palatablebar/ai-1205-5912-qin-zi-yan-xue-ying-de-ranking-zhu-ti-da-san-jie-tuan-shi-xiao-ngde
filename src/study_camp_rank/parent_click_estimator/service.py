"""Service facade for M2 parent click and group conversion estimation."""

from __future__ import annotations

from typing import Any

from study_camp_rank.camp_profile_encoder.contracts import (
    NormalizedCampBatch,
    ParentSessionContext,
)
from study_camp_rank.parent_click_estimator.click_group_scorer import (
    max_shifted_softmax,
    score_camp_candidates,
)
from study_camp_rank.parent_click_estimator.contracts import (
    EstimatorConfig,
    ParentClickEstimateBatch,
)


def resolve_estimator_config(
    base: EstimatorConfig,
    raw_params: dict[str, Any],
) -> EstimatorConfig:
    """Merge a strategy parameter patch into a validated frozen estimator config."""
    merged = base.to_dict()
    for key in merged:
        if key in raw_params:
            merged[key] = float(raw_params[key])
    merged["temperature"] = max(0.05, float(merged["temperature"]))
    merged["min_propensity_clip"] = min(0.95, max(0.01, float(merged["min_propensity_clip"])))
    return EstimatorConfig(**merged)


class ParentClickEstimatorService:
    """Computes IPS-debiased, temperature-calibrated, OOD-guarded camp scores."""

    def __init__(
        self,
        config: EstimatorConfig | None = None,
        max_ood_ratio: float = 0.65,
    ) -> None:
        self._config = config or EstimatorConfig()
        self._max_ood_ratio = max_ood_ratio

    @property
    def config(self) -> EstimatorConfig:
        return self._config

    @property
    def max_ood_ratio(self) -> float:
        return self._max_ood_ratio

    def resolve_config(
        self,
        raw_params: dict[str, Any],
        base: EstimatorConfig | None = None,
    ) -> EstimatorConfig:
        """Return an immutable estimator config without mutating this service."""
        return resolve_estimator_config(base or self._config, raw_params)

    def update_config(self, raw_params: dict[str, Any]) -> EstimatorConfig:
        """Update estimator calibration settings from a strategy parameter payload."""
        self._config = resolve_estimator_config(self._config, raw_params)
        return self._config

    def estimate(
        self,
        batch: NormalizedCampBatch,
        session: ParentSessionContext,
        config: EstimatorConfig | None = None,
    ) -> ParentClickEstimateBatch:
        """Score normalized camp profiles for the parent session.

        ``config`` lets a caller pin an immutable strategy snapshot so one slate is
        scored with exactly the same version even if a publish lands concurrently.
        """
        active_config = config or self._config
        if batch.is_empty:
            return ParentClickEstimateBatch(
                items=(),
                temperature_used=active_config.temperature,
                ood_count=0,
                ood_ratio=0.0,
                circuit_tripped=False,
                degraded_mode=True,
                degraded_reason=batch.degraded_reason or "empty_candidate_batch",
            )
        return score_camp_candidates(
            profiles=batch.profiles,
            session=session,
            config=active_config,
            max_ood_ratio=self._max_ood_ratio,
        )

    def calibrate_probabilities(self, logits: list[float], temperature: float | None = None) -> list[float]:
        """Expose max-shifted Softmax probability calibration for diagnostics."""
        temp = self._config.temperature if temperature is None else temperature
        return max_shifted_softmax(logits, temperature=temp)
