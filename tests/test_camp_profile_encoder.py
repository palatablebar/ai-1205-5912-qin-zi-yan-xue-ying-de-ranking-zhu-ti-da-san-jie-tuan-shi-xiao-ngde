"""Unit tests for M1 camp_profile_encoder."""

from __future__ import annotations

import math
import unittest
from pathlib import Path

from study_camp_rank.camp_profile_encoder import CampProfileEncoderService


class TestCampProfileEncoder(unittest.TestCase):
    """Independent tests for camp profile normalization and  empty-list guard."""

    def setUp(self) -> None:
        policy_file = Path(__file__).resolve().parents[1] / "configs" / "camp_rank_policies.json"
        self.service = CampProfileEncoderService(policy_path=policy_file)

    def test_empty_and_none_list_guard(self) -> None:
        """Empty or None camp lists return guarded empty batch without raising."""
        empty_batch = self.service.encode_catalog([])
        none_batch = self.service.encode_catalog(None)
        self.assertTrue(empty_batch.is_empty)
        self.assertTrue(empty_batch.degraded_mode)
        self.assertEqual(empty_batch.valid_count, 0)
        self.assertEqual(empty_batch.degraded_reason, "empty_candidate_list")
        self.assertTrue(none_batch.is_empty)
        self.assertTrue(none_batch.degraded_mode)

    def test_subject_aliases_and_age_band_normalization(self) -> None:
        """Chinese subject aliases normalize to canonical taxonomy codes."""
        batch = self.service.encode_catalog(
            [
                {
                    "camp_id": "C-1",
                    "title": "天文观测营",
                    "subject_theme": "天文科普",
                    "age_band": "7-9",
                    "remaining_seats": 3,
                    "min_group_size": 10,
                    "enrolled_count": 7,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T12:00:00Z",
                    "price_yuan": 480.0,
                },
                {
                    "camp_id": "C-2",
                    "title": "掐丝工坊",
                    "subject_theme": "非遗手作",
                    "age_band": "10-12",
                    "remaining_seats": 2,
                    "min_group_size": 8,
                    "enrolled_count": 6,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T13:00:00Z",
                    "price_yuan": 420.0,
                },
            ]
        )
        self.assertEqual(batch.valid_count, 2)
        self.assertEqual(batch.profiles[0].subject_theme, "astronomy")
        self.assertEqual(batch.profiles[1].subject_theme, "intangible_heritage")

    def test_rejects_negative_seats_and_inverted_window(self) -> None:
        """Records with negative seats or open_ts >= cutoff_ts are rejected with audit codes."""
        batch = self.service.encode_catalog(
            [
                {
                    "camp_id": "C-NEG",
                    "subject_theme": "astronomy",
                    "remaining_seats": -2,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T12:00:00Z",
                },
                {
                    "camp_id": "C-INV",
                    "subject_theme": "astronomy",
                    "remaining_seats": 4,
                    "open_ts": "2026-12-06T00:00:00Z",
                    "cutoff_ts": "2026-12-05T12:00:00Z",
                },
            ]
        )
        self.assertTrue(batch.is_empty)
        self.assertEqual(batch.rejected_count, 2)
        codes = {issue.code for issue in batch.issues}
        self.assertIn("INVALID_REMAINING_SEATS", codes)
        self.assertIn("INVALID_CUTOFF_WINDOW", codes)

    def test_clamps_nan_and_inf_numeric_fields(self) -> None:
        """Non-finite floats such as NaN and Inf are safely clamped to finite bounds."""
        batch = self.service.encode_catalog(
            [
                {
                    "camp_id": "C-NAN",
                    "subject_theme": "natural_history",
                    "remaining_seats": 3,
                    "min_group_size": 10,
                    "enrolled_count": 8,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T12:00:00Z",
                    "price_yuan": float("nan"),
                    "base_quality": float("inf"),
                    "historical_ctr": -0.5,
                }
            ]
        )
        self.assertEqual(batch.valid_count, 1)
        prof = batch.profiles[0]
        self.assertTrue(math.isfinite(prof.price_yuan))
        self.assertTrue(math.isfinite(prof.base_quality))
        self.assertGreaterEqual(prof.historical_ctr, 0.001)
        self.assertTrue(prof.was_clamped)

    def test_deduplicates_camp_ids(self) -> None:
        """Duplicate camp_id entries are skipped after the first occurrence."""
        row = {
            "camp_id": "C-DUP",
            "subject_theme": "marine_ecology",
            "remaining_seats": 4,
            "open_ts": "2026-12-01T00:00:00Z",
            "cutoff_ts": "2026-12-05T12:00:00Z",
        }
        batch = self.service.encode_catalog([row, dict(row)])
        self.assertEqual(batch.valid_count, 1)
        self.assertEqual(batch.rejected_count, 1)

    def test_session_encoding_and_summary(self) -> None:
        """Parent session encoding maps child_age and preferred Chinese subjects accurately."""
        session = self.service.encode_session(
            {
                "session_id": "S-1",
                "child_age": 11,
                "preferred_subjects": ["天文科普", "田野科考"],
                "slate_size": 6,
            }
        )
        self.assertEqual(session.preferred_age_band, "10-12")
        self.assertEqual(session.preferred_subjects, ("astronomy", "field_robotics"))
        self.assertEqual(session.slate_size, 6)
        summary = self.service.summarize_batch(self.service.encode_catalog([]))
        self.assertTrue(summary["is_empty"])
