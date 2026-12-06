"""Largest Remainder (Hamilton) slot allocator with strict quota conservation."""

from __future__ import annotations

import math
from typing import Sequence

from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostedCamp
from study_camp_rank.group_seat_conserver.contracts import (
    SeatConserverConfig,
    SubjectQuotaAllocation,
    SubjectQuotaPlan,
)


def allocate_subject_quotas(
    eligible_camps: Sequence[CutoffBoostedCamp],
    requested_slate_size: int,
    config: SeatConserverConfig,
    preferred_subjects: Sequence[str] = (),
) -> SubjectQuotaPlan:
    """Allocate slate slots across subjects using Largest Remainder Method."""
    safe_slate = max(1, int(requested_slate_size))
    total_available = len(eligible_camps)
    if total_available == 0:
        return SubjectQuotaPlan(
            requested_slate_size=safe_slate,
            target_allocated_total=0,
            actual_allocated_total=0,
            total_available_candidates=0,
            quota_conserved=True,
            deficit_slots=safe_slate,
            allocations=(),
            allocated_by_subject={},
        )

    grouped: dict[str, list[CutoffBoostedCamp]] = {}
    for camp in eligible_camps:
        grouped.setdefault(camp.subject_theme, []).append(camp)

    target_total = min(safe_slate, total_available)
    subjects = sorted(grouped.keys())

    raw_weights: dict[str, float] = {}
    for subj in subjects:
        base_w = max(0.01, float(config.subject_weights.get(subj, 0.15)))
        pref_mult = 1.18 if subj in preferred_subjects else 1.0
        top_score = max(c.boosted_score for c in grouped[subj])
        raw_weights[subj] = base_w * pref_mult * (0.75 + 0.25 * max(0.1, top_score))

    weight_sum = sum(raw_weights.values())
    norm_weights = {s: raw_weights[s] / max(1e-9, weight_sum) for s in subjects}

    exact_quotas = {s: target_total * norm_weights[s] for s in subjects}
    floors: dict[str, int] = {}
    remainders: dict[str, float] = {}

    for s in subjects:
        avail = len(grouped[s])
        cap = min(avail, max(1, int(config.default_max_cap)))
        base_floor = min(avail, int(math.floor(exact_quotas[s])))
        if target_total >= len(subjects) and config.default_min_floor >= 1:
            base_floor = max(base_floor, min(1, avail))
        floors[s] = min(base_floor, cap)
        remainders[s] = max(0.0, exact_quotas[s] - float(floors[s]))

    allocated = dict(floors)

    # Trim if forced minimum floors exceeded target_total.
    while sum(allocated.values()) > target_total:
        trimmable = [s for s in subjects if allocated[s] > 0]
        if not trimmable:
            break
        victim = min(trimmable, key=lambda s: (remainders[s], exact_quotas[s], s))
        allocated[victim] -= 1

    # Step 1: Distribute remaining slots up to per-subject max_cap by largest remainder.
    remaining_slots = target_total - sum(allocated.values())
    if remaining_slots > 0:
        ranked_for_cap = sorted(
            subjects,
            key=lambda s: (-remainders[s], -exact_quotas[s], s),
        )
        for s in ranked_for_cap:
            if remaining_slots <= 0:
                break
            avail = len(grouped[s])
            cap = min(avail, max(1, int(config.default_max_cap)))
            if allocated[s] < cap:
                give = min(remaining_slots, cap - allocated[s])
                allocated[s] += give
                remaining_slots -= give

    # Step 2: If target_total still has unallocated slots because of max_cap, relax cap up to avail
    # so total quota conservation holds strictly whenever total_available >= target_total.
    while remaining_slots > 0:
        expandable = [s for s in subjects if allocated[s] < len(grouped[s])]
        if not expandable:
            break
        expandable.sort(key=lambda s: (-remainders[s], -(len(grouped[s]) - allocated[s]), s))
        progressed = False
        for s in expandable:
            if remaining_slots <= 0:
                break
            if allocated[s] < len(grouped[s]):
                allocated[s] += 1
                remaining_slots -= 1
                progressed = True
        if not progressed:
            break

    allocations: list[SubjectQuotaAllocation] = []
    for s in subjects:
        seat_sum = sum(c.estimated.profile.remaining_seats for c in grouped[s])
        allocations.append(
            SubjectQuotaAllocation(
                subject_theme=s,
                available_candidates=len(grouped[s]),
                normalized_weight=round(norm_weights[s], 6),
                exact_quota=round(exact_quotas[s], 6),
                floor_slots=floors[s],
                remainder=round(remainders[s], 6),
                allocated_slots=allocated[s],
                total_remaining_seats=seat_sum,
            )
        )

    actual_total = sum(allocated.values())
    return SubjectQuotaPlan(
        requested_slate_size=safe_slate,
        target_allocated_total=target_total,
        actual_allocated_total=actual_total,
        total_available_candidates=total_available,
        quota_conserved=(actual_total == target_total),
        deficit_slots=max(0, safe_slate - actual_total),
        allocations=tuple(allocations),
        allocated_by_subject=allocated,
    )
