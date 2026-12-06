"""Unit tests for M7 camp_rank_archive."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from study_camp_rank.camp_profile_encoder import CampProfileEncoderService
from study_camp_rank.camp_rank_archive import CampRankArchiveService
from study_camp_rank.camp_rank_archive.service import ConfigHashMismatchError
from study_camp_rank.core.camp_wal_db import CampWalDatabase
from study_camp_rank.cutoff_boost_timer import CutoffBoostTimerService
from study_camp_rank.group_seat_conserver import GroupSeatConserverService
from study_camp_rank.parent_click_estimator import ParentClickEstimatorService
from study_camp_rank.subject_scatter_guard import SubjectScatterGuardService


class TestCampRankArchive(unittest.TestCase):
    """Independent tests for SQLite WAL archive persistence and atomic JSON export."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = CampWalDatabase(db_path=Path(self.tmp_dir.name) / "archive_test.db")
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.timer = CutoffBoostTimerService(config_hash="arc-hash-1")
        self.conserver = GroupSeatConserverService()
        self.scatter = SubjectScatterGuardService(config_hash="arc-hash-1")
        self.archive = CampRankArchiveService(
            db=self.db,
            config_hash="arc-hash-1",
            strategy_revision=1,
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _run_sample_stages(self):
        session = self.encoder.encode_session(
            {"session_id": "S-ARC", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": 3}
        )
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "A-1",
                    "subject_theme": "astronomy",
                    "remaining_seats": 2,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T11:10:00Z",
                },
                {
                    "camp_id": "A-2",
                    "subject_theme": "intangible_heritage",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T12:10:00Z",
                },
                {
                    "camp_id": "A-EXP",
                    "subject_theme": "natural_history",
                    "remaining_seats": 2,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T09:50:00Z",
                },
            ]
        )
        est = self.estimator.estimate(batch, session)
        cutoff = self.timer.evaluate_batch(est, session)
        quota = self.conserver.plan_quotas(cutoff, session)
        scattered = self.scatter.rerank(cutoff, quota)
        return session, cutoff, quota, scattered

    def test_saves_and_lists_recent_archive_entries(self) -> None:
        """Persisted archive entry records config_hash, exclusions, and quota conservation."""
        session, cutoff, quota, scattered = self._run_sample_stages()
        entry = self.archive.archive_rerank(session, cutoff, quota, scattered)
        self.assertEqual(entry.config_hash, "arc-hash-1")
        self.assertEqual(entry.excluded_expired_count, 1)
        self.assertTrue(entry.quota_conserved)
        recent = self.archive.list_recent(limit=5)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0].archive_id, entry.archive_id)

    def test_atomic_json_snapshot_export_creates_clean_file(self) -> None:
        """Atomic export writes valid JSON without leaving temporary files behind."""
        session, cutoff, quota, scattered = self._run_sample_stages()
        entry = self.archive.archive_rerank(session, cutoff, quota, scattered)
        snapshot_path = Path(self.tmp_dir.name) / "exports" / "snapshot.json"
        written = self.archive.export_snapshot(entry.archive_id, snapshot_path)
        self.assertTrue(written.exists())
        loaded = json.loads(written.read_text(encoding="utf-8"))
        self.assertEqual(loaded["archive_id"], entry.archive_id)
        self.assertEqual(loaded["config_hash"], "arc-hash-1")
        leftover_tmps = list(snapshot_path.parent.glob("*.tmp"))
        self.assertEqual(leftover_tmps, [])

    def test_rejects_stale_config_hash_archive_write(self) -> None:
        """Strict archive guard rejects slate stamped with stale config_hash."""
        session, cutoff, quota, scattered = self._run_sample_stages()
        self.archive.apply_strategy_config("arc-hash-2", {}, revision=2)
        with self.assertRaises(ConfigHashMismatchError):
            self.archive.archive_rerank(session, cutoff, quota, scattered)

    def test_apply_strategy_config_records_history(self) -> None:
        """Applying strategy updates appends monotonic (revision, config_hash) history."""
        self.archive.apply_strategy_config("arc-hash-2", {}, revision=2)
        self.archive.apply_strategy_config("arc-hash-3", {}, revision=3)
        self.assertEqual(
            self.archive.config_history,
            [(1, "arc-hash-1"), (2, "arc-hash-2"), (3, "arc-hash-3")],
        )

    def test_export_unknown_archive_raises_key_error(self) -> None:
        """Exporting a non-existent archive_id raises KeyError."""
        with self.assertRaises(KeyError):
            self.archive.export_snapshot("ARC-MISSING", Path(self.tmp_dir.name) / "missing.json")

    def test_list_recent_respects_limit_and_descending_order(self) -> None:
        """Recent query returns newest archive entries first up to limit."""
        session, cutoff, quota, scattered = self._run_sample_stages()
        e1 = self.archive.archive_rerank(session, cutoff, quota, scattered)
        e2 = self.archive.archive_rerank(session, cutoff, quota, scattered)
        e3 = self.archive.archive_rerank(session, cutoff, quota, scattered)
        recent = self.archive.list_recent(limit=2)
        self.assertEqual([r.archive_id for r in recent], [e3.archive_id, e2.archive_id])
        self.assertNotEqual(e1.archive_id, e2.archive_id)


