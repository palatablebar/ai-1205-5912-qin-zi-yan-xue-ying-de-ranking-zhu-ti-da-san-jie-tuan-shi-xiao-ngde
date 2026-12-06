"""CLI entrypoints and runtime wiring for study camp precision reranking."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from study_camp_rank.camp_profile_encoder import CampProfileEncoderService
from study_camp_rank.camp_rank_archive import CampRankArchiveService
from study_camp_rank.camp_strategy_store import (
    CampStrategyStoreService,
    StrategyPublishRequest,
)
from study_camp_rank.camp_strategy_store.circuit_breaker import CircuitBreakerPolicy
from study_camp_rank.core.camp_wal_db import CampWalDatabase, OptimisticLockError
from study_camp_rank.cutoff_boost_timer import CutoffBoostTimerService
from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostBatch, CutoffBoostedCamp
from study_camp_rank.group_seat_conserver import GroupSeatConserverService
from study_camp_rank.group_seat_conserver.contracts import SeatConserverConfig
from study_camp_rank.parent_click_estimator import ParentClickEstimatorService
from study_camp_rank.parent_click_estimator.contracts import EstimatorConfig
from study_camp_rank.subject_scatter_guard import SubjectScatterGuardService


def _downgrade_boosted_scores(batch: CutoffBoostBatch) -> CutoffBoostBatch:
    """Rebuild a cutoff batch with urgency boosts damped for an unconfirmed anomaly."""
    damped_eligible = tuple(
        CutoffBoostedCamp(
            estimated=item.estimated,
            window_status=item.window_status,
            eligible=item.eligible,
            seconds_to_cutoff=item.seconds_to_cutoff,
            urgency_boost=round(item.urgency_boost * 0.25, 6),
            near_group_boost=round(item.near_group_boost * 0.25, 6),
            scarcity_boost=round(item.scarcity_boost * 0.25, 6),
            total_boost=round(item.total_boost * 0.25, 6),
            boosted_score=round(item.estimated.estimator_score + item.total_boost * 0.25, 6),
            config_hash=item.config_hash,
        )
        for item in batch.eligible_items
    )
    damped_eligible = tuple(
        sorted(damped_eligible, key=lambda e: (-e.boosted_score, e.seconds_to_cutoff, e.camp_id))
    )
    return CutoffBoostBatch(
        eligible_items=damped_eligible,
        excluded_items=batch.excluded_items,
        config_hash=batch.config_hash,
        cache_hits=batch.cache_hits,
        cache_misses=batch.cache_misses,
        degraded_mode=batch.degraded_mode,
        degraded_reason=batch.degraded_reason,
    )


def resolve_project_root() -> Path:
    """Locate project root containing configs/ and sample_data/."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "configs").is_dir() and (parent / "sample_data").is_dir():
            return parent
    return Path.cwd()


