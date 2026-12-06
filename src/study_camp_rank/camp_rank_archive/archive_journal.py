"""SQLite WAL archive journal and atomic JSON snapshot export for M7."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from study_camp_rank.camp_profile_encoder.contracts import ParentSessionContext
from study_camp_rank.camp_rank_archive.contracts import (
    ArchiveRecordSummary,
    CampRankArchiveEntry,
)
from study_camp_rank.core.camp_wal_db import CampWalDatabase, atomic_write_json
from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostBatch
from study_camp_rank.group_seat_conserver.contracts import SubjectQuotaPlan
from study_camp_rank.subject_scatter_guard.contracts import ScatteredSlateResult


def utc_now_iso() -> str:
    """Return current UTC timestamp in compact ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_archive_entry(
    session: ParentSessionContext,
    cutoff_batch: CutoffBoostBatch,
    quota_plan: SubjectQuotaPlan,
    scattered_slate: ScatteredSlateResult,
    strategy_revision: int,
    active_config_hash: str,
) -> CampRankArchiveEntry:
    """Assemble an immutable audit archive entry from pipeline outputs.

    ``active_config_hash``/``strategy_revision`` must be the version the slate was
    actually scored and reranked with, even if a concurrent publish has since
    advanced the global active revision.
    """
    excluded_summaries = tuple(
        {
            "camp_id": item.camp_id,
            "subject_theme": item.subject_theme,
            "window_status": item.window_status,
            "seconds_to_cutoff": item.seconds_to_cutoff,
        }
        for item in cutoff_batch.excluded_items
    )
    ood_count = sum(1 for item in cutoff_batch.eligible_items if item.estimated.ood_rejected)
    degraded = scattered_slate.degraded_mode or cutoff_batch.degraded_mode
    reason = scattered_slate.degraded_reason or cutoff_batch.degraded_reason
    archive_id = f"ARC-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
    return CampRankArchiveEntry(
        archive_id=archive_id,
        session_id=session.session_id,
        parent_id=session.parent_id,
        config_hash=active_config_hash,
        strategy_revision=strategy_revision,
        requested_slate_size=session.slate_size,
        allocated_total=quota_plan.actual_allocated_total,
        quota_conserved=quota_plan.quota_conserved,
        scatter_window_used=scattered_slate.scatter_window_used,
        consecutive_violations=scattered_slate.consecutive_violations,
        excluded_expired_count=len(cutoff_batch.excluded_items),
        ood_rejected_count=ood_count,
        degraded_mode=degraded,
        degraded_reason=reason,
        created_at=utc_now_iso(),
        ranked_slots=tuple(slot.to_dict() for slot in scattered_slate.slots),
        quota_allocations=tuple(alloc.to_dict() for alloc in quota_plan.allocations),
        excluded_summaries=excluded_summaries,
    )


class ArchiveJournalRepository:
    """Persists and queries camp rerank audit entries in SQLite WAL."""

    def __init__(self, db: CampWalDatabase) -> None:
        self._db = db

    def save_entry(self, entry: CampRankArchiveEntry) -> CampRankArchiveEntry:
        """Persist one archive record and audit event inside a WAL transaction."""
        payload = entry.to_dict()
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._db.immediate_tx() as conn:
            conn.execute(
                """
                INSERT INTO camp_rank_archives (
                    archive_id, session_id, config_hash, strategy_revision,
                    slate_size, allocated_total, degraded_mode, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.archive_id,
                    entry.session_id,
                    entry.config_hash,
                    entry.strategy_revision,
                    entry.requested_slate_size,
                    entry.allocated_total,
                    1 if entry.degraded_mode else 0,
                    payload_json,
                    entry.created_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO camp_audit_events (event_type, config_hash, detail_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    "RANK_ARCHIVE_RECORDED",
                    entry.config_hash,
                    json.dumps(
                        {
                            "archive_id": entry.archive_id,
                            "session_id": entry.session_id,
                            "allocated_total": entry.allocated_total,
                            "quota_conserved": entry.quota_conserved,
                            "degraded_mode": entry.degraded_mode,
                        },
                        ensure_ascii=False,
                    ),
                    entry.created_at,
                ),
            )
        return entry

    def record_config_event(self, config_hash: str, revision: int, source: str) -> None:
        """Record a strategy config_hash propagation event in the audit log."""
        with self._db.immediate_tx() as conn:
            conn.execute(
                """
                INSERT INTO camp_audit_events (event_type, config_hash, detail_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    "ARCHIVE_CONFIG_SYNC",
                    config_hash,
                    json.dumps({"revision": revision, "source": source}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def fetch_recent(self, limit: int = 20) -> list[ArchiveRecordSummary]:
        """Fetch recent archive summaries ordered newest-first."""
        safe_limit = max(1, min(200, int(limit)))
        conn = self._db.connect()
        try:
            rows = conn.execute(
                """
                SELECT archive_id, session_id, config_hash, strategy_revision,
                       slate_size, allocated_total, degraded_mode, payload_json, created_at
                FROM camp_rank_archives
                ORDER BY rowid DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            results: list[ArchiveRecordSummary] = []
            for row in rows:
                payload = json.loads(row["payload_json"])
                results.append(
                    ArchiveRecordSummary(
                        archive_id=str(row["archive_id"]),
                        session_id=str(row["session_id"]),
                        config_hash=str(row["config_hash"]),
                        strategy_revision=int(row["strategy_revision"]),
                        slate_size=int(row["slate_size"]),
                        allocated_total=int(row["allocated_total"]),
                        degraded_mode=bool(row["degraded_mode"]),
                        created_at=str(row["created_at"]),
                        payload=payload,
                    )
                )
            return results
        finally:
            conn.close()

    def fetch_by_id(self, archive_id: str) -> ArchiveRecordSummary | None:
        """Lookup a single archive entry by archive_id."""
        conn = self._db.connect()
        try:
            row = conn.execute(
                """
                SELECT archive_id, session_id, config_hash, strategy_revision,
                       slate_size, allocated_total, degraded_mode, payload_json, created_at
                FROM camp_rank_archives
                WHERE archive_id = ?
                """,
                (archive_id,),
            ).fetchone()
            if row is None:
                return None
            return ArchiveRecordSummary(
                archive_id=str(row["archive_id"]),
                session_id=str(row["session_id"]),
                config_hash=str(row["config_hash"]),
                strategy_revision=int(row["strategy_revision"]),
                slate_size=int(row["slate_size"]),
                allocated_total=int(row["allocated_total"]),
                degraded_mode=bool(row["degraded_mode"]),
                created_at=str(row["created_at"]),
                payload=json.loads(row["payload_json"]),
            )
        finally:
            conn.close()

    def export_snapshot(self, archive_id: str, target_path: Path | str) -> Path:
        """Atomically export a stored archive entry as a JSON snapshot file."""
        summary = self.fetch_by_id(archive_id)
        if summary is None:
            raise KeyError(f"Archive entry not found: {archive_id}")
        return atomic_write_json(target_path, summary.payload)
