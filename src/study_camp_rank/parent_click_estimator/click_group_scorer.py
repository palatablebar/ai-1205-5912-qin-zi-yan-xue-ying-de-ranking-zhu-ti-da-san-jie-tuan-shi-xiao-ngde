"""Position-debiased CTR/GCVR scoring, max-shifted Softmax, and OOD rejection."""

from __future__ import annotations

import math
from typing import Sequence

from study_camp_rank.camp_profile_encoder.contracts import (
    NormalizedCampProfile,
    ParentSessionContext,
)
from study_camp_rank.parent_click_estimator.contracts import (
    EstimatorConfig,
    ParentClickEstimateBatch,
    ParentClickEstimateItem,
)

_AGE_BAND_BOUNDS: dict[str, tuple[int, int]] = {
    "4-6": (4, 6),
    "7-9": (7, 9),
    "10-12": (10, 12),
    "13-15": (13, 15),
}


def compute_ips_propensity_weight(
    logged_position: int,
    alpha: float,
    gamma: float,
    min_propensity_clip: float,
) -> tuple[float, float]:
    """Compute position propensity and clipped IPS weight."""
    pos = max(1, int(logged_position))
    safe_alpha = max(0.0, alpha)
    safe_gamma = max(0.05, gamma)
    clip_floor = min(0.95, max(0.01, min_propensity_clip))
    raw_propensity = 1.0 / ((1.0 + safe_alpha * float(pos - 1)) ** safe_gamma)
    clipped_propensity = max(raw_propensity, clip_floor)
    ips_weight = 1.0 / clipped_propensity
    return round(raw_propensity, 6), round(ips_weight, 6)


def max_shifted_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute numerically stable local-max-shifted Softmax."""
    if not logits:
        return []
    safe_temp = max(float(temperature), 1e-4)
    finite_logits = [float(x) if math.isfinite(x) else 0.0 for x in logits]
    scaled = [x / safe_temp for x in finite_logits]
    max_val = max(scaled)
    exps = [math.exp(max(-700.0, val - max_val)) for val in scaled]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / float(len(logits))
        return [uniform for _ in logits]
    return [val / denom for val in exps]


def compute_age_match_score(child_age: int, camp_age_band: str) -> float:
    """Score compatibility between child's age and camp bracket."""
    low, high = _AGE_BAND_BOUNDS.get(camp_age_band, (7, 9))
    if low <= child_age <= high:
        return 1.0
    gap = min(abs(child_age - low), abs(child_age - high))
    return max(0.0, 1.0 - 0.25 * float(gap))


def assess_ood_risk(
    profile: NormalizedCampProfile,
    session: ParentSessionContext,
    config: EstimatorConfig,
) -> tuple[float, bool, tuple[str, ...]]:
    """Compute out-of-distribution z-score and rejection flag."""
    reasons: list[str] = []
    price_z = abs(profile.price_yuan - config.price_mean_yuan) / max(1.0, config.price_std_yuan)
    quality_z = abs(profile.base_quality - config.quality_mean) / max(0.05, config.quality_std)
    ctr_z = abs(profile.historical_ctr - 0.19) / 0.08
    if price_z > config.ood_z_threshold:
        reasons.append("price_outlier")
    if profile.price_yuan > max(3000.0, session.budget_yuan * 6.0):
        reasons.append("extreme_budget_exceed")
    if ctr_z > config.ood_z_threshold * 1.5 and profile.historical_ctr > 0.75:
        reasons.append("suspicious_ctr_spike")
    low, high = _AGE_BAND_BOUNDS.get(profile.age_band, (7, 9))
    age_gap = 0 if low <= session.child_age <= high else min(abs(session.child_age - low), abs(session.child_age - high))
    if age_gap >= 5:
        reasons.append("severe_age_mismatch")
    composite_z = math.sqrt((price_z ** 2 + quality_z ** 2 + (0.5 * ctr_z) ** 2) / 2.25)
    ood_rejected = len(reasons) > 0 or composite_z > config.ood_z_threshold
    if ood_rejected and not reasons:
        reasons.append("composite_feature_drift")
    return round(composite_z, 4), ood_rejected, tuple(reasons)


def is_bookable(profile: NormalizedCampProfile, now_epoch: float) -> bool:
    """Return whether a camp is inside [open, cutoff) and still has seats.

    Expired, not-yet-open, and sold-out camps are not recommendable, so they must
    neither be precision-scored nor counted toward the OOD circuit ratio.
    """
    return (
        now_epoch >= profile.open_epoch
        and now_epoch < profile.cutoff_epoch
        and profile.remaining_seats > 0
    )


def build_unscored_estimate_item(profile: NormalizedCampProfile) -> ParentClickEstimateItem:
    """Build a zero-score placeholder for a camp excluded before precision scoring."""
    return ParentClickEstimateItem(
        profile=profile,
        raw_logit=0.0,
        calibrated_logit=0.0,
        softmax_prob=0.0,
        predicted_ctr=0.0,
        predicted_group_cvr=0.0,
        position_propensity=0.0,
        ips_weight=0.0,
        snips_weight=0.0,
        age_match_score=0.0,
        subject_affinity_score=0.0,
        ood_z_score=0.0,
        ood_rejected=False,
        ood_reasons=("not_bookable",),
        estimator_score=0.0,
    )


