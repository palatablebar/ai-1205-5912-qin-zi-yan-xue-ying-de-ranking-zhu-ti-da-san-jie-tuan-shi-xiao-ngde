"""Data contracts for versioned camp rerank strategies and hash broadcasts."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class StrategyPublishRequest:
    """Optimistic-lock guarded strategy update payload."""

    expected_version: int
    strategy_name: str
    params: dict[str, Any]
    updated_by: str = "operator"
    note: str = "strategy update"

    def validate(self) -> None:
        """Verify publish request fields before acquiring a WAL lock."""
        if self.expected_version < 1:
            raise ValueError("expected_version must be >= 1")
        if not self.strategy_name.strip():
            raise ValueError("strategy_name cannot be empty")
        if not isinstance(self.params, dict):
            raise ValueError("params must be a dictionary")

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected_version": self.expected_version,
            "strategy_name": self.strategy_name,
            "params": dict(self.params),
            "updated_by": self.updated_by,
            "note": self.note,
        }


@dataclass(frozen=True)
class StrategyRevisionRecord:
    """Persisted revision snapshot in camp_strategy_revisions."""

    revision: int
    strategy_name: str
    config_hash: str
    params: dict[str, Any]
    updated_by: str
    note: str
    is_rollback: bool
    rollback_from_revision: int | None
    created_at: str

    def extract_section(self, section: str) -> dict[str, Any]:
        """Return a shallow copy of one named parameter block."""
        raw = self.params.get(section)
        return dict(raw) if isinstance(raw, dict) else {}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class StrategyBroadcastReceipt:
    """Confirmation of config_hash propagation across downstream modules."""

    revision: int
    config_hash: str
    propagated_modules: tuple[str, ...] = field(default_factory=tuple)
    is_rollback: bool = False
    is_circuit_break: bool = False

    def includes_all(self, required: tuple[str, ...]) -> bool:
        """Return True if all required downstream modules received the broadcast."""
        present = set(self.propagated_modules)
        return all(name in present for name in required)

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "config_hash": self.config_hash,
            "propagated_modules": list(self.propagated_modules),
            "is_rollback": self.is_rollback,
            "is_circuit_break": self.is_circuit_break,
        }