class CampRerankRuntime:
    """Wires M1..M7 services into a cohesive reranking and strategy control runtime."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        root = resolve_project_root()
        defaults_path = root / "configs" / "camp_rank_defaults.json"
        policies_path = root / "configs" / "camp_rank_policies.json"

        self.db = CampWalDatabase(db_path=db_path)
        self.encoder = CampProfileEncoderService(policy_path=policies_path)
        self.estimator = ParentClickEstimatorService()
        self.cutoff_timer = CutoffBoostTimerService()
        self.seat_conserver = GroupSeatConserverService()
        self.scatter_guard = SubjectScatterGuardService()
        self.rank_archive = CampRankArchiveService(db=self.db)
        self.strategy_store = CampStrategyStoreService(
            db=self.db,
            scatter_guard=self.scatter_guard,
            cutoff_timer=self.cutoff_timer,
            rank_archive=self.rank_archive,
            defaults_path=defaults_path,
            circuit_policy=self._load_circuit_policy(policies_path),
        )
        self._sync_unsubscribed_modules()

    @staticmethod
    def _load_circuit_policy(policies_path: Path) -> CircuitBreakerPolicy:
        policy = CircuitBreakerPolicy()
        try:
            data = json.loads(policies_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return policy
        block = data.get("circuit_breaker") if isinstance(data, dict) else None
        if isinstance(block, dict):
            raw = block.get("confirm_consecutive_sessions", policy.confirm_consecutive_sessions)
            try:
                return CircuitBreakerPolicy(confirm_consecutive_sessions=int(raw))
            except (TypeError, ValueError):
                return policy
        return policy

    def _sync_unsubscribed_modules(self) -> None:
        active = self.strategy_store.get_active_strategy()
        est_params = active.params.get("estimator", {})
        if isinstance(est_params, dict) and est_params:
            self.estimator.update_config(est_params)
        seat_params = active.params.get("seat_conserver", {})
        if isinstance(seat_params, dict) and seat_params:
            self.seat_conserver.update_config(seat_params)

    def rerank(
        self,
        raw_camps: list[dict[str, Any]] | None,
        raw_session: dict[str, Any] | None = None,
        export_snapshot_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Execute full M1 -> M2 -> M4 -> M5 -> M3 -> M7 pipeline on one pinned snapshot."""
        session = self.encoder.encode_session(raw_session)
        encoded = self.encoder.encode_catalog(raw_camps)

        # Snapshot the active strategy once so scoring, reranking, and archiving of
        # this slate all use the same version even if a publish lands mid-request.
        active = self.strategy_store.get_active_strategy()
        snapshot = self.strategy_store.resolve_snapshot(active)
        est_config = self.estimator.resolve_config(
            active.params.get("estimator", {}), base=EstimatorConfig()
        )
        seat_config = self.seat_conserver.resolve_config(
            active.params.get("seat_conserver", {}), base=SeatConserverConfig()
        )
        estimated = self.estimator.estimate(encoded, session, config=est_config)

        # Effective per-request version; the active revision is a separate concept
        # that only advances when the breaker is actually confirmed.
        config_hash = snapshot["config_hash"]
        strategy_revision = snapshot["revision"]
        effective_downgrade = False
        circuit_receipt = None
        if estimated.circuit_tripped:
            controlled = self.strategy_store.ensure_conservative_fallback(
                reason=f"ood_ratio={estimated.ood_ratio}"
            )
            if controlled is not None:
                _, circuit_receipt = controlled
                # Switch to the freshly broadcast fallback within this same request.
                active = self.strategy_store.get_active_strategy()
                snapshot = self.strategy_store.resolve_snapshot(active)
                config_hash = snapshot["config_hash"]
                strategy_revision = snapshot["revision"]
                effective_downgrade = True
            else:
                # Unconfirmed single anomaly: keep the revision, but down-rank this
                # session's boosted scores so one bad batch cannot over-promote oddity.
                effective_downgrade = True
        else:
            # A healthy session breaks the anomaly streak so isolated blips never
            # bleed the fallback strategy into later normal traffic.
            self.strategy_store.observe_session_anomaly(False)

        cutoff_batch = self.cutoff_timer.evaluate_batch_with_config(
            estimated,
            session,
            config=snapshot["cutoff_config"],
            config_hash=config_hash,
        )
        effective_cutoff = cutoff_batch
        if effective_downgrade and circuit_receipt is None:
            effective_cutoff = _downgrade_boosted_scores(cutoff_batch)
        quota_plan = self.seat_conserver.plan_quotas(effective_cutoff, session, config=seat_config)
        scattered = self.scatter_guard.rerank_with_config(
            effective_cutoff,
            quota_plan,
            config=snapshot["scatter_config"],
            config_hash=config_hash,
        )
        archive_entry = self.rank_archive.archive_rerank(
            session=session,
            cutoff_batch=effective_cutoff,
            quota_plan=quota_plan,
            scattered_slate=scattered,
            strategy_revision=strategy_revision,
            config_hash=config_hash,
        )

        snapshot_file: str | None = None
        if export_snapshot_path:
            exported = self.rank_archive.export_snapshot(
                archive_id=archive_entry.archive_id,
                output_path=export_snapshot_path,
            )
            snapshot_file = str(exported)

        return {
            "archive_id": archive_entry.archive_id,
            "session": session.to_dict(),
            "strategy_revision": archive_entry.strategy_revision,
            "config_hash": archive_entry.config_hash,
            "raw_count": encoded.raw_count,
            "valid_count": encoded.valid_count,
            "rejected_count": encoded.rejected_count,
            "excluded_expired_count": archive_entry.excluded_expired_count,
            "scored_count": estimated.scored_count,
            "unscored_count": estimated.unscored_count,
            "ood_rejected_count": estimated.ood_count,
            "circuit_tripped": estimated.circuit_tripped,
            "circuit_receipt": circuit_receipt.to_dict() if circuit_receipt else None,
            "quota_plan": quota_plan.to_dict(),
            "scatter_window_used": scattered.scatter_window_used,
            "consecutive_violations": scattered.consecutive_violations,
            "ranked_slots": list(archive_entry.ranked_slots),
            "excluded_summaries": list(archive_entry.excluded_summaries),
            "degraded_mode": archive_entry.degraded_mode,
            "degraded_reason": archive_entry.degraded_reason,
            "snapshot_file": snapshot_file,
        }


def _default_cli_db_path(provided: str | None) -> str:
    if provided:
        return provided
    env_db = os.environ.get("CAMP_DB_PATH")
    if env_db:
        return env_db
    return str(Path(tempfile.gettempdir()) / "study_camp_cli_runtime.db")


