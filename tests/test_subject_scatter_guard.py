"""Unit tests for M3 subject_scatter_guard."""

from __future__ import annotations

import unittest

from study_camp_rank.camp_profile_encoder import CampProfileEncoderService
from study_camp_rank.cutoff_boost_timer import CutoffBoostTimerService
from study_camp_rank.group_seat_conserver import GroupSeatConserverService
from study_camp_rank.parent_click_estimator import ParentClickEstimatorService
from study_camp_rank.subject_scatter_guard import (
    ScatterGuardConfig,
    SubjectScatterGuardService,
)


class TestSubjectScatterGuard(unittest.TestCase):
    """Independent tests for non-consecutive subject scattering and  cache invalidation."""

    def setUp(self) -> None:
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.timer = CutoffBoostTimerService()
        self.conserver = GroupSeatConserverService()
        self.scatter = SubjectScatterGuardService(config=ScatterGuardConfig(scatter_window=2), config_hash="hash-v1")
        self.session = self.encoder.encode_session(
            {"session_id": "S-SCAT", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": 6}
        )

    def _build_stage_inputs(self):
        raw_camps = [
            {
                "camp_id": "AST-1",
                "subject_theme": "astronomy",
                "age_band": "7-9",
                "remaining_seats": 2,
                "min_group_size": 10,
                "enrolled_count": 9,
                "open_ts": "2026-12-01T00:00:00Z",
                "cutoff_ts": "2026-12-05T11:00:00Z",
                "base_quality": 0.92,
                "historical_ctr": 0.25,
                "historical_group_cvr": 0.42,
            },
            {
                "camp_id": "AST-2",
                "subject_theme": "astronomy",
                "age_band": "10-12",
                "remaining_seats": 3,
                "min_group_size": 10,
                "enrolled_count": 8,
                "open_ts": "2026-12-01T00:00:00Z",
                "cutoff_ts": "2026-12-05T11:20:00Z",
                "base_quality": 0.90,
                "historical_ctr": 0.23,
                "historical_group_cvr": 0.40,
            },
            {
                "camp_id": "IH-1",
                "subject_theme": "intangible_heritage",
                "age_band": "7-9",
                "remaining_seats": 2,
                "min_group_size": 8,
                "enrolled_count": 7,
                "open_ts": "2026-12-01T00:00:00Z",
                "cutoff_ts": "2026-12-05T11:30:00Z",
                "base_quality": 0.87,
            },
            {
                "camp_id": "NH-1",
                "subject_theme": "natural_history",
                "age_band": "4-6",
                "remaining_seats": 4,
                "min_group_size": 8,
                "enrolled_count": 6,
                "open_ts": "2026-12-01T00:00:00Z",
                "cutoff_ts": "2026-12-05T13:00:00Z",
                "base_quality": 0.86,
            },
            {
                "camp_id": "FR-1",
                "subject_theme": "field_robotics",
                "age_band": "10-12",
                "remaining_seats": 3,
                "min_group_size": 8,
                "enrolled_count": 6,
                "open_ts": "2026-12-01T00:00:00Z",
                "cutoff_ts": "2026-12-05T14:00:00Z",
                "base_quality": 0.84,
            },
            {
                "camp_id": "ME-1",
                "subject_theme": "marine_ecology",
                "age_band": "7-9",
                "remaining_seats": 2,
                "min_group_size": 8,
                "enrolled_count": 7,
                "open_ts": "2026-12-01T00:00:00Z",
                "cutoff_ts": "2026-12-05T11:45:00Z",
                "base_quality": 0.85,
            },
        ]
        encoded = self.encoder.encode_catalog(raw_camps)
        est = self.estimator.estimate(encoded, self.session)
        cutoff = self.timer.evaluate_batch(est, self.session)
        quota = self.conserver.plan_quotas(cutoff, self.session)
        return cutoff, quota

    def test_prevents_consecutive_same_subject_clustering(self) -> None:
        """Adjacent slots never share the same subject when diverse quota is available."""
        cutoff, quota = self._build_stage_inputs()
        result = self.scatter.rerank(cutoff, quota)
        self.assertEqual(len(result.slots), 6)
        self.assertEqual(result.consecutive_violations, 0)
        subjects = [slot.camp.subject_theme for slot in result.slots]
        for idx in range(1, len(subjects)):
            self.assertNotEqual(subjects[idx], subjects[idx - 1])

    def test_config_hash_update_invalidates_cache_and_changes_window(self) -> None:
        """Publishing a new config_hash clears scatter cache and applies new window."""
        cutoff, quota = self._build_stage_inputs()
        first = self.scatter.rerank(cutoff, quota)
        self.assertFalse(first.cache_hit)
        second = self.scatter.rerank(cutoff, quota)
        self.assertTrue(second.cache_hit)
        self.assertEqual(self.scatter.cache_size, 1)

        self.scatter.apply_strategy_config(
            config_hash="hash-v2",
            raw_params={"scatter_window": 4, "repeat_penalty": 0.4},
        )
        self.assertEqual(self.scatter.cache_size, 0)
        self.assertEqual(self.scatter.config_hash, "hash-v2")
        third = self.scatter.rerank(cutoff, quota)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "hash-v2")
        self.assertEqual(third.scatter_window_used, 4)

    def test_preserves_total_quota_even_when_single_subject_dominates(self) -> None:
        """When only one subject exists, scatter relaxes with penalty instead of dropping items."""
        encoded = self.encoder.encode_catalog(
            [
                {
                    "camp_id": f"ONLY-AST-{i}",
                    "subject_theme": "astronomy",
                    "age_band": "7-9",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T15:00:00Z",
                }
                for i in range(4)
            ]
        )
        est = self.estimator.estimate(encoded, self.session)
        cutoff = self.timer.evaluate_batch(est, self.session)
        quota = self.conserver.plan_quotas(cutoff, self.session)
        result = self.scatter.rerank(cutoff, quota)
        self.assertEqual(len(result.slots), 4)
        self.assertGreater(result.consecutive_violations, 0)
        self.assertGreater(result.slots[1].scatter_penalty_applied, 0.0)

    def test_age_band_diversity_bonus_applied_on_transition(self) -> None:
        """Age bracket transition earns configured age_band_diversity_bonus."""
        cutoff, quota = self._build_stage_inputs()
        result = self.scatter.rerank(cutoff, quota)
        bonuses = [slot.diversity_bonus_applied for slot in result.slots[1:]]
        self.assertTrue(any(b > 0.0 for b in bonuses))

    def test_handles_empty_cutoff_batch_gracefully(self) -> None:
        """Empty eligible batch yields empty degraded ScatteredSlateResult."""
        encoded = self.encoder.encode_catalog([])
        est = self.estimator.estimate(encoded, self.session)
        cutoff = self.timer.evaluate_batch(est, self.session)
        quota = self.conserver.plan_quotas(cutoff, self.session)
        result = self.scatter.rerank(cutoff, quota)
        self.assertTrue(result.degraded_mode)
        self.assertEqual(len(result.slots), 0)

    def test_rank_positions_are_strictly_sequential(self) -> None:
        """Output rank_position values form 1..N without gaps."""
        cutoff, quota = self._build_stage_inputs()
        result = self.scatter.rerank(cutoff, quota)
        self.assertEqual([s.rank_position for s in result.slots], list(range(1, len(result.slots) + 1)))
