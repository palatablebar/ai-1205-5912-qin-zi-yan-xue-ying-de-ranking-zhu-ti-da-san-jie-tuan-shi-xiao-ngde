"""Sliding-window subject scattering algorithm preserving quota allocation."""

from __future__ import annotations

from typing import Sequence

from study_camp_rank.cutoff_boost_timer.contracts import CutoffBoostedCamp
from study_camp_rank.group_seat_conserver.contracts import SubjectQuotaPlan
from study_camp_rank.subject_scatter_guard.contracts import (
    ScatteredCampSlot,
    ScatteredSlateResult,
    ScatterGuardConfig,
)


def _count_subject_in_tail(
    placed_subjects: Sequence[str],
    candidate_subject: str,
    window: int,
) -> int:
    """Count occurrences of candidate_subject in the trailing (window - 1) slots."""
    lookback = max(1, window - 1)
    recent = placed_subjects[-lookback:]
    return sum(1 for subj in recent if subj == candidate_subject)


def scatter_rerank_slate(
    eligible_camps: Sequence[CutoffBoostedCamp],
    quota_plan: SubjectQuotaPlan,
    config: ScatterGuardConfig,
    config_hash: str,
    cache_hit: bool = False,
) -> ScatteredSlateResult:
    """Reorder quota-allocated candidates so same-subject camps do not cluster."""
    window = max(2, int(config.scatter_window))
    max_same = max(1, int(config.max_consecutive_same_subject))

    if not eligible_camps or quota_plan.target_allocated_total <= 0:
        return ScatteredSlateResult(
            slots=(),
            config_hash=config_hash,
            scatter_window_used=window,
            consecutive_violations=0,
            unique_subjects_count=0,
            cache_hit=cache_hit,
            degraded_mode=True,
            degraded_reason="no_eligible_camps_to_scatter",
        )

    pools: dict[str, list[CutoffBoostedCamp]] = {}
    for camp in eligible_camps:
        pools.setdefault(camp.subject_theme, []).append(camp)
    for subj_items in pools.values():
        subj_items.sort(key=lambda c: (-c.boosted_score, c.seconds_to_cutoff, c.camp_id))

    remaining_quota = {
        subj: int(cnt) for subj, cnt in quota_plan.allocated_by_subject.items() if cnt > 0
    }
    target_len = sum(remaining_quota.values())

    placed_slots: list[ScatteredCampSlot] = []
    placed_subjects: list[str] = []
    placed_ages: list[str] = []
    consecutive_violations = 0

    for rank_idx in range(1, target_len + 1):
        available_subjects = [s for s, q in remaining_quota.items() if q > 0 and pools.get(s)]
        if not available_subjects:
            break

        non_violating: list[tuple[float, str, CutoffBoostedCamp, float, float, bool]] = []
        fallback_violating: list[tuple[float, str, CutoffBoostedCamp, float, float, bool]] = []

        for subj in available_subjects:
            cand = pools[subj][0]
            age_bonus = (
                config.age_band_diversity_bonus
                if placed_ages and cand.estimated.profile.age_band != placed_ages[-1]
                else 0.0
            )
            recent_count = _count_subject_in_tail(placed_subjects, subj, window)
            if recent_count < max_same:
                eff_score = cand.boosted_score + age_bonus
                non_violating.append((eff_score, subj, cand, 0.0, age_bonus, False))
            else:
                # Apply escalated penalty when window constraint must relax to keep quota conservation.
                penalty = config.repeat_penalty * float(recent_count - max_same + 1)
                eff_score = cand.boosted_score + age_bonus - penalty
                fallback_violating.append((eff_score, subj, cand, penalty, age_bonus, True))

        pool_choice = non_violating if non_violating else fallback_violating
        pool_choice.sort(
            key=lambda row: (-row[0], -remaining_quota[row[1]], row[2].seconds_to_cutoff, row[2].camp_id)
        )
        eff_score, chosen_subj, chosen_camp, penalty_used, bonus_used, violated = pool_choice[0]

        pools[chosen_subj].pop(0)
        remaining_quota[chosen_subj] -= 1
        if violated:
            consecutive_violations += 1
        elif placed_subjects and placed_subjects[-1] == chosen_subj:
            consecutive_violations += 1

        placed_subjects.append(chosen_subj)
        placed_ages.append(chosen_camp.estimated.profile.age_band)
        placed_slots.append(
            ScatteredCampSlot(
                rank_position=rank_idx,
                camp=chosen_camp,
                effective_score=round(eff_score, 6),
                scatter_penalty_applied=round(penalty_used, 6),
                diversity_bonus_applied=round(bonus_used, 6),
                violated_scatter_window=violated,
                config_hash=config_hash,
            )
        )

    return ScatteredSlateResult(
        slots=tuple(placed_slots),
        config_hash=config_hash,
        scatter_window_used=window,
        consecutive_violations=consecutive_violations,
        unique_subjects_count=len(set(placed_subjects)),
        cache_hit=cache_hit,
        degraded_mode=len(placed_slots) == 0,
        degraded_reason="empty_scattered_slate" if len(placed_slots) == 0 else "",
    )
