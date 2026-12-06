"""SQLite WAL storage engine and atomic JSON snapshot helpers."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class OptimisticLockError(RuntimeError):
    """Raised when a strategy update presents a stale revision number."""


def compute_config_hash(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest for strategy configuration."""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def atomic_write_json(target_path: Path | str, payload: dict[str, Any]) -> Path:
    """Write JSON atomically via temp file in target directory and os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(serialized)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
    return dest


class CampWalDatabase:
    """Manages SQLite WAL connections, schema setup, and immediate transactions."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        resolved = db_path or os.environ.get("CAMP_DB_PATH") or "var/study_camp.db"
        self.db_path = Path(resolved)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured for WAL mode and row dict access."""
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def immediate_tx(self) -> Iterator[sqlite3.Connection]:
        """Acquire a SQLite BEGIN IMMEDIATE write lock with clean commit/rollback."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.immediate_tx() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS camp_strategy_revisions (
                    revision INTEGER PRIMARY KEY,
                    strategy_name TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    updated_by TEXT NOT NULL,
                    note TEXT NOT NULL,
                    is_rollback INTEGER NOT NULL DEFAULT 0,
                    rollback_from_revision INTEGER,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS camp_strategy_head (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    active_revision INTEGER NOT NULL,
                    active_config_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS camp_rank_archives (
                    archive_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    strategy_revision INTEGER NOT NULL,
                    slate_size INTEGER NOT NULL,
                    allocated_total INTEGER NOT NULL,
                    degraded_mode INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS camp_audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def journal_mode(self) -> str:
        """Inspect current SQLite journal_mode pragma."""
        conn = self.connect()
        try:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else ""
        finally:
            conn.close()
