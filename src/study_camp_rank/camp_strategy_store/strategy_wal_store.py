"""SQLite WAL BEGIN IMMEDIATE optimistic-lock repository for strategy revisions."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from study_camp_rank.camp_strategy_store.contracts import StrategyRevisionRecord
from study_camp_rank.core.camp_wal_db import (
    CampWalDatabase,
    OptimisticLockError,
    compute_config_hash,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StrategyWalRepository:
    """Manages versioned rerank strategy snapshots with BEGIN IMMEDIATE locking."""

    def __init__(self, db: CampWalDatabase) -> None:
        self._db = db

    def seed_if_empty(
        self,
        strategy_name: str,
        params: dict[str, Any],
        updated_by: str = "bootstrap",
    ) -> StrategyRevisionRecord:
        """Insert initial revision 1 atomically if no strategy head exists."""
        with self._db.immediate_tx() as conn:
            head = conn.execute(
                "SELECT active_revision FROM camp_strategy_head WHERE singleton_id = 1"
            ).fetchone()
            if head is not None:
                return self._fetch_revision_tx(conn, int(head["active_revision"]))

            config_hash = compute_config_hash({"strategy_name": strategy_name, "params": params})
            now = _now_iso()
            params_json = json.dumps(params, sort_keys=True, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO camp_strategy_revisions (
                    revision, strategy_name, config_hash, params_json,
                    updated_by, note, is_rollback, rollback_from_revision, created_at
                ) VALUES (1, ?, ?, ?, ?, ?, 0, NULL, ?)
                """,
                (strategy_name, config_hash, params_json, updated_by, "initial seed", now),
            )
            conn.execute(
                """
                INSERT INTO camp_strategy_head (singleton_id, active_revision, active_config_hash, updated_at)
                VALUES (1, 1, ?, ?)
                """,
                (config_hash, now),
            )
            return StrategyRevisionRecord(
                revision=1,
                strategy_name=strategy_name,
                config_hash=config_hash,
                params=dict(params),
                updated_by=updated_by,
                note="initial seed",
                is_rollback=False,
                rollback_from_revision=None,
                created_at=now,
            )

    def _fetch_revision_tx(self, conn: Any, revision: int) -> StrategyRevisionRecord:
        row = conn.execute(
            """
            SELECT revision, strategy_name, config_hash, params_json,
                   updated_by, note, is_rollback, rollback_from_revision, created_at
            FROM camp_strategy_revisions
            WHERE revision = ?
            """,
            (revision,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Strategy revision {revision} not found")
        return StrategyRevisionRecord(
            revision=int(row["revision"]),
            strategy_name=str(row["strategy_name"]),
            config_hash=str(row["config_hash"]),
            params=json.loads(row["params_json"]),
            updated_by=str(row["updated_by"]),
            note=str(row["note"]),
            is_rollback=bool(row["is_rollback"]),
            rollback_from_revision=int(row["rollback_from_revision"]) if row["rollback_from_revision"] is not None else None,
            created_at=str(row["created_at"]),
        )

    def get_active(self) -> StrategyRevisionRecord:
        """Read currently active strategy revision."""
        conn = self._db.connect()
        try:
            head = conn.execute(
                "SELECT active_revision FROM camp_strategy_head WHERE singleton_id = 1"
            ).fetchone()
            if head is None:
                raise KeyError("Strategy head has not been seeded")
            return self._fetch_revision_tx(conn, int(head["active_revision"]))
        finally:
            conn.close()

    def list_revisions(self, limit: int = 20) -> list[StrategyRevisionRecord]:
        """List strategy revisions ordered newest-first."""
        safe_limit = max(1, min(100, int(limit)))
        conn = self._db.connect()
        try:
            rows = conn.execute(
                """
                SELECT revision, strategy_name, config_hash, params_json,
                       updated_by, note, is_rollback, rollback_from_revision, created_at
                FROM camp_strategy_revisions
                ORDER BY revision DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            return [
                StrategyRevisionRecord(
                    revision=int(r["revision"]),
                    strategy_name=str(r["strategy_name"]),
                    config_hash=str(r["config_hash"]),
                    params=json.loads(r["params_json"]),
                    updated_by=str(r["updated_by"]),
                    note=str(r["note"]),
                    is_rollback=bool(r["is_rollback"]),
                    rollback_from_revision=int(r["rollback_from_revision"]) if r["rollback_from_revision"] is not None else None,
                    created_at=str(r["created_at"]),
                )
                for r in rows
            ]
        finally:
            conn.close()

    def publish_with_lock(
        self,
        expected_version: int,
        strategy_name: str,
        params: dict[str, Any],
        updated_by: str,
        note: str,
    ) -> StrategyRevisionRecord:
        """Publish next revision under BEGIN IMMEDIATE optimistic lock."""
        with self._db.immediate_tx() as conn:
            head = conn.execute(
                "SELECT active_revision FROM camp_strategy_head WHERE singleton_id = 1"
            ).fetchone()
            if head is None:
                raise OptimisticLockError("Strategy head not initialized")
            current_rev = int(head["active_revision"])
            if current_rev != int(expected_version):
                raise OptimisticLockError(
                    f"Optimistic lock conflict: expected_version={expected_version}, active_revision={current_rev}"
                )

            next_rev = current_rev + 1
            config_hash = compute_config_hash({"strategy_name": strategy_name, "params": params})
            now = _now_iso()
            params_json = json.dumps(params, sort_keys=True, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO camp_strategy_revisions (
                    revision, strategy_name, config_hash, params_json,
                    updated_by, note, is_rollback, rollback_from_revision, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, ?)
                """,
                (next_rev, strategy_name, config_hash, params_json, updated_by, note, now),
            )
            conn.execute(
                """
                UPDATE camp_strategy_head
                SET active_revision = ?, active_config_hash = ?, updated_at = ?
                WHERE singleton_id = 1
                """,
                (next_rev, config_hash, now),
            )
            conn.execute(
                """
                INSERT INTO camp_audit_events (event_type, config_hash, detail_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    "STRATEGY_PUBLISHED",
                    config_hash,
                    json.dumps({"revision": next_rev, "updated_by": updated_by, "note": note}, ensure_ascii=False),
                    now,
                ),
            )
            return StrategyRevisionRecord(
                revision=next_rev,
                strategy_name=strategy_name,
                config_hash=config_hash,
                params=dict(params),
                updated_by=updated_by,
                note=note,
                is_rollback=False,
                rollback_from_revision=None,
                created_at=now,
            )

    def rollback_with_lock(
        self,
        expected_version: int,
        target_revision: int,
        updated_by: str,
        note: str,
    ) -> StrategyRevisionRecord:
        """Rollback to a historical revision under BEGIN IMMEDIATE optimistic lock."""
        with self._db.immediate_tx() as conn:
            head = conn.execute(
                "SELECT active_revision FROM camp_strategy_head WHERE singleton_id = 1"
            ).fetchone()
            if head is None:
                raise OptimisticLockError("Strategy head not initialized")
            current_rev = int(head["active_revision"])
            if current_rev != int(expected_version):
                raise OptimisticLockError(
                    f"Optimistic lock conflict on rollback: expected={expected_version}, active={current_rev}"
                )

            target = self._fetch_revision_tx(conn, int(target_revision))
            next_rev = current_rev + 1
            now = _now_iso()
            params_json = json.dumps(target.params, sort_keys=True, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO camp_strategy_revisions (
                    revision, strategy_name, config_hash, params_json,
                    updated_by, note, is_rollback, rollback_from_revision, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    next_rev,
                    target.strategy_name,
                    target.config_hash,
                    params_json,
                    updated_by,
                    note,
                    target.revision,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE camp_strategy_head
                SET active_revision = ?, active_config_hash = ?, updated_at = ?
                WHERE singleton_id = 1
                """,
                (next_rev, target.config_hash, now),
            )
            conn.execute(
                """
                INSERT INTO camp_audit_events (event_type, config_hash, detail_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    "STRATEGY_ROLLED_BACK",
                    target.config_hash,
                    json.dumps(
                        {"revision": next_rev, "rollback_from": target.revision, "updated_by": updated_by},
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
            return StrategyRevisionRecord(
                revision=next_rev,
                strategy_name=target.strategy_name,
                config_hash=target.config_hash,
                params=dict(target.params),
                updated_by=updated_by,
                note=note,
                is_rollback=True,
                rollback_from_revision=target.revision,
                created_at=now,
            )
