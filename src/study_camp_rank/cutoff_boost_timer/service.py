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
from study_camp_rank.parent_click_estimator.contracts import ParentClickEstimateBatch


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

    def apply_strategy_config(self, config_hash: str, raw_params: dict[str, Any]) -> None:
        """Apply broadcasted strategy config_hash and purge stale boost cache."""
        merged = self._config.to_dict()
        for key in merged:
            if key in raw_params:
                merged[key] = raw_params[key]
        self._config = CutoffTimerConfig(
            urgent_horizon_sec=max(60.0, float(merged["urgent_horizon_sec"])),
            near_group_gap=max(0, int(merged["near_group_gap"])),
            max_urgency_boost=max(0.0, float(merged["max_urgency_boost"])),
            near_group_boost=max(0.0, float(merged["near_group_boost"])),
            low_seat_threshold=max(1, int(merged["low_seat_threshold"])),
        )
        if config_hash != self._config_hash:
            self._config_hash = config_hash
            self._boost_cache.clear()
        else:
            self._boost_cache.clear()

    def evaluate_batch(
        self,
        estimate_batch: ParentClickEstimateBatch,
        session: ParentSessionContext,
    ) -> CutoffBoostBatch:
        """Evaluate cutoff windows and sort active candidates by boosted_score."""
        if not estimate_batch.items:
            return CutoffBoostBatch(
                eligible_items=(),
                excluded_items=(),
                config_hash=self._config_hash,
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

        for item in estimate_batch.items:
            cache_key = (
                item.profile.camp_id,
                now_key,
                self._config_hash,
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
                    config=self._config,
                    config_hash=self._config_hash,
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
            config_hash=self._config_hash,
            cache_hits=hits,
            cache_misses=misses,
            degraded_mode=degraded,
            degraded_reason="all_camps_expired_or_sold_out" if degraded else "",
        )
