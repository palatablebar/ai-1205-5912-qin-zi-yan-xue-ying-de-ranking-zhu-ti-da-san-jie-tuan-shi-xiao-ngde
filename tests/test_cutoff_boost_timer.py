"""Unit tests for M4 cutoff_boost_timer."""

from __future__ import annotations

import unittest

from study_camp_rank.camp_profile_encoder import CampProfileEncoderService
from study_camp_rank.cutoff_boost_timer import (
    CutoffBoostTimerService,
    CutoffTimerConfig,
)
from study_camp_rank.parent_click_estimator import ParentClickEstimatorService


class TestCutoffBoostTimer(unittest.TestCase):
    """Independent tests for [open, cutoff) half-open boundary and hash sync."""

    def setUp(self) -> None:
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.timer = CutoffBoostTimerService(
            config=CutoffTimerConfig(urgent_horizon_sec=7200.0, near_group_gap=2),
            config_hash="timer-v1",
        )
        self.session = self.encoder.encode_session(
            {"session_id": "S-TIME", "query_now_ts": "2026-12-05T10:00:00Z"}
        )

    def test_half_open_boundary_excludes_exact_cutoff_and_not_open(self) -> None:
        """[open, cutoff) rejects now == cutoff_ts and now < open_ts while allowing active."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "EXACT-CUTOFF",
                    "subject_theme": "astronomy",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T10:00:00Z",
                },
                {
                    "camp_id": "ONE-SEC-LEFT",
                    "subject_theme": "astronomy",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T10:00:01Z",
                },
                {
                    "camp_id": "NOT-YET-OPEN",
                    "subject_theme": "astronomy",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-05T10:00:01Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                },
                {
                    "camp_id": "EXACT-OPEN",
                    "subject_theme": "astronomy",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-05T10:00:00Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                },
            ]
        )
        est = self.estimator.estimate(batch, self.session)
        res = self.timer.evaluate_batch(est, self.session)
        eligible_ids = {item.camp_id for item in res.eligible_items}
        excluded_map = {item.camp_id: item.window_status for item in res.excluded_items}
        self.assertEqual(eligible_ids, {"ONE-SEC-LEFT", "EXACT-OPEN"})
        self.assertEqual(excluded_map["EXACT-CUTOFF"], "expired")
        self.assertEqual(excluded_map["NOT-YET-OPEN"], "not_open")

    def test_sold_out_camp_is_excluded(self) -> None:
        """Active time window with remaining_seats == 0 is excluded as sold_out."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "SOLD-OUT",
                    "subject_theme": "natural_history",
                    "remaining_seats": 0,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T15:00:00Z",
                }
            ]
        )
        est = self.estimator.estimate(batch, self.session)
        res = self.timer.evaluate_batch(est, self.session)
        self.assertEqual(len(res.eligible_items), 0)
        self.assertEqual(res.excluded_items[0].window_status, "sold_out")
        self.assertTrue(res.degraded_mode)

    def test_urgent_near_group_camp_receives_higher_boost(self) -> None:
        """Camp near cutoff and 1 seat away from group threshold outranks distant camp."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "DISTANT",
                    "subject_theme": "astronomy",
                    "remaining_seats": 8,
                    "min_group_size": 12,
                    "enrolled_count": 4,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-06T12:00:00Z",
                },
                {
                    "camp_id": "URGENT-GROUP",
                    "subject_theme": "astronomy",
                    "remaining_seats": 1,
                    "min_group_size": 10,
                    "enrolled_count": 9,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T10:30:00Z",
                },
            ]
        )
        est = self.estimator.estimate(batch, self.session)
        res = self.timer.evaluate_batch(est, self.session)
        self.assertEqual(res.eligible_items[0].camp_id, "URGENT-GROUP")
        self.assertGreater(res.eligible_items[0].urgency_boost, 0.0)
        self.assertGreater(res.eligible_items[0].near_group_boost, 0.0)
        self.assertGreater(res.eligible_items[0].scarcity_boost, 0.0)

    def test_strategy_config_hash_invalidates_boost_cache(self) -> None:
        """Updating config_hash purges boost memoization cache and alters boost."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "CACHE-ITEM",
                    "subject_theme": "astronomy",
                    "remaining_seats": 2,
                    "min_group_size": 8,
                    "enrolled_count": 7,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T11:00:00Z",
                }
            ]
        )
        est = self.estimator.estimate(batch, self.session)
        first = self.timer.evaluate_batch(est, self.session)
        self.assertEqual(first.cache_misses, 1)
        second = self.timer.evaluate_batch(est, self.session)
        self.assertEqual(second.cache_hits, 1)

        self.timer.apply_strategy_config("timer-v2", {"max_urgency_boost": 0.55})
        self.assertEqual(self.timer.cache_size, 0)
        third = self.timer.evaluate_batch(est, self.session)
        self.assertEqual(third.config_hash, "timer-v2")
        self.assertEqual(third.cache_misses, 1)
        self.assertGreater(third.eligible_items[0].urgency_boost, first.eligible_items[0].urgency_boost)

    def test_ood_item_boost_is_damped(self) -> None:
        """OOD-rejected items receive damped urgency boosts."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "OOD-URGENT",
                    "subject_theme": "astronomy",
                    "age_band": "13-15",
                    "remaining_seats": 1,
                    "min_group_size": 8,
                    "enrolled_count": 7,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T10:20:00Z",
                    "price_yuan": 18000.0,
                }
            ]
        )
        est = self.estimator.estimate(batch, self.session)
        res = self.timer.evaluate_batch(est, self.session)
        self.assertLess(res.eligible_items[0].total_boost, 0.15)

    def test_empty_estimate_batch_returns_degraded_cutoff_batch(self) -> None:
        """Empty estimator output propagates degraded state cleanly."""
        est = self.estimator.estimate(self.encoder.encode_catalog([]), self.session)
        res = self.timer.evaluate_batch(est, self.session)
        self.assertTrue(res.degraded_mode)
        self.assertEqual(len(res.eligible_items), 0)


class TestCutoffExcludesUnscoredCamps(unittest.TestCase):
    """Camps excluded before scoring still surface as structured exclusions."""

    def setUp(self) -> None:
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.timer = CutoffBoostTimerService(config_hash="timer-v1")
        self.session = self.encoder.encode_session(
            {"session_id": "S-UNSCORED", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": 4}
        )

    def test_unscored_expired_and_sold_out_appear_as_exclusions(self) -> None:
        """Pre-scoring filters land in excluded_items with the right window_status."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "ACTIVE",
                    "subject_theme": "astronomy",
                    "remaining_seats": 2,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T12:00:00Z",
                    "price_yuan": 450.0,
                },
                {
                    "camp_id": "EXPIRED",
                    "subject_theme": "astronomy",
                    "remaining_seats": 2,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T09:30:00Z",
                    "price_yuan": 19500.0,
                },
                {
                    "camp_id": "SOLD-OUT",
                    "subject_theme": "natural_history",
                    "remaining_seats": 0,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T13:00:00Z",
                },
            ]
        )
        est = self.estimator.estimate(batch, self.session)
        res = self.timer.evaluate_batch(est, self.session)
        self.assertEqual([item.camp_id for item in res.eligible_items], ["ACTIVE"])
        statuses = {item.camp_id: item.window_status for item in res.excluded_items}
        self.assertEqual(statuses, {"EXPIRED": "expired", "SOLD-OUT": "sold_out"})
