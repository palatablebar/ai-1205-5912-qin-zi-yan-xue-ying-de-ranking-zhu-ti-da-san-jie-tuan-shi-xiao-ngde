"""Service facade for M1 camp profile encoding and policy loading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from study_camp_rank.camp_profile_encoder.camp_parser import (
    normalize_parent_session,
    parse_and_normalize_camps,
)
from study_camp_rank.camp_profile_encoder.contracts import (
    NormalizedCampBatch,
    ParentSessionContext,
)


class CampProfileEncoderService:
    """Encodes raw camp lists and parent queries into validated contracts."""

    def __init__(self, policy_path: str | Path | None = None) -> None:
        self._aliases: dict[str, str] = {}
        self._default_slate_size = 8
        if policy_path:
            self.load_policies(policy_path)

    def load_policies(self, policy_path: str | Path) -> dict[str, Any]:
        """Load subject alias and numeric bound policies from disk."""
        path = Path(policy_path)
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        aliases = data.get("subject_aliases")
        if isinstance(aliases, dict):
            self._aliases = {str(k): str(v) for k, v in aliases.items()}
        return data

    def encode_catalog(
        self,
        raw_camps: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    ) -> NormalizedCampBatch:
        """Validate and normalize raw camp candidates with  safety."""
        return parse_and_normalize_camps(raw_camps, custom_aliases=self._aliases)

    def encode_session(
        self,
        raw_session: dict[str, Any] | None,
        default_now_ts: str = "2026-12-05T10:00:00Z",
    ) -> ParentSessionContext:
        """Normalize a parent search session request."""
        return normalize_parent_session(
            raw_session,
            default_now_ts=default_now_ts,
            default_slate_size=self._default_slate_size,
        )

    def summarize_batch(self, batch: NormalizedCampBatch) -> dict[str, Any]:
        """Build subject and age-band counts from a normalized batch."""
        subject_counts: dict[str, int] = {}
        age_counts: dict[str, int] = {}
        for profile in batch.profiles:
            subject_counts[profile.subject_theme] = subject_counts.get(profile.subject_theme, 0) + 1
            age_counts[profile.age_band] = age_counts.get(profile.age_band, 0) + 1
        return {
            "raw_count": batch.raw_count,
            "valid_count": batch.valid_count,
            "rejected_count": batch.rejected_count,
            "is_empty": batch.is_empty,
            "degraded_mode": batch.degraded_mode,
            "subject_counts": subject_counts,
            "age_counts": age_counts,
        }
