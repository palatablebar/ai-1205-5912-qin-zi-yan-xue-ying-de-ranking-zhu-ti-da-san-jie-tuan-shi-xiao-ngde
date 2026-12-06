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
from study_camp_rank.core.camp_wal_db import CampWalDatabase, OptimisticLockError
from study_camp_rank.cutoff_boost_timer import CutoffBoostTimerService
from study_camp_rank.group_seat_conserver import GroupSeatConserverService
from study_camp_rank.parent_click_estimator import ParentClickEstimatorService
from study_camp_rank.subject_scatter_guard import SubjectScatterGuardService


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
        )
        self._sync_unsubscribed_modules()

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
        """Execute full M1 -> M2 -> M4 -> M5 -> M3 -> M7 pipeline."""
        self._sync_unsubscribed_modules()
        session = self.encoder.encode_session(raw_session)
        encoded = self.encoder.encode_catalog(raw_camps)
        estimated = self.estimator.estimate(encoded, session)

        circuit_receipt = None
        if estimated.circuit_tripped:
            _, circuit_receipt = self.strategy_store.trigger_circuit_breaker(
                reason=f"ood_ratio={estimated.ood_ratio}"
            )

        cutoff_batch = self.cutoff_timer.evaluate_batch(estimated, session)
        quota_plan = self.seat_conserver.plan_quotas(cutoff_batch, session)
        scattered = self.scatter_guard.rerank(cutoff_batch, quota_plan)
        archive_entry = self.rank_archive.archive_rerank(
            session=session,
            cutoff_batch=cutoff_batch,
            quota_plan=quota_plan,
            scattered_slate=scattered,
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
