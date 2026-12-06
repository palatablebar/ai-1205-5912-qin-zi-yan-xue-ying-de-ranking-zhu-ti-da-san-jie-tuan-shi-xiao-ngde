"""Stdlib ThreadingHTTPServer API for study camp reranking and strategy control."""

from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from study_camp_rank.camp_strategy_store import StrategyPublishRequest
from study_camp_rank.cli import CampRerankRuntime
from study_camp_rank.core.camp_wal_db import OptimisticLockError

ROUTES_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Service and SQLite WAL health check"},
    {"method": "GET", "path": "/routes", "summary": "List available HTTP endpoints"},
    {"method": "POST", "path": "/api/v1/camp/rerank", "summary": "Run precision rerank with scatter & cutoff timer"},
    {"method": "POST", "path": "/api/v1/camp/strategy/publish", "summary": "Publish strategy with optimistic lock"},
    {"method": "POST", "path": "/api/v1/camp/strategy/rollback", "summary": "Rollback strategy to target revision"},
    {"method": "GET", "path": "/api/v1/camp/archive/recent", "summary": "Query recent rerank audit archives"},
]


class CampRankHttpServer(ThreadingHTTPServer):
    """HTTP server holding a shared CampRerankRuntime instance."""

    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], runtime: CampRerankRuntime) -> None:
        self.runtime = runtime
        super().__init__(server_address, CampRankRequestHandler)


class CampRankRequestHandler(BaseHTTPRequestHandler):
    """JSON REST request handler for study camp ranking endpoints."""

    server: CampRankHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0")
        length = int(raw_len) if raw_len.isdigit() else 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            active = self.server.runtime.strategy_store.get_active_strategy()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "study-camp-rank",
                    "journal_mode": self.server.runtime.db.journal_mode(),
                    "active_revision": active.revision,
                    "config_hash": active.config_hash,
                },
            )
            return

        if parsed.path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": ROUTES_CATALOG})
            return

        if parsed.path == "/api/v1/camp/archive/recent":
            query = parse_qs(parsed.query)
            raw_limit = query.get("limit", ["20"])[0]
            limit = int(raw_limit) if raw_limit.isdigit() else 20
            items = [entry.to_dict() for entry in self.server.runtime.rank_archive.list_recent(limit=limit)]
            self._send_json(HTTPStatus.OK, {"count": len(items), "archives": items})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON payload: {exc}"})
            return

        if parsed.path == "/api/v1/camp/rerank":
            raw_camps = body.get("camps")
            if raw_camps is not None and not isinstance(raw_camps, list):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "'camps' must be a JSON array"})
                return
            raw_session = body.get("session")
            result = self.server.runtime.rerank(
                raw_camps=raw_camps,
                raw_session=raw_session if isinstance(raw_session, dict) else None,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if parsed.path == "/api/v1/camp/strategy/publish":
            if "expected_version" not in body:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing expected_version"})
                return
            try:
                req = StrategyPublishRequest(
                    expected_version=int(body["expected_version"]),
                    strategy_name=str(body.get("strategy_name") or "weekend_study_camp_v2"),
                    params=dict(body.get("params") or {}),
                    updated_by=str(body.get("updated_by") or "api_operator"),
                    note=str(body.get("note") or "api publish"),
                )
                rec, receipt = self.server.runtime.strategy_store.publish_strategy(req)
            except OptimisticLockError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except (TypeError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {"revision": rec.to_dict(), "broadcast": receipt.to_dict()},
            )
            return

        if parsed.path == "/api/v1/camp/strategy/rollback":
            if "expected_version" not in body or "target_revision" not in body:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Missing expected_version or target_revision"},
                )
                return
            try:
                rec, receipt = self.server.runtime.strategy_store.rollback_strategy(
                    expected_version=int(body["expected_version"]),
                    target_revision=int(body["target_revision"]),
                    updated_by=str(body.get("updated_by") or "api_operator"),
                    note=str(body.get("note") or "api rollback"),
                )
            except OptimisticLockError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {"revision": rec.to_dict(), "broadcast": receipt.to_dict()},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | None = None,
) -> CampRankHttpServer:
    """Create a configured ThreadingHTTPServer instance."""
    runtime = CampRerankRuntime(db_path=db_path)
    return CampRankHttpServer((host, port), runtime=runtime)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Study camp reranking HTTP server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args(argv)

    httpd = create_server(host=args.host, port=args.port, db_path=args.db_path)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
