"""Service facade for M3 subject scatter guard with config_hash cache invalidation."""

from __future__ import annotations

from typing import Any

from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostBatch
from study_camp_rank.group_seat_conserver.contracts import SubjectQuotaPlan
from study_camp_rank.subject_scatter_guard.contracts import (
    ScatteredSlateResult,
    ScatterGuardConfig,
)
from study_camp_rank.subject_scatter_guard.subject_scatter import scatter_rerank_slate


def resolve_scatter_config(base: ScatterGuardConfig, raw_params: dict[str, Any]) -> ScatterGuardConfig:
    """Merge a strategy parameter patch into a validated frozen scatter config."""
    merged = base.to_dict()
    for key in merged:
        if key in raw_params:
            merged[key] = raw_params[key]
    return ScatterGuardConfig(
        scatter_window=max(2, int(merged["scatter_window"])),
        max_consecutive_same_subject=max(1, int(merged["max_consecutive_same_subject"])),
        repeat_penalty=max(0.0, float(merged["repeat_penalty"])),
        age_band_diversity_bonus=max(0.0, float(merged["age_band_diversity_bonus"])),
    )


class SubjectScatterGuardService:
    """Enforces subject-theme sliding-window scattering keyed by strategy config_hash."""

    def __init__(
        self,
        config: ScatterGuardConfig | None = None,
        config_hash: str = "default-v1",
    ) -> None:
        self._config = config or ScatterGuardConfig()
        self._config_hash = config_hash
        self._slate_cache: dict[tuple[str, tuple[tuple[str, float, int], ...], int], ScatteredSlateResult] = {}

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def config(self) -> ScatterGuardConfig:
        return self._config

    @property
    def cache_size(self) -> int:
        return len(self._slate_cache)

    def resolve_config(
        self,
        raw_params: dict[str, Any],
        base: ScatterGuardConfig | None = None,
    ) -> ScatterGuardConfig:
        """Return an immutable scatter config without mutating this service."""
        return resolve_scatter_config(base or self._config, raw_params)

    def apply_strategy_config(self, config_hash: str, raw_params: dict[str, Any]) -> None:
        """Apply broadcasted config_hash and purge cached scatter layouts."""
        self._config = resolve_scatter_config(self._config, raw_params)
        self._config_hash = config_hash
        self._slate_cache.clear()

    def rerank(
        self,
        cutoff_batch: CutoffBoostBatch,
        quota_plan: SubjectQuotaPlan,
    ) -> ScatteredSlateResult:
        """Scatter eligible camps using current config_hash and quota plan."""
        return self._rerank(
            cutoff_batch, quota_plan, self._config, self._config_hash
        )

    def rerank_with_config(
        self,
        cutoff_batch: CutoffBoostBatch,
        quota_plan: SubjectQuotaPlan,
        config: ScatterGuardConfig,
        config_hash: str,
    ) -> ScatteredSlateResult:
        """Scatter one slate with a pinned config snapshot instead of shared state."""
        return self._rerank(cutoff_batch, quota_plan, config, config_hash)

    def _rerank(
        self,
        cutoff_batch: CutoffBoostBatch,
        quota_plan: SubjectQuotaPlan,
        config: ScatterGuardConfig,
        config_hash: str,
    ) -> ScatteredSlateResult:
        signature = tuple(
            (c.camp_id, round(c.boosted_score, 5), c.estimated.profile.remaining_seats)
            for c in cutoff_batch.eligible_items
        )
        cache_key = (config_hash, signature, quota_plan.target_allocated_total)
        cached = self._slate_cache.get(cache_key)
        if cached is not None:
            return ScatteredSlateResult(
                slots=cached.slots,
                config_hash=cached.config_hash,
                scatter_window_used=cached.scatter_window_used,
                consecutive_violations=cached.consecutive_violations,
                unique_subjects_count=cached.unique_subjects_count,
                cache_hit=True,
                degraded_mode=cached.degraded_mode,
                degraded_reason=cached.degraded_reason,
            )

        result = scatter_rerank_slate(
            eligible_camps=cutoff_batch.eligible_items,
            quota_plan=quota_plan,
            config=config,
            config_hash=config_hash,
            cache_hit=False,
        )
        self._slate_cache[cache_key] = result
        return result
