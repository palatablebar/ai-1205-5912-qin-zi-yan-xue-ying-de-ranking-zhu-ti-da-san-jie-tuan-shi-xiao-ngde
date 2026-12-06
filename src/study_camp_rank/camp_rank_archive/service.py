"""Service facade for M7 rank audit archive and atomic JSON snapshot export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from study_camp_rank.camp_profile_encoder.contracts import ParentSessionContext
from study_camp_rank.camp_rank_archive.archive_journal import (
    ArchiveJournalRepository,
    build_archive_entry,
)
from study_camp_rank.camp_rank_archive.contracts import (
    ArchiveRecordSummary,
    CampRankArchiveEntry,
)
from study_camp_rank.core.camp_wal_db import CampWalDatabase
from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostBatch
from study_camp_rank.group_seat_conserver.contracts import SubjectQuotaPlan
from study_camp_rank.subject_scatter_guard.contracts import ScatteredSlateResult


class ConfigHashMismatchError(ValueError):
    """Raised when attempting to archive a slate stamped with an outdated config_hash."""


class CampRankArchiveService:
    """Records rerank audit trails, enforces active config_hash, and exports snapshots."""

    def __init__(
        self,
        db: CampWalDatabase,
        config_hash: str = "default-v1",
        strategy_revision: int = 1,
        strict_hash_check: bool = True,
    ) -> None:
        self._repo = ArchiveJournalRepository(db)
        self._config_hash = config_hash
        self._strategy_revision = strategy_revision
        self._strict_hash_check = strict_hash_check
        self._config_history: list[tuple[int, str]] = [(strategy_revision, config_hash)]

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def strategy_revision(self) -> int:
        return self._strategy_revision

    @property
    def config_history(self) -> list[tuple[int, str]]:
        return list(self._config_history)

    def apply_strategy_config(
        self,
        config_hash: str,
        raw_params: dict[str, Any],
        revision: int | None = None,
    ) -> None:
        """Accept broadcasted config_hash update from camp_strategy_store."""
        _ = raw_params
        next_rev = self._strategy_revision + 1 if revision is None else int(revision)
        self._config_hash = config_hash
        self._strategy_revision = next_rev
        self._config_history.append((next_rev, config_hash))
        self._repo.record_config_event(config_hash=config_hash, revision=next_rev, source="strategy_broadcast")

    def archive_rerank(
        self,
        session: ParentSessionContext,
        cutoff_batch: CutoffBoostBatch,
        quota_plan: SubjectQuotaPlan,
        scattered_slate: ScatteredSlateResult,
        strategy_revision: int | None = None,
        config_hash: str | None = None,
    ) -> CampRankArchiveEntry:
        """Verify config_hash consistency and persist the rerank audit entry.

        Pass ``strategy_revision``/``config_hash`` to archive the exact version the
        slate was built with; omitted, the currently broadcast active version is used.
        """
        slate_hash = scattered_slate.config_hash
        entry_hash = config_hash if config_hash is not None else self._config_hash
        entry_revision = self._strategy_revision if strategy_revision is None else int(strategy_revision)
        if self._strict_hash_check and entry_hash != slate_hash:
            raise ConfigHashMismatchError(
                f"Slate config_hash {slate_hash!r} does not match archive config_hash {entry_hash!r}"
            )
        entry = build_archive_entry(
            session=session,
            cutoff_batch=cutoff_batch,
            quota_plan=quota_plan,
            scattered_slate=scattered_slate,
            strategy_revision=entry_revision,
            active_config_hash=entry_hash,
        )
        return self._repo.save_entry(entry)

    def list_recent(self, limit: int = 20) -> list[ArchiveRecordSummary]:
        """Return recent archive summaries from SQLite WAL."""
        return self._repo.fetch_recent(limit=limit)

    def export_snapshot(self, archive_id: str, output_path: Path | str) -> Path:
        """Export one archived rerank record atomically to JSON."""
        return self._repo.export_snapshot(archive_id=archive_id, target_path=output_path)
