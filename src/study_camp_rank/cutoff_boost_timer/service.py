"""Service facade for M4 cutoff boost timer with versioned cache invalidation."""

from __future__ import annotations

from typing import Any

from study_camp_rank.camp_profile_encoder.contracts import ParentSessionContext
from study_camp_rank.cutoff_boost_timer.contracts import (
    CutoffBoostBatch,
    CutoffBoostedCamp,
    CutoffTimerConfig,
)
from study_camp_rank.cutoff_boost_timer.cutoff_timer import evaluate_cutoff_window
from study_camp_rank.parent_click_estimator.click_group_scorer import build_unscored_estimate_item
from study_camp_rank.parent_click_estimator.contracts import ParentClickEstimateBatch


def resolve_cutoff_config(base: CutoffTimerConfig, raw_params: dict[str, Any]) -> CutoffTimerConfig:
    """Merge a strategy parameter patch into a validated frozen cutoff config."""
    merged = base.to_dict()
    for key in merged:
        if key in raw_params:
            merged[key] = raw_params[key]
    return CutoffTimerConfig(
        urgent_horizon_sec=max(60.0, float(merged["urgent_horizon_sec"])),
        near_group_gap=max(0, int(merged["near_group_gap"])),
        max_urgency_boost=max(0.0, float(merged["max_urgency_boost"])),
        near_group_boost=max(0.0, float(merged["near_group_boost"])),
        low_seat_threshold=max(1, int(merged["low_seat_threshold"])),
    )


class CutoffBoostTimerService:
    """Applies half-open [open, cutoff) filtering and strategy-hash-keyed boost caching."""

    def __init__(
        self,
        config: CutoffTimerConfig | None = None,
        config_hash: str = "default-v1",
    ) -> None:
        self._config = config or CutoffTimerConfig()
        self._config_hash = config_hash
        self._boost_cache: dict[tuple[str, int, str, int, int], CutoffBoostedCamp] = {}

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def config(self) -> CutoffTimerConfig:
        return self._config

    @property
    def cache_size(self) -> int:
        return len(self._boost_cache)

    def resolve_config(
        self,
        raw_params: dict[str, Any],
        base: CutoffTimerConfig | None = None,
    ) -> CutoffTimerConfig:
        """Return an immutable cutoff config without mutating this service."""
        return resolve_cutoff_config(base or self._config, raw_params)

    def apply_strategy_config(self, config_hash: str, raw_params: dict[str, Any]) -> None:
        """Apply broadcasted strategy config_hash and purge stale boost cache."""
        self._config = resolve_cutoff_config(self._config, raw_params)
        self._config_hash = config_hash
        self._boost_cache.clear()

    def evaluate_batch(
        self,
        estimate_batch: ParentClickEstimateBatch,
        session: ParentSessionContext,
    ) -> CutoffBoostBatch:
        """Evaluate cutoff windows and sort active candidates by boosted_score."""
        return self._evaluate_batch(
            estimate_batch, session, self._config, self._config_hash
        )

    def evaluate_batch_with_config(
        self,
        estimate_batch: ParentClickEstimateBatch,
        session: ParentSessionContext,
        config: CutoffTimerConfig,
        config_hash: str,
    ) -> CutoffBoostBatch:
        """Evaluate one slate with a pinned config snapshot instead of shared state."""
        return self._evaluate_batch(estimate_batch, session, config, config_hash)

    def _evaluate_batch(
        self,
        estimate_batch: ParentClickEstimateBatch,
        session: ParentSessionContext,
        config: CutoffTimerConfig,
        config_hash: str,
    ) -> CutoffBoostBatch:
        if not estimate_batch.items and not estimate_batch.unscored_profiles:
            return CutoffBoostBatch(
                eligible_items=(),
                excluded_items=(),
                config_hash=config_hash,
                cache_hits=0,
                cache_misses=0,
                degraded_mode=True,
                degraded_reason=estimate_batch.degraded_reason or "no_estimated_candidates",
            )

        eligible: list[CutoffBoostedCamp] = []
        excluded: list[CutoffBoostedCamp] = []
        hits = 0
        misses = 0
        now_key = int(session.query_now_epoch)

        # Camps already filtered before scoring (expired/not-open/sold-out) never
        # enter ranking; classify them as exclusions so the audit trail stays complete.
        for profile in estimate_batch.unscored_profiles:
            result = evaluate_cutoff_window(
                item=build_unscored_estimate_item(profile),
                now_epoch=session.query_now_epoch,
                config=config,
                config_hash=config_hash,
            )
            excluded.append(result)
            misses += 1

        for item in estimate_batch.items:
            cache_key = (
                item.profile.camp_id,
                now_key,
                config_hash,
                item.profile.remaining_seats,
                item.profile.enrolled_count,
            )
            cached = self._boost_cache.get(cache_key)
            if cached is not None and cached.estimated.estimator_score == item.estimator_score:
                result = cached
                hits += 1
            else:
                result = evaluate_cutoff_window(
                    item=item,
                    now_epoch=session.query_now_epoch,
                    config=config,
                    config_hash=config_hash,
                )
                self._boost_cache[cache_key] = result
                misses += 1

            if result.eligible:
                eligible.append(result)
            else:
                excluded.append(result)

        eligible.sort(
            key=lambda entry: (-entry.boosted_score, entry.seconds_to_cutoff, entry.camp_id)
        )
        degraded = len(eligible) == 0
        return CutoffBoostBatch(
            eligible_items=tuple(eligible),
            excluded_items=tuple(excluded),
            config_hash=config_hash,
            cache_hits=hits,
            cache_misses=misses,
            degraded_mode=degraded,
            degraded_reason="all_camps_expired_or_sold_out" if degraded else "",
        )
