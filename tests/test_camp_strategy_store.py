"""Unit tests for M6 camp_strategy_store."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from study_camp_rank.camp_rank_archive import CampRankArchiveService
from study_camp_rank.camp_strategy_store import (
    CampStrategyStoreService,
    StrategyPublishRequest,
)
from study_camp_rank.core.camp_wal_db import CampWalDatabase, OptimisticLockError
from study_camp_rank.cutoff_boost_timer import CutoffBoostTimerService
from study_camp_rank.subject_scatter_guard import SubjectScatterGuardService


class TestCampStrategyStore(unittest.TestCase):
    """Independent tests for WAL BEGIN IMMEDIATE optimistic locks and hash broadcast."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "strategy_test.db"
        self.db = CampWalDatabase(db_path=self.db_path)
        self.scatter = SubjectScatterGuardService()
        self.timer = CutoffBoostTimerService()
        self.archive = CampRankArchiveService(db=self.db)
        self.store = CampStrategyStoreService(
            db=self.db,
            scatter_guard=self.scatter,
            cutoff_timer=self.timer,
            rank_archive=self.archive,
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_wal_mode_enabled_and_initial_seed(self) -> None:
        """Database operates in SQLite WAL mode with initial seeded revision 1."""
        self.assertEqual(self.db.journal_mode(), "wal")
        active = self.store.get_active_strategy()
        self.assertEqual(active.revision, 1)
        self.assertEqual(self.scatter.config_hash, active.config_hash)
        self.assertEqual(self.timer.config_hash, active.config_hash)
        self.assertEqual(self.archive.config_hash, active.config_hash)

    def test_optimistic_lock_rejects_stale_publish_version(self) -> None:
        """Publishing with stale expected_version raises OptimisticLockError."""
        rec2, _ = self.store.publish_strategy(
            StrategyPublishRequest(
                expected_version=1,
                strategy_name="weekend_v2",
                params={"scatter_guard": {"scatter_window": 3}},
            )
        )
        self.assertEqual(rec2.revision, 2)
        with self.assertRaises(OptimisticLockError):
            self.store.publish_strategy(
                StrategyPublishRequest(
                    expected_version=1,
                    strategy_name="stale_overwrite",
                    params={"scatter_guard": {"scatter_window": 4}},
                )
            )
        self.assertEqual(self.store.get_active_strategy().revision, 2)

    def test_publish_broadcasts_new_config_hash_to_three_modules(self) -> None:
        """Publish propagates new config_hash to scatter, timer, and archive."""
        rev1_hash = self.store.get_active_strategy().config_hash
        rec2, receipt = self.store.publish_strategy(
            StrategyPublishRequest(
                expected_version=1,
                strategy_name="weekend_v2",
                params={
                    "scatter_guard": {"scatter_window": 3},
                    "cutoff_timer": {"max_urgency_boost": 0.41},
                },
            )
        )
        self.assertNotEqual(rec2.config_hash, rev1_hash)
        self.assertEqual(
            set(receipt.propagated_modules),
            {"subject_scatter_guard", "cutoff_boost_timer", "camp_rank_archive"},
        )
        self.assertEqual(self.scatter.config_hash, rec2.config_hash)
        self.assertEqual(self.scatter.config.scatter_window, 3)
        self.assertEqual(self.timer.config_hash, rec2.config_hash)
        self.assertAlmostEqual(self.timer.config.max_urgency_boost, 0.41, places=4)
        self.assertEqual(self.archive.config_hash, rec2.config_hash)
        self.assertEqual(self.archive.strategy_revision, 2)

    def test_and_rollback_restores_hash_with_optimistic_lock(self) -> None:
        """ & Rollback requires latest expected_version and restores target hash."""
        rev1 = self.store.get_active_strategy()
        self.store.publish_strategy(
            StrategyPublishRequest(
                expected_version=1,
                strategy_name="weekend_v2",
                params={"scatter_guard": {"scatter_window": 4}},
            )
        )
        with self.assertRaises(OptimisticLockError):
            self.store.rollback_strategy(expected_version=1, target_revision=1)

        rolled, receipt = self.store.rollback_strategy(expected_version=2, target_revision=1)
        self.assertEqual(rolled.revision, 3)
        self.assertTrue(rolled.is_rollback)
        self.assertEqual(rolled.rollback_from_revision, 1)
        self.assertEqual(rolled.config_hash, rev1.config_hash)
        self.assertTrue(receipt.is_rollback)
        self.assertEqual(self.scatter.config_hash, rev1.config_hash)
        self.assertEqual(self.timer.config_hash, rev1.config_hash)
        self.assertEqual(self.archive.config_hash, rev1.config_hash)

    def test_circuit_breaker_publishes_and_broadcasts_fallback_hash(self) -> None:
        """Circuit breaker bumps revision and broadcasts conservative fallback config_hash."""
        rec, receipt = self.store.trigger_circuit_breaker("high_ood_ratio")
        self.assertTrue(receipt.is_circuit_break)
        self.assertEqual(rec.strategy_name, "safe_conservative_fallback")
        self.assertEqual(self.scatter.config.scatter_window, 3)
        self.assertEqual(self.archive.config_hash, rec.config_hash)

    def test_list_revisions_preserves_monotonic_history(self) -> None:
        """Revision history lists newest revisions first without mutating prior snapshots."""
        self.store.publish_strategy(
            StrategyPublishRequest(expected_version=1, strategy_name="v2", params={})
        )
        history = self.store.list_revisions(limit=10)
        self.assertEqual([r.revision for r in history], [2, 1])


class TestCircuitBreakerDebounce(unittest.TestCase):
    """Conservative fallback requires consecutive anomalies and stays idempotent."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = CampWalDatabase(db_path=Path(self.tmp_dir.name) / "breaker_test.db")
        self.scatter = SubjectScatterGuardService()
        self.timer = CutoffBoostTimerService()
        self.archive = CampRankArchiveService(db=self.db)
        self.store = CampStrategyStoreService(
            db=self.db,
            scatter_guard=self.scatter,
            cutoff_timer=self.timer,
            rank_archive=self.archive,
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_single_anomaly_does_not_switch_strategy(self) -> None:
        """One anomalous session must not flip the active revision to fallback."""
        initial = self.store.get_active_strategy()
        result = self.store.ensure_conservative_fallback("single_blip")
        self.assertIsNone(result)
        self.assertEqual(self.store.get_active_strategy().revision, initial.revision)
        self.assertEqual(self.store.consecutive_anomalies, 1)

    def test_healthy_session_resets_anomaly_streak(self) -> None:
        """A healthy session clears the streak so scattered blips never confirm."""
        self.store.observe_session_anomaly(True)
        self.store.observe_session_anomaly(False)
        self.assertEqual(self.store.consecutive_anomalies, 0)
        self.assertIsNone(self.store.ensure_conservative_fallback("isolated"))
        self.assertEqual(self.store.get_active_strategy().revision, 1)

    def test_consecutive_anomalies_confirm_single_fallback_revision(self) -> None:
        """Two consecutive anomalies switch once; further anomalies publish no new revision."""
        initial = self.store.get_active_strategy()
        self.assertIsNone(self.store.ensure_conservative_fallback("first"))
        record, receipt = self.store.ensure_conservative_fallback("second")
        self.assertEqual(record.revision, 2)
        self.assertNotEqual(record.config_hash, initial.config_hash)
        self.assertTrue(receipt.is_circuit_break)
        self.assertEqual(self.scatter.config_hash, record.config_hash)

        # Already conservative: confirmed again but publishes nothing new.
        again = self.store.ensure_conservative_fallback("third")
        self.assertIsNotNone(again)
        self.assertEqual(again[0].revision, 2)
        self.assertEqual(len(self.store.list_revisions(limit=10)), 2)
