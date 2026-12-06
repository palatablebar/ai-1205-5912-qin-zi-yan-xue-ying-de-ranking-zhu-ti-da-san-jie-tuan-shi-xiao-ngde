"""Unit tests for M2 parent_click_estimator."""

from __future__ import annotations

import math
import unittest

from study_camp_rank.camp_profile_encoder import CampProfileEncoderService
from study_camp_rank.parent_click_estimator import (
    EstimatorConfig,
    ParentClickEstimatorService,
)


class TestParentClickEstimator(unittest.TestCase):
    """Independent tests for IPS debiasing, Softmax, and OOD."""

    def setUp(self) -> None:
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.session = self.encoder.encode_session(
            {
                "session_id": "S-EST",
                "child_age": 8,
                "preferred_subjects": ["astronomy", "natural_history"],
                "budget_yuan": 550.0,
                "query_now_ts": "2026-12-05T10:00:00Z",
            }
        )

    def test_ips_position_debiasing_clip_prevents_explosion(self) -> None:
        """Deep logged_position uses clipped IPS weight instead of unbounded division."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "POS-1",
                    "subject_theme": "astronomy",
                    "age_band": "7-9",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                    "price_yuan": 450.0,
                    "logged_position": 1,
                },
                {
                    "camp_id": "POS-500",
                    "subject_theme": "astronomy",
                    "age_band": "7-9",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                    "price_yuan": 450.0,
                    "logged_position": 500,
                },
            ]
        )
        res = self.estimator.estimate(batch, self.session)
        pos1, pos500 = res.items[0], res.items[1]
        self.assertEqual(pos1.ips_weight, 1.0)
        max_allowed = 1.0 / self.estimator.config.min_propensity_clip
        self.assertAlmostEqual(pos500.ips_weight, max_allowed, places=4)
        self.assertTrue(math.isfinite(pos500.estimator_score))

    def test_local_max_shifted_softmax_handles_extreme_logits(self) -> None:
        """Max-shifted Softmax stays finite and sums to 1.0 on extreme logits."""
        extreme_pos = self.estimator.calibrate_probabilities([5000.0, 4999.0, 4990.0], temperature=1.0)
        extreme_neg = self.estimator.calibrate_probabilities([-5000.0, -5001.0, -5005.0], temperature=0.5)
        self.assertTrue(all(math.isfinite(p) for p in extreme_pos))
        self.assertTrue(all(math.isfinite(p) for p in extreme_neg))
        self.assertAlmostEqual(sum(extreme_pos), 1.0, places=6)
        self.assertAlmostEqual(sum(extreme_neg), 1.0, places=6)
        self.assertGreater(extreme_pos[0], extreme_pos[2])

    def test_ood_rejection_and_temperature_clamping(self) -> None:
        """Extreme OOD price/age outliers are rejected and routed to conservative prior."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "IN-DIST",
                    "subject_theme": "astronomy",
                    "age_band": "7-9",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                    "price_yuan": 460.0,
                    "base_quality": 0.86,
                    "historical_ctr": 0.22,
                    "historical_group_cvr": 0.38,
                },
                {
                    "camp_id": "OOD-OUTLIER",
                    "subject_theme": "astronomy",
                    "age_band": "13-15",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                    "price_yuan": 19500.0,
                    "base_quality": 0.99,
                    "historical_ctr": 0.96,
                    "historical_group_cvr": 0.98,
                },
            ]
        )
        self.estimator.update_config({"temperature": 0.0})
        self.assertGreater(self.estimator.config.temperature, 0.0)
        res = self.estimator.estimate(batch, self.session)
        in_dist, outlier = res.items[0], res.items[1]
        self.assertFalse(in_dist.ood_rejected)
        self.assertTrue(outlier.ood_rejected)
        self.assertIn("price_outlier", outlier.ood_reasons)
        self.assertEqual(outlier.estimator_score, self.estimator.config.ood_prior_score)
        self.assertGreater(in_dist.estimator_score, outlier.estimator_score)

    def test_circuit_trips_when_ood_ratio_exceeds_threshold(self) -> None:
        """High OOD share trips the estimator circuit breaker cleanly."""
        svc = ParentClickEstimatorService(config=EstimatorConfig(), max_ood_ratio=0.4)
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "OOD-1",
                    "subject_theme": "astronomy",
                    "age_band": "13-15",
                    "remaining_seats": 2,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                    "price_yuan": 12000.0,
                }
            ]
        )
        res = svc.estimate(batch, self.session)
        self.assertTrue(res.circuit_tripped)
        self.assertTrue(res.degraded_mode)
        self.assertEqual(res.degraded_reason, "ood_ratio_circuit_tripped")

    def test_empty_batch_returns_degraded_output(self) -> None:
        """Estimator handles empty normalized batch cleanly."""
        empty = self.encoder.encode_catalog([])
        res = self.estimator.estimate(empty, self.session)
        self.assertTrue(res.degraded_mode)
        self.assertEqual(len(res.items), 0)

    def test_snips_weights_normalize_to_unit_mean(self) -> None:
        """Self-normalized IPS weights average to 1.0 across a non-empty batch."""
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": f"C-{pos}",
                    "subject_theme": "natural_history",
                    "age_band": "7-9",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T14:00:00Z",
                    "logged_position": pos,
                }
                for pos in (1, 3, 7, 12)
            ]
        )
        res = self.estimator.estimate(batch, self.session)
        mean_snips = sum(item.snips_weight for item in res.items) / len(res.items)
        self.assertAlmostEqual(mean_snips, 1.0, places=4)


