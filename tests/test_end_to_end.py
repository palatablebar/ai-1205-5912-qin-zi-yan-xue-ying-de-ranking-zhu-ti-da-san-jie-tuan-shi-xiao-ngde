"""End-to-end integration tests across M1..M7, CLI, and live HTTP server."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from study_camp_rank.cli import (
    CampRerankRuntime,
    run_degraded_command,
    run_demo_command,
)
from study_camp_rank.server import create_server


class TestEndToEndStudyCampRank(unittest.TestCase):
    """End-to-end tests covering full pipeline, TRAP propagation, CLI, and HTTP server."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "e2e.db"
        self.root = Path(__file__).resolve().parents[1]

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _http_json(self, url: str, method: str = "GET", payload: dict | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_full_pipeline_excludes_expired_and_scatters_subjects(self) -> None:
        """Full M1..M7 pipeline excludes exact cutoff boundary, conserves quota, and scatters subjects."""
        catalog = json.loads((self.root / "sample_data" / "study_camp_catalog.json").read_text(encoding="utf-8"))
        sessions = json.loads((self.root / "sample_data" / "parent_search_sessions.json").read_text(encoding="utf-8"))
        snapshot_out = Path(self.tmp_dir.name) / "e2e_snapshot.json"
        runtime = CampRerankRuntime(db_path=self.db_path)

        res = runtime.rerank(
            raw_camps=catalog["camps"],
            raw_session=sessions["sessions"][0],
            export_snapshot_path=snapshot_out,
        )
        ranked_ids = {slot["camp_id"] for slot in res["ranked_slots"]}
        self.assertNotIn("CAMP-EXP-901", ranked_ids)
        self.assertEqual(res["excluded_expired_count"], 1)
        self.assertTrue(res["quota_plan"]["quota_conserved"])
        self.assertEqual(len(res["ranked_slots"]), res["quota_plan"]["actual_allocated_total"])
        self.assertEqual(res["consecutive_violations"], 0)
        self.assertTrue(snapshot_out.exists())

    def test_cli_demo_command_outputs_valid_non_degraded_result(self) -> None:
        """CLI demo command executes cleanly on sample catalog without degraded flags."""
        out = run_demo_command(db_path=str(self.db_path))
        self.assertEqual(out["mode"], "demo")
        self.assertFalse(out["result"]["degraded_mode"])
        self.assertGreaterEqual(len(out["result"]["ranked_slots"]), 6)

    def test_cli_degraded_command_guards_empty_and_dirty_batches(self) -> None:
        """CLI degraded command survives empty lists, negative seats, inverted windows, and OOD rows."""
        out = run_degraded_command(db_path=str(self.db_path))
        self.assertEqual(out["mode"], "degraded")
        empty_res = out["empty_batch_result"]
        dirty_res = out["dirty_camps_result"]
        self.assertTrue(empty_res["degraded_mode"])
        self.assertEqual(len(empty_res["ranked_slots"]), 0)
        self.assertEqual(dirty_res["rejected_count"], 3)
        self.assertGreaterEqual(dirty_res["ood_rejected_count"], 1)

    def test_live_http_server_routes_publish_rollback_and_conflict(self) -> None:
        """Live ThreadingHTTPServer on port 0 serves rerank, publish, rollback, 409 lock, and archives."""
        httpd = create_server(host="127.0.0.1", port=0, db_path=str(self.db_path))
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            status_h, health = self._http_json(f"{base}/healthz")
            self.assertEqual(status_h, 200)
            self.assertEqual(health["journal_mode"], "wal")
            initial_hash = health["config_hash"]

            status_r, routes_body = self._http_json(f"{base}/routes")
            self.assertEqual(status_r, 200)
            self.assertGreaterEqual(len(routes_body["routes"]), 6)

            catalog = json.loads((self.root / "sample_data" / "study_camp_catalog.json").read_text(encoding="utf-8"))
            status_rr, rerank_res = self._http_json(
                f"{base}/api/v1/camp/rerank",
                method="POST",
                payload={"camps": catalog["camps"], "session": {"slate_size": 6, "query_now_ts": "2026-12-05T10:00:00Z"}},
            )
            self.assertEqual(status_rr, 200)
            self.assertEqual(rerank_res["config_hash"], initial_hash)

            # Publish v2 and verify config_hash propagation across M3, M4, M7
            status_pub, pub_res = self._http_json(
                f"{base}/api/v1/camp/strategy/publish",
                method="POST",
                payload={
                    "expected_version": 1,
                    "strategy_name": "weekend_v2_tight_scatter",
                    "params": {"scatter_guard": {"scatter_window": 3}, "cutoff_timer": {"max_urgency_boost": 0.35}},
                },
            )
            self.assertEqual(status_pub, 200)
            v2_hash = pub_res["revision"]["config_hash"]
            self.assertNotEqual(v2_hash, initial_hash)
            self.assertEqual(
                set(pub_res["broadcast"]["propagated_modules"]),
                {"subject_scatter_guard", "cutoff_boost_timer", "camp_rank_archive"},
            )

            # Stale expected_version must return 409 Conflict
            status_conflict, _ = self._http_json(
                f"{base}/api/v1/camp/strategy/publish",
                method="POST",
                payload={"expected_version": 1, "strategy_name": "stale", "params": {}},
            )
            self.assertEqual(status_conflict, 409)

            # Subsequent rerank must stamp the new v2 config_hash
            status_rr2, rerank_v2 = self._http_json(
                f"{base}/api/v1/camp/rerank",
                method="POST",
                payload={"camps": catalog["camps"], "session": {"slate_size": 6, "query_now_ts": "2026-12-05T10:00:00Z"}},
            )
            self.assertEqual(status_rr2, 200)
            self.assertEqual(rerank_v2["config_hash"], v2_hash)
            self.assertEqual(rerank_v2["scatter_window_used"], 3)

            # Rollback to revision 1 and verify restored hash
            status_rb, rb_res = self._http_json(
                f"{base}/api/v1/camp/strategy/rollback",
                method="POST",
                payload={"expected_version": 2, "target_revision": 1},
            )
            self.assertEqual(status_rb, 200)
            self.assertEqual(rb_res["revision"]["config_hash"], initial_hash)

            status_arc, arc_body = self._http_json(f"{base}/api/v1/camp/archive/recent?limit=10")
            self.assertEqual(status_arc, 200)
            self.assertEqual(arc_body["count"], 2)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_cross_module_config_hash_propagation_after_circuit_break(self) -> None:
        """Sustained OOD bursts trip the breaker and propagate new hash to M3, M4, and M7."""
        runtime = CampRerankRuntime(db_path=self.db_path)
        initial_hash = runtime.strategy_store.get_active_strategy().config_hash
        dirty = json.loads((self.root / "sample_data" / "dirty_camp_edge_cases.json").read_text(encoding="utf-8"))
        # Send only the extreme OOD camp so ood_ratio = 1.0 > 0.65 every session.
        ood_only = [c for c in dirty["dirty_camps"] if c["camp_id"] == "CAMP-DIRTY-OOD"]
        session = {"session_id": "S-CB", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": 3}

        # A single anomalous session is not enough to confirm a real burst.
        first = runtime.rerank(raw_camps=ood_only, raw_session=session)
        self.assertTrue(first["circuit_tripped"])
        self.assertIsNone(first["circuit_receipt"])
        self.assertEqual(runtime.strategy_store.get_active_strategy().config_hash, initial_hash)

        # The second consecutive anomalous session confirms and switches fallback.
        res = runtime.rerank(raw_camps=ood_only, raw_session=session)
        self.assertTrue(res["circuit_tripped"])
        self.assertIsNotNone(res["circuit_receipt"])
        new_hash = res["config_hash"]
        self.assertNotEqual(new_hash, initial_hash)
        self.assertEqual(runtime.scatter_guard.config_hash, new_hash)
        self.assertEqual(runtime.cutoff_timer.config_hash, new_hash)
        self.assertEqual(runtime.rank_archive.config_hash, new_hash)

    def test_single_anomaly_does_not_degrade_later_healthy_sessions(self) -> None:
        """One degrading session leaves the next healthy session on the normal strategy."""
        runtime = CampRerankRuntime(db_path=self.db_path)
        initial_hash = runtime.strategy_store.get_active_strategy().config_hash
        dirty = json.loads((self.root / "sample_data" / "dirty_camp_edge_cases.json").read_text(encoding="utf-8"))
        ood_only = [c for c in dirty["dirty_camps"] if c["camp_id"] == "CAMP-DIRTY-OOD"]
        ood_res = runtime.rerank(
            raw_camps=ood_only,
            raw_session={"session_id": "S-ONE-OOD", "query_now_ts": "2026-12-05T10:00:00Z", "slate_size": 3},
        )
        self.assertTrue(ood_res["circuit_tripped"])
        self.assertIsNone(ood_res["circuit_receipt"])

        catalog = json.loads((self.root / "sample_data" / "study_camp_catalog.json").read_text(encoding="utf-8"))
        sessions = json.loads((self.root / "sample_data" / "parent_search_sessions.json").read_text(encoding="utf-8"))
        healthy = runtime.rerank(raw_camps=catalog["camps"], raw_session=sessions["sessions"][0])
        self.assertFalse(healthy["circuit_tripped"])
        self.assertIsNone(healthy["circuit_receipt"])
        self.assertEqual(healthy["config_hash"], initial_hash)
        self.assertEqual(runtime.strategy_store.get_active_strategy().config_hash, initial_hash)
        self.assertEqual(runtime.strategy_store.consecutive_anomalies, 0)

    def test_http_server_rejects_bad_json_and_unknown_routes(self) -> None:
        """HTTP server returns 400 on invalid body and 404 on unknown routes."""
        httpd = create_server(host="127.0.0.1", port=0, db_path=str(self.db_path))
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            status_404, _ = self._http_json(f"{base}/api/v1/camp/unknown")
            self.assertEqual(status_404, 404)
            status_400, _ = self._http_json(
                f"{base}/api/v1/camp/strategy/publish",
                method="POST",
                payload={"strategy_name": "missing_version"},
            )
            self.assertEqual(status_400, 400)
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestConcurrentPublishConsistency(unittest.TestCase):
    """A slate must be scored, reranked, and archived with a single strategy version."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "concurrent.db"
        self.root = Path(__file__).resolve().parents[1]

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_slate_and_archive_share_one_version_under_concurrent_publish(self) -> None:
        """Publishing v2 mid-flight does not let one slate mix two config versions."""
        from study_camp_rank.camp_strategy_store import StrategyPublishRequest

        runtime = CampRerankRuntime(db_path=self.db_path)
        catalog = json.loads((self.root / "sample_data" / "study_camp_catalog.json").read_text(encoding="utf-8"))
        sessions = json.loads((self.root / "sample_data" / "parent_search_sessions.json").read_text(encoding="utf-8"))
        session = sessions["sessions"][0]

        original_scatter = runtime.scatter_guard.rerank_with_config

        def publish_between_boost_and_scatter(*args, **kwargs):
            # Simulate a concurrent operator publish landing after M2/M4 but before M3.
            runtime.strategy_store.publish_strategy(
                StrategyPublishRequest(
                    expected_version=runtime.strategy_store.get_active_strategy().revision,
                    strategy_name="race_v2",
                    params={"scatter_guard": {"scatter_window": 4}},
                )
            )
            return original_scatter(*args, **kwargs)

        runtime.scatter_guard.rerank_with_config = publish_between_boost_and_scatter
        try:
            res = runtime.rerank(raw_camps=catalog["camps"], raw_session=session)
        finally:
            runtime.scatter_guard.rerank_with_config = original_scatter

        # Slate, quota, scatter, and archive all stamp the pre-publish version.
        stamped = res["config_hash"]
        archived = runtime.rank_archive.list_recent(limit=1)[0]
        self.assertEqual(archived.config_hash, stamped)
        self.assertEqual(archived.strategy_revision, res["strategy_revision"])
        for slot in res["ranked_slots"]:
            self.assertEqual(slot["config_hash"], stamped)
        self.assertEqual(res["quota_plan"]["target_allocated_total"], res["quota_plan"]["actual_allocated_total"])

        # The publish did advance the live head, proving the archive kept the slate version.
        active_after = runtime.strategy_store.get_active_strategy()
        self.assertNotEqual(active_after.config_hash, stamped)
        self.assertEqual(active_after.revision, res["strategy_revision"] + 1)
