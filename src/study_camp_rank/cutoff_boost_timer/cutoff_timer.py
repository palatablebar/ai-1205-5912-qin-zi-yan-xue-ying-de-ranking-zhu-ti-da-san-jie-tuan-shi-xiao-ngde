"""Half-open [open, cutoff) registration window enforcement and urgency boosting."""

from __future__ import annotations

from study_camp_rank.cutoff_boost_timer.contracts import (
    CutoffBoostedCamp,
    CutoffTimerConfig,
)
from study_camp_rank.parent_click_estimator.contracts import ParentClickEstimateItem


def evaluate_cutoff_window(
    item: ParentClickEstimateItem,
    now_epoch: float,
    config: CutoffTimerConfig,
    config_hash: str,
) -> CutoffBoostedCamp:
    """Evaluate [open_epoch, cutoff_epoch) membership and compute urgency boost."""
    prof = item.profile
    if now_epoch < prof.open_epoch:
        return CutoffBoostedCamp(
            estimated=item,
            window_status="not_open",
            eligible=False,
            seconds_to_cutoff=round(prof.cutoff_epoch - now_epoch, 2),
            urgency_boost=0.0,
            near_group_boost=0.0,
            scarcity_boost=0.0,
            total_boost=0.0,
            boosted_score=item.estimator_score,
            config_hash=config_hash,
        )

    # Half-open boundary: now_epoch == cutoff_epoch is strictly expired.
    if now_epoch >= prof.cutoff_epoch:
        return CutoffBoostedCamp(
            estimated=item,
            window_status="expired",
            eligible=False,
            seconds_to_cutoff=round(prof.cutoff_epoch - now_epoch, 2),
            urgency_boost=0.0,
            near_group_boost=0.0,
            scarcity_boost=0.0,
            total_boost=0.0,
            boosted_score=0.0,
            config_hash=config_hash,
        )

    if prof.remaining_seats <= 0:
        return CutoffBoostedCamp(
            estimated=item,
            window_status="sold_out",
            eligible=False,
            seconds_to_cutoff=round(prof.cutoff_epoch - now_epoch, 2),
            urgency_boost=0.0,
            near_group_boost=0.0,
            scarcity_boost=0.0,
            total_boost=0.0,
            boosted_score=0.0,
            config_hash=config_hash,
        )

    seconds_remaining = prof.cutoff_epoch - now_epoch
    horizon = max(60.0, float(config.urgent_horizon_sec))
    urgency_boost = 0.0
    if seconds_remaining <= horizon:
        urgency_ratio = max(0.0, min(1.0, 1.0 - (seconds_remaining / horizon)))
        urgency_boost = config.max_urgency_boost * urgency_ratio

    seats_to_group = prof.min_group_size - prof.enrolled_count
    near_group_boost = 0.0
    if 0 < seats_to_group <= max(0, int(config.near_group_gap)):
        near_group_boost = config.near_group_boost

    scarcity_boost = 0.0
    if prof.remaining_seats <= max(1, int(config.low_seat_threshold)):
        denom = float(max(2, int(config.low_seat_threshold) + 1))
        scarcity_boost = 0.05 * max(0.0, 1.0 - float(prof.remaining_seats) / denom)

    # OOD-rejected camps cannot receive aggressive urgency uplift ( safety).
    if item.ood_rejected:
        urgency_boost *= 0.25
        near_group_boost *= 0.25
        scarcity_boost *= 0.25

    total_boost = urgency_boost + near_group_boost + scarcity_boost
    boosted_score = item.estimator_score + total_boost
    return CutoffBoostedCamp(
        estimated=item,
        window_status="active",
        eligible=True,
        seconds_to_cutoff=round(seconds_remaining, 2),
        urgency_boost=round(urgency_boost, 6),
        near_group_boost=round(near_group_boost, 6),
        scarcity_boost=round(scarcity_boost, 6),
        total_boost=round(total_boost, 6),
        boosted_score=round(boosted_score, 6),
        config_hash=config_hash,
    )
