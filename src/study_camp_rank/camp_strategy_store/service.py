"""Service facade for M6 strategy store and cross-module config_hash broadcast."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from study_camp_rank.camp_rank_archive.service import CampRankArchiveService
from study_camp_rank.camp_strategy_store.contracts import (
    StrategyBroadcastReceipt,
    StrategyPublishRequest,
    StrategyRevisionRecord,
)
from study_camp_rank.camp_strategy_store.strategy_wal_store import StrategyWalRepository
from study_camp_rank.core.camp_wal_db import CampWalDatabase
from study_camp_rank.cutoff_boost_timer.service import CutoffBoostTimerService
from study_camp_rank.subject_scatter_guard.service import SubjectScatterGuardService


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in patch.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


class CampStrategyStoreService:
    """Publishes/rolls back strategies with WAL locking and broadcasts config_hash."""

    def __init__(
        self,
        db: CampWalDatabase,
        scatter_guard: SubjectScatterGuardService | None = None,
        cutoff_timer: CutoffBoostTimerService | None = None,
        rank_archive: CampRankArchiveService | None = None,
        defaults_path: str | Path | None = None,
    ) -> None:
        self._repo = StrategyWalRepository(db)
        self._scatter_guard = scatter_guard
        self._cutoff_timer = cutoff_timer
        self._rank_archive = rank_archive
        initial_defaults = self._load_defaults(defaults_path)
        seeded = self._repo.seed_if_empty(
            strategy_name=str(initial_defaults.get("strategy_name", "weekend_study_camp_v1")),
            params=initial_defaults,
        )
        self._broadcast(seeded, is_rollback=seeded.is_rollback, is_circuit_break=False)

    @staticmethod
    def _load_defaults(defaults_path: str | Path | None) -> dict[str, Any]:
        if defaults_path and Path(defaults_path).exists():
            return json.loads(Path(defaults_path).read_text(encoding="utf-8"))
        return {
            "strategy_name": "weekend_study_camp_v1",
            "slate_size": 8,
            "estimator": {
                "temperature": 1.15,
                "min_propensity_clip": 0.08,
                "ood_z_threshold": 3.2,
            },
            "cutoff_timer": {
                "urgent_horizon_sec": 7200,
                "near_group_gap": 2,
                "max_urgency_boost": 0.28,
                "near_group_boost": 0.16,
                "low_seat_threshold": 3,
            },
            "scatter_guard": {
                "scatter_window": 2,
                "max_consecutive_same_subject": 1,
                "repeat_penalty": 0.22,
                "age_band_diversity_bonus": 0.05,
            },
            "seat_conserver": {
                "default_min_floor": 1,
                "default_max_cap": 3,
            },
        }

    def attach_subscribers(
        self,
        scatter_guard: SubjectScatterGuardService,
        cutoff_timer: CutoffBoostTimerService,
        rank_archive: CampRankArchiveService,
    ) -> None:
        """Bind subscriber services and sync them immediately to active strategy."""
        self._scatter_guard = scatter_guard
        self._cutoff_timer = cutoff_timer
        self._rank_archive = rank_archive
        active = self.get_active_strategy()
        self._broadcast(active, is_rollback=active.is_rollback, is_circuit_break=False)

    def get_active_strategy(self) -> StrategyRevisionRecord:
        return self._repo.get_active()

    def list_revisions(self, limit: int = 20) -> list[StrategyRevisionRecord]:
        return self._repo.list_revisions(limit=limit)

    def publish_strategy(self, request: StrategyPublishRequest) -> tuple[StrategyRevisionRecord, StrategyBroadcastReceipt]:
        """Publish updated strategy parameters with optimistic lock and broadcast hash."""
        current = self._repo.get_active()
        merged_params = _deep_merge(current.params, request.params)
        merged_params["strategy_name"] = request.strategy_name or current.strategy_name
        record = self._repo.publish_with_lock(
            expected_version=request.expected_version,
            strategy_name=str(merged_params["strategy_name"]),
            params=merged_params,
            updated_by=request.updated_by,
            note=request.note,
        )
        receipt = self._broadcast(record, is_rollback=False, is_circuit_break=False)
        return record, receipt

    def rollback_strategy(
        self,
        expected_version: int,
        target_revision: int,
        updated_by: str = "operator",
        note: str = "rollback strategy",
    ) -> tuple[StrategyRevisionRecord, StrategyBroadcastReceipt]:
        """Rollback to a prior revision with optimistic lock and broadcast restored hash."""
        record = self._repo.rollback_with_lock(
            expected_version=expected_version,
            target_revision=target_revision,
            updated_by=updated_by,
            note=note,
        )
        receipt = self._broadcast(record, is_rollback=True, is_circuit_break=False)
        return record, receipt

    def trigger_circuit_breaker(self, reason: str) -> tuple[StrategyRevisionRecord, StrategyBroadcastReceipt]:
        """Switch to conservative fallback parameters when OOD ratio exceeds threshold."""
        current = self._repo.get_active()
        fallback_params = _deep_merge(
            current.params,
            {
                "strategy_name": "safe_conservative_fallback",
                "cutoff_timer": {
                    "max_urgency_boost": 0.12,
                    "near_group_boost": 0.08,
                },
                "scatter_guard": {
                    "scatter_window": 3,
                    "repeat_penalty": 0.35,
                },
            },
        )
        record = self._repo.publish_with_lock(
            expected_version=current.revision,
            strategy_name="safe_conservative_fallback",
            params=fallback_params,
            updated_by="circuit_breaker",
            note=f"auto circuit break: {reason}",
        )
        receipt = self._broadcast(record, is_rollback=False, is_circuit_break=True)
        return record, receipt

    def _broadcast(
        self,
        record: StrategyRevisionRecord,
        is_rollback: bool,
        is_circuit_break: bool,
    ) -> StrategyBroadcastReceipt:
        propagated: list[str] = []
        scatter_params = record.params.get("scatter_guard", {})
        cutoff_params = record.params.get("cutoff_timer", {})

        if self._scatter_guard is not None:
            self._scatter_guard.apply_strategy_config(
                config_hash=record.config_hash,
                raw_params=scatter_params if isinstance(scatter_params, dict) else {},
            )
            propagated.append("subject_scatter_guard")

        if self._cutoff_timer is not None:
            self._cutoff_timer.apply_strategy_config(
                config_hash=record.config_hash,
                raw_params=cutoff_params if isinstance(cutoff_params, dict) else {},
            )
            propagated.append("cutoff_boost_timer")

        if self._rank_archive is not None:
            self._rank_archive.apply_strategy_config(
                config_hash=record.config_hash,
                raw_params=record.params,
                revision=record.revision,
            )
            propagated.append("camp_rank_archive")

        return StrategyBroadcastReceipt(
            revision=record.revision,
            config_hash=record.config_hash,
            propagated_modules=tuple(propagated),
            is_rollback=is_rollback,
            is_circuit_break=is_circuit_break,
        )
