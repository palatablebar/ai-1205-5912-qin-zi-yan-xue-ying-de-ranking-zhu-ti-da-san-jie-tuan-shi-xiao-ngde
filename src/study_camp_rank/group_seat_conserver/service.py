"""Service facade for M5 subject quota conservation."""

from __future__ import annotations

from typing import Any

from study_camp_rank.camp_profile_encoder.contracts import ParentSessionContext
from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostBatch
from study_camp_rank.group_seat_conserver.contracts import (
    SeatConserverConfig,
    SubjectQuotaPlan,
)
from study_camp_rank.group_seat_conserver.seat_allocator import allocate_subject_quotas


def resolve_seat_config(base: SeatConserverConfig, raw_params: dict[str, Any]) -> SeatConserverConfig:
    """Merge a strategy parameter patch into a validated frozen seat config."""
    weights = dict(base.subject_weights)
    raw_weights = raw_params.get("subject_weights")
    if isinstance(raw_weights, dict):
        for k, v in raw_weights.items():
            weights[str(k)] = max(0.01, float(v))
    floor_val = max(0, int(raw_params.get("default_min_floor", base.default_min_floor)))
    cap_val = max(1, int(raw_params.get("default_max_cap", base.default_max_cap)))
    return SeatConserverConfig(
        default_min_floor=floor_val,
        default_max_cap=cap_val,
        subject_weights=weights,
    )


class GroupSeatConserverService:
    """Computes quota-conserving subject slot allocations for parent camp slates."""

    def __init__(self, config: SeatConserverConfig | None = None) -> None:
        self._config = config or SeatConserverConfig()

    @property
    def config(self) -> SeatConserverConfig:
        return self._config

    def resolve_config(
        self,
        raw_params: dict[str, Any],
        base: SeatConserverConfig | None = None,
    ) -> SeatConserverConfig:
        """Return an immutable seat config without mutating this service."""
        return resolve_seat_config(base or self._config, raw_params)

    def update_config(self, raw_params: dict[str, Any]) -> SeatConserverConfig:
        """Apply updated quota floor, cap, and subject weights."""
        self._config = resolve_seat_config(self._config, raw_params)
        return self._config

    def plan_quotas(
        self,
        cutoff_batch: CutoffBoostBatch,
        session: ParentSessionContext,
        config: SeatConserverConfig | None = None,
    ) -> SubjectQuotaPlan:
        """Compute Largest Remainder subject quota plan for eligible camps."""
        return allocate_subject_quotas(
            eligible_camps=cutoff_batch.eligible_items,
            requested_slate_size=session.slate_size,
            config=config or self._config,
            preferred_subjects=session.preferred_subjects,
        )

    def verify_conservation(self, plan: SubjectQuotaPlan) -> bool:
        """Verify sum of per-subject slots equals target_allocated_total."""
        summed = sum(item.allocated_slots for item in plan.allocations)
        within_supply = all(
            0 <= item.allocated_slots <= item.available_candidates for item in plan.allocations
        )
        return summed == plan.target_allocated_total and plan.quota_conserved and within_supply

    def summarize_plan(self, plan: SubjectQuotaPlan) -> dict[str, Any]:
        """Build an audit summary of quota allocation and subject utilization."""
        return {
            "requested_slate_size": plan.requested_slate_size,
            "target_allocated_total": plan.target_allocated_total,
            "actual_allocated_total": plan.actual_allocated_total,
            "quota_conserved": plan.quota_conserved,
            "deficit_slots": plan.deficit_slots,
            "subject_utilization": {
                item.subject_theme: item.utilization_ratio() for item in plan.allocations
            },
        }