class TestEstimatorPrecisionExclusion(unittest.TestCase):
    """Expired/not-open/sold-out camps must not be precision-scored or trip the breaker."""

    def setUp(self) -> None:
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.session = self.encoder.encode_session(
            {"session_id": "S-EXCL", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": 4}
        )

    def _camp(self, camp_id: str, **overrides):
        base = {
            "camp_id": camp_id,
            "subject_theme": "astronomy",
            "age_band": "7-9",
            "remaining_seats": 3,
            "open_ts": "2026-12-01T00:00:00Z",
            "cutoff_ts": "2026-12-05T14:00:00Z",
            "price_yuan": 450.0,
        }
        base.update(overrides)
        return base

    def test_expired_and_sold_out_excluded_from_scores_and_ood_ratio(self) -> None:
        """Unbookable camps are unscored and never counted in the OOD circuit ratio."""
        batch = self.encoder.encode_catalog(
            [
                self._camp("OK-1"),
                # Expired but with extreme OOD features: must not inflate ood_ratio.
                self._camp(
                    "EXPIRED-OOD",
                    cutoff_ts="2026-12-05T09:59:59Z",
                    price_yuan=19500.0,
                    historical_ctr=0.97,
                ),
                self._camp("SOLD-OUT", remaining_seats=0),
                self._camp("NOT-OPEN", open_ts="2026-12-05T12:00:00Z"),
            ]
        )
        res = self.estimator.estimate(batch, self.session)
        scored_ids = {item.profile.camp_id for item in res.items}
        self.assertEqual(scored_ids, {"OK-1"})
        self.assertEqual(res.scored_count, 1)
        self.assertEqual(res.unscored_count, 3)
        self.assertEqual(res.ood_count, 0)
        self.assertEqual(res.ood_ratio, 0.0)
        self.assertFalse(res.circuit_tripped)

    def test_only_unbookable_candidates_degrade_without_circuit(self) -> None:
        """A slate with nothing bookable degrades but does not trip a fallback switch."""
        batch = self.encoder.encode_catalog(
            [
                self._camp("EXPIRED", cutoff_ts="2026-12-05T09:00:00Z", price_yuan=19500.0),
                self._camp("SOLD-OUT", remaining_seats=0),
            ]
        )
        res = self.estimator.estimate(batch, self.session)
        self.assertEqual(res.items, ())
        self.assertFalse(res.circuit_tripped)
        self.assertTrue(res.degraded_mode)
        self.assertEqual(res.degraded_reason, "no_bookable_candidates")
        self.assertEqual(res.unscored_count, 2)