class TestArchivePinnedVersion(unittest.TestCase):
    """Archive records and exports must reflect the version a slate actually used."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = CampWalDatabase(db_path=Path(self.tmp_dir.name) / "archive_pin.db")
        self.encoder = CampProfileEncoderService()
        self.estimator = ParentClickEstimatorService()
        self.timer = CutoffBoostTimerService(config_hash="pin-hash-1")
        self.conserver = GroupSeatConserverService()
        self.scatter = SubjectScatterGuardService(config_hash="pin-hash-1")
        self.archive = CampRankArchiveService(
            db=self.db, config_hash="pin-hash-1", strategy_revision=1
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _run(self):
        session = self.encoder.encode_session(
            {"session_id": "S-PIN", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": 2}
        )
        batch = self.encoder.encode_catalog(
            [
                {
                    "camp_id": "P-1",
                    "subject_theme": "astronomy",
                    "remaining_seats": 2,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T12:10:00Z",
                },
                {
                    "camp_id": "P-2",
                    "subject_theme": "natural_history",
                    "remaining_seats": 3,
                    "open_ts": "2026-12-01T00:00:00Z",
                    "cutoff_ts": "2026-12-05T13:10:00Z",
                },
            ]
        )
        est = self.estimator.estimate(batch, session)
        cutoff = self.timer.evaluate_batch(est, session)
        quota = self.conserver.plan_quotas(cutoff, session)
        scattered = self.scatter.rerank(cutoff, quota)
        return session, cutoff, quota, scattered

    def test_archive_keeps_slate_version_after_concurrent_broadcast(self) -> None:
        """A slate built on v1 archives and exports as v1 even if head moved to v2."""
        session, cutoff, quota, scattered = self._run()
        self.archive.apply_strategy_config("pin-hash-2", {}, revision=2)
        entry = self.archive.archive_rerank(
            session,
            cutoff,
            quota,
            scattered,
            strategy_revision=1,
            config_hash="pin-hash-1",
        )
        self.assertEqual(entry.config_hash, "pin-hash-1")
        self.assertEqual(entry.strategy_revision, 1)
        snapshot = self.archive.export_snapshot(
            entry.archive_id, Path(self.tmp_dir.name) / "pinned.json"
        )
        payload = json.loads(snapshot.read_text(encoding="utf-8"))
        self.assertEqual(payload["config_hash"], "pin-hash-1")
        self.assertEqual(payload["strategy_revision"], 1)

    def test_archive_rejects_pinned_version_that_disagrees_with_slate(self) -> None:
        """Pinning a config_hash different from the slate must still be refused."""
        session, cutoff, quota, scattered = self._run()
        with self.assertRaises(ConfigHashMismatchError):
            self.archive.archive_rerank(
                session,
                cutoff,
                quota,
                scattered,
                strategy_revision=9,
                config_hash="pin-hash-OTHER",
            )