def score_camp_candidates(
    profiles: Sequence[NormalizedCampProfile],
    session: ParentSessionContext,
    config: EstimatorConfig,
    max_ood_ratio: float = 0.65,
) -> ParentClickEstimateBatch:
    """Score normalized camps with IPS debiasing, OOD guard, and temperature Softmax."""
    safe_temp = max(float(config.temperature), 1e-4)
    if not profiles:
        return ParentClickEstimateBatch(
            items=(),
            temperature_used=safe_temp,
            ood_count=0,
            ood_ratio=0.0,
            circuit_tripped=False,
            degraded_mode=True,
            degraded_reason="empty_profile_batch",
        )

    unscored = [prof for prof in profiles if not is_bookable(prof, session.query_now_epoch)]
    scoreable = [prof for prof in profiles if is_bookable(prof, session.query_now_epoch)]

    staged: list[dict[str, object]] = []
    ips_weights: list[float] = []
    for prof in scoreable:
        raw_propensity, ips_w = compute_ips_propensity_weight(
            prof.logged_position,
            alpha=config.position_decay_alpha,
            gamma=config.position_decay_gamma,
            min_propensity_clip=config.min_propensity_clip,
        )
        ips_weights.append(ips_w)
        age_score = compute_age_match_score(session.child_age, prof.age_band)
        subj_score = 1.0 if prof.subject_theme in session.preferred_subjects else 0.45
        district_bonus = 0.08 if session.district and session.district == prof.location_district else 0.0
        budget_ratio = prof.price_yuan / max(1.0, session.budget_yuan)
        budget_fit = 1.0 if budget_ratio <= 1.0 else max(0.1, 1.0 - 0.35 * (budget_ratio - 1.0))

        # Position-debiased CTR & GCVR estimates bounded in (0, 1)
        debiased_ctr = min(0.95, prof.historical_ctr * (1.0 + 0.14 * (ips_w - 1.0)))
        debiased_cvr = min(0.95, prof.historical_group_cvr * (1.0 + 0.10 * (ips_w - 1.0)))
        utility_base = (
            config.ctr_weight * debiased_ctr
            + config.group_cvr_weight * debiased_cvr
            + 0.30 * prof.base_quality
            + 0.22 * age_score
            + 0.18 * subj_score
            + 0.12 * budget_fit
            + district_bonus
        )
        raw_logit = math.log(max(1e-4, utility_base) / max(1e-4, 1.4 - min(1.35, utility_base)))
        ood_z, ood_rejected, ood_reasons = assess_ood_risk(prof, session, config)
        calibrated_logit = (
            math.log(max(1e-4, config.ood_prior_score) / max(1e-4, 1.0 - config.ood_prior_score))
            if ood_rejected
            else raw_logit
        )
        staged.append(
            {
                "profile": prof,
                "raw_logit": raw_logit,
                "calibrated_logit": calibrated_logit,
                "debiased_ctr": debiased_ctr,
                "debiased_cvr": debiased_cvr,
                "raw_propensity": raw_propensity,
                "ips_w": ips_w,
                "age_score": age_score,
                "subj_score": subj_score,
                "ood_z": ood_z,
                "ood_rejected": ood_rejected,
                "ood_reasons": ood_reasons,
            }
        )

    mean_ips = sum(ips_weights) / float(len(ips_weights)) if ips_weights else 1.0
    calibrated_logits = [float(entry["calibrated_logit"]) for entry in staged]  # type: ignore[arg-type]
    probs = max_shifted_softmax(calibrated_logits, temperature=safe_temp)

    items: list[ParentClickEstimateItem] = []
    ood_count = 0
    for entry, prob in zip(staged, probs):
        ood_rejected = bool(entry["ood_rejected"])
        if ood_rejected:
            ood_count += 1
        snips_w = float(entry["ips_w"]) / max(1e-6, mean_ips)  # type: ignore[arg-type]
        sigmoid_score = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, float(entry["calibrated_logit"]) / safe_temp))))  # type: ignore[arg-type]
        final_est_score = config.ood_prior_score if ood_rejected else (0.65 * sigmoid_score + 0.35 * min(1.0, prob * len(probs) * 0.5))
        items.append(
            ParentClickEstimateItem(
                profile=entry["profile"],  # type: ignore[arg-type]
                raw_logit=round(float(entry["raw_logit"]), 6),  # type: ignore[arg-type]
                calibrated_logit=round(float(entry["calibrated_logit"]), 6),  # type: ignore[arg-type]
                softmax_prob=round(prob, 6),
                predicted_ctr=round(float(entry["debiased_ctr"]), 4),  # type: ignore[arg-type]
                predicted_group_cvr=round(float(entry["debiased_cvr"]), 4),  # type: ignore[arg-type]
                position_propensity=float(entry["raw_propensity"]),  # type: ignore[arg-type]
                ips_weight=float(entry["ips_w"]),  # type: ignore[arg-type]
                snips_weight=round(snips_w, 6),
                age_match_score=round(float(entry["age_score"]), 4),  # type: ignore[arg-type]
                subject_affinity_score=round(float(entry["subj_score"]), 4),  # type: ignore[arg-type]
                ood_z_score=float(entry["ood_z"]),  # type: ignore[arg-type]
                ood_rejected=ood_rejected,
                ood_reasons=entry["ood_reasons"],  # type: ignore[arg-type]
                estimator_score=round(final_est_score, 6),
            )
        )

    ood_ratio = ood_count / float(len(items)) if items else 0.0
    circuit_tripped = ood_ratio > max_ood_ratio
    # No scoreable candidate means nothing to protect with a fallback strategy.
    no_scored = len(items) == 0
    return ParentClickEstimateBatch(
        items=tuple(items),
        temperature_used=safe_temp,
        ood_count=ood_count,
        ood_ratio=round(ood_ratio, 4),
        circuit_tripped=circuit_tripped,
        degraded_mode=circuit_tripped or no_scored,
        degraded_reason=(
            "ood_ratio_circuit_tripped"
            if circuit_tripped
            else ("no_bookable_candidates" if no_scored else "")
        ),
        scored_count=len(items),
        unscored_count=len(unscored),
        unscored_profiles=tuple(unscored),
    )