def run_demo_command(db_path: str | None = None) -> dict[str, Any]:
    """Run standard weekend study camp reranking demonstration."""
    root = resolve_project_root()
    catalog = json.loads((root / "sample_data" / "study_camp_catalog.json").read_text(encoding="utf-8"))
    sessions = json.loads((root / "sample_data" / "parent_search_sessions.json").read_text(encoding="utf-8"))
    runtime = CampRerankRuntime(db_path=_default_cli_db_path(db_path))
    session_payload = sessions["sessions"][0]
    result = runtime.rerank(
        raw_camps=catalog["camps"],
        raw_session=session_payload,
    )
    return {
        "mode": "demo",
        "catalog_date": catalog.get("catalog_date"),
        "result": result,
    }


def run_degraded_command(db_path: str | None = None) -> dict[str, Any]:
    """Run degraded/dirty payload resilience demonstration."""
    root = resolve_project_root()
    dirty = json.loads((root / "sample_data" / "dirty_camp_edge_cases.json").read_text(encoding="utf-8"))
    runtime = CampRerankRuntime(db_path=_default_cli_db_path(db_path))
    empty_result = runtime.rerank(
        raw_camps=dirty.get("empty_batch", []),
        raw_session={"session_id": "SES-DEGRADED-EMPTY", "query_now_ts": dirty["reference_now_ts"], "slate_size": 5},
    )
    dirty_result = runtime.rerank(
        raw_camps=dirty.get("dirty_camps", []),
        raw_session={"session_id": "SES-DEGRADED-DIRTY", "query_now_ts": dirty["reference_now_ts"], "slate_size": 5},
    )
    return {
        "mode": "degraded",
        "empty_batch_result": empty_result,
        "dirty_camps_result": dirty_result,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="study_camp_rank",
        description="Parent-child study camp precision reranking CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run standard weekend study camp demo")
    p_demo.add_argument("--db-path", default=None)

    p_deg = sub.add_parser("degraded", help="Run degraded/dirty camp resilience demo")
    p_deg.add_argument("--db-path", default=None)

    p_rerank = sub.add_parser("rerank-camps", help="Rerank a camp catalog JSON file")
    p_rerank.add_argument("--catalog", required=True, help="Path to camp catalog JSON")
    p_rerank.add_argument("--session", default=None, help="Path to parent session JSON")
    p_rerank.add_argument("--export-snapshot", default=None, help="Atomic JSON snapshot output path")
    p_rerank.add_argument("--db-path", default=None)

    p_strat = sub.add_parser("update-strategy", help="Publish or rollback rerank strategy")
    p_strat.add_argument("--expected-version", type=int, required=True)
    p_strat.add_argument("--strategy-name", default="weekend_study_camp_v2")
    p_strat.add_argument("--params-json", default="{}", help="JSON patch for strategy parameters")
    p_strat.add_argument("--rollback-to", type=int, default=None, help="Target revision for rollback")
    p_strat.add_argument("--updated-by", default="cli_operator")
    p_strat.add_argument("--note", default="cli strategy operation")
    p_strat.add_argument("--db-path", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        print(json.dumps(run_demo_command(args.db_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        print(json.dumps(run_degraded_command(args.db_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "rerank-camps":
        catalog_data = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
        raw_camps = catalog_data["camps"] if isinstance(catalog_data, dict) else catalog_data
        raw_session = None
        if args.session:
            session_data = json.loads(Path(args.session).read_text(encoding="utf-8"))
            raw_session = session_data["sessions"][0] if "sessions" in session_data else session_data
        runtime = CampRerankRuntime(db_path=_default_cli_db_path(args.db_path))
        result = runtime.rerank(
            raw_camps=raw_camps,
            raw_session=raw_session,
            export_snapshot_path=args.export_snapshot,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "update-strategy":
        runtime = CampRerankRuntime(db_path=_default_cli_db_path(args.db_path))
        try:
            if args.rollback_to is not None:
                rec, receipt = runtime.strategy_store.rollback_strategy(
                    expected_version=args.expected_version,
                    target_revision=args.rollback_to,
                    updated_by=args.updated_by,
                    note=args.note,
                )
            else:
                patch = json.loads(args.params_json)
                req = StrategyPublishRequest(
                    expected_version=args.expected_version,
                    strategy_name=args.strategy_name,
                    params=patch,
                    updated_by=args.updated_by,
                    note=args.note,
                )
                rec, receipt = runtime.strategy_store.publish_strategy(req)
        except (OptimisticLockError, KeyError, json.JSONDecodeError) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(
            json.dumps(
                {"revision": rec.to_dict(), "broadcast": receipt.to_dict()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
