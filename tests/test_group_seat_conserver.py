"""Unit tests for M5 group_seat_conserver."""

from __future__ import annotations

import unittest

from study_camp_rank.camp_profile_encoder import CampProfileEncoderService
from study_camp_rank.cutoff_boost_timer import CutoffBoostTimerService
from study_camp_rank.group_seat_conserver import (
    GroupSeatConserverService,
    SeatConserverConfig,
)
from study_camp_rank.parent_click_estimator import ParentClickEstimatorService


class TestGroupSeatConserver(unittest.TestCase):
    """Independent tests for Largest Remainder subject slot allocation."""

    def setUp(self) -> None:
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.timer = CutoffBoostTimerService()
        self.conserver = GroupSeatConserverService(
            config=SeatConserverConfig(default_min_floor=1, default_max_cap=3)
        )

    def _prepare_cutoff_batch(self, subject_counts: dict[str, int], slate_size: int = 8):
        raw = []
        idx = 0
        for subj, cnt in subject_counts.items():
            for _ in range(cnt):
                idx += 1
                raw.append(
                    {
                        "camp_id": f"CAMP-{idx}",
                        "subject_theme": subj,
                        "age_band": "7-9",
                        "remaining_seats": 3,
                        "open_ts": "2026-12-01T00:00:00Z",
                        "cutoff_ts": "2026-12-05T15:00:00Z",
                    }
                )
        session = self.encoder.encode_session(
            {"session_id": "S-QUOTA", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": slate_size}
        )
        encoded = self.encoder.encode_catalog(raw)
        est = self.estimator.estimate(encoded, session)
        cutoff = self.timer.evaluate_batch(est, session)
        return cutoff, session

    def test_largest_remainder_exact_quota_conservation(self) -> None:
        """Sum of allocated subject slots strictly equals requested slate_size."""
        cutoff, session = self._prepare_cutoff_batch(
            {
                "astronomy": 4,
                "intangible_heritage": 3,
                "natural_history": 3,
                "field_robotics": 2,
                "marine_ecology": 2,
            },
            slate_size=8,
        )
        plan = self.conserver.plan_quotas(cutoff, session)
        self.assertTrue(self.conserver.verify_conservation(plan))
        self.assertEqual(plan.actual_allocated_total, 8)
        self.assertEqual(plan.deficit_slots, 0)
        for alloc in plan.allocations:
            self.assertLessEqual(alloc.allocated_slots, alloc.available_candidates)
            self.assertGreaterEqual(alloc.allocated_slots, 1)

    def test_conservation_under_skewed_supply_and_cap_relaxation(self) -> None:
        """Relaxes per-subject cap when needed so total slate quota never under-allocates."""
        cutoff, session = self._prepare_cutoff_batch(
            {"astronomy": 9, "intangible_heritage": 1},
            slate_size=8,
        )
        plan = self.conserver.plan_quotas(cutoff, session)
        self.assertTrue(plan.quota_conserved)
        self.assertEqual(plan.actual_allocated_total, 8)
        self.assertEqual(plan.allocated_by_subject["intangible_heritage"], 1)
        self.assertEqual(plan.allocated_by_subject["astronomy"], 7)

    def test_handles_slate_larger_than_supply_without_over_allocation(self) -> None:
        """When available camps < requested slate_size, allocates all available and reports deficit."""
        cutoff, session = self._prepare_cutoff_batch(
            {"astronomy": 2, "natural_history": 1},
            slate_size=10,
        )
        plan = self.conserver.plan_quotas(cutoff, session)
        self.assertTrue(plan.quota_conserved)
        self.assertEqual(plan.target_allocated_total, 3)
        self.assertEqual(plan.actual_allocated_total, 3)
        self.assertEqual(plan.deficit_slots, 7)

    def test_handles_slate_smaller_than_number_of_subjects(self) -> None:
        """When slate_size < subject count, trims cleanly while conserving target_total."""
        cutoff, session = self._prepare_cutoff_batch(
            {
                "astronomy": 2,
                "intangible_heritage": 2,
                "natural_history": 2,
                "field_robotics": 2,
                "marine_ecology": 2,
            },
            slate_size=3,
        )
        plan = self.conserver.plan_quotas(cutoff, session)
        self.assertTrue(plan.quota_conserved)
        self.assertEqual(plan.actual_allocated_total, 3)

    def test_empty_candidates_returns_zero_quota_plan(self) -> None:
        """Empty eligible pool yields zero allocated slots with explicit deficit."""
        cutoff, session = self._prepare_cutoff_batch({}, slate_size=6)
        plan = self.conserver.plan_quotas(cutoff, session)
        self.assertTrue(plan.quota_conserved)
        self.assertEqual(plan.actual_allocated_total, 0)
        self.assertEqual(plan.deficit_slots, 6)

    def test_update_config_adjusts_subject_weights(self) -> None:
        """Updating subject weights shifts largest remainder allocation toward boosted theme."""
        self.conserver.update_config(
            {
                "default_max_cap": 5,
                "subject_weights": {"marine_ecology": 0.90, "astronomy": 0.05},
            }
        )
        cutoff, session = self._prepare_cutoff_batch(
            {"astronomy": 5, "marine_ecology": 5},
            slate_size=6,
        )
        plan = self.conserver.plan_quotas(cutoff, session)
        self.assertGreater(
            plan.allocated_by_subject["marine_ecology"],
            plan.allocated_by_subject["astronomy"],
        )
