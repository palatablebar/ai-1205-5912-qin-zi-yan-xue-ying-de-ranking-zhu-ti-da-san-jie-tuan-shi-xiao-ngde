"""Normalization and defensive parsing logic for study camp profiles."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from study_camp_rank.camp_profile_encoder.contracts import (
    CANONICAL_AGE_BANDS,
    CANONICAL_SUBJECTS,
    SUBJECT_ALIASES,
    NormalizedCampBatch,
    NormalizedCampProfile,
    ParentSessionContext,
    ProfileSanitizeIssue,
)


def parse_iso_utc_epoch(raw_ts: Any) -> tuple[float | None, str]:
    """Parse an ISO-8601 timestamp string into UTC epoch seconds."""
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        return None, ""
    cleaned = raw_ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None, ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    utc_dt = parsed.astimezone(timezone.utc)
    return utc_dt.timestamp(), utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def coerce_finite_float(
    value: Any,
    default: float,
    low: float | None = None,
    high: float | None = None,
) -> tuple[float, bool]:
    """Convert numeric input to a finite float, clamping within bounds if provided."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default, True
    if not math.isfinite(num):
        return default, True
    clamped = False
    if low is not None and num < low:
        num = low
        clamped = True
    if high is not None and num > high:
        num = high
        clamped = True
    return num, clamped


def coerce_int(value: Any, default: int, low: int = 0) -> tuple[int, bool]:
    """Convert an integer-like value safely without raising on NaN or text."""
    if isinstance(value, bool):
        return default, True
    try:
        num_f = float(value)
    except (TypeError, ValueError):
        return default, True
    if not math.isfinite(num_f):
        return default, True
    num_i = int(round(num_f))
    if num_i < low:
        return num_i, True
    return num_i, False


def normalize_subject(raw_subject: Any, custom_aliases: dict[str, str] | None = None) -> str:
    """Resolve Chinese/English subject aliases into canonical subject codes."""
    if not isinstance(raw_subject, str):
        return ""
    key = raw_subject.strip()
    if not key:
        return ""
    if custom_aliases and key in custom_aliases:
        candidate = custom_aliases[key]
        if candidate in CANONICAL_SUBJECTS:
            return candidate
    lowered = key.lower()
    return SUBJECT_ALIASES.get(key) or SUBJECT_ALIASES.get(lowered, "")


def normalize_age_band(raw_age_band: Any, child_age: int | None = None) -> str:
    """Map age band strings or numeric child age into canonical brackets."""
    if isinstance(raw_age_band, str) and raw_age_band.strip() in CANONICAL_AGE_BANDS:
        return raw_age_band.strip()
    if child_age is not None:
        if child_age <= 6:
            return "4-6"
        if child_age <= 9:
            return "7-9"
        if child_age <= 12:
            return "10-12"
        return "13-15"
    return "7-9"


def parse_and_normalize_camps(
    raw_items: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    custom_aliases: dict[str, str] | None = None,
) -> NormalizedCampBatch:
    """Normalize raw camp dicts and guard against empty/corrupted lists."""
    if not raw_items:
        return NormalizedCampBatch(
            profiles=(),
            issues=(
                ProfileSanitizeIssue(
                    camp_id="*",
                    code="EMPTY_CANDIDATE_LIST",
                    field_name="camps",
                    severity="warning",
                    message="Empty camp candidate list received; returning guarded empty batch.",
                ),
            ),
            raw_count=0,
            valid_count=0,
            rejected_count=0,
            is_empty=True,
            degraded_mode=True,
            degraded_reason="empty_candidate_list",
        )

    profiles: list[NormalizedCampProfile] = []
    issues: list[ProfileSanitizeIssue] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            issues.append(
                ProfileSanitizeIssue(
                    camp_id=f"row_{idx}",
                    code="MALFORMED_RECORD",
                    field_name="row",
                    severity="error",
                    message="Camp entry must be a JSON object.",
                )
            )
            continue

        camp_id = str(item.get("camp_id") or "").strip()
        if not camp_id:
            issues.append(
                ProfileSanitizeIssue(
                    camp_id=f"row_{idx}",
                    code="MISSING_CAMP_ID",
                    field_name="camp_id",
                    severity="error",
                    message="Camp record missing non-empty camp_id.",
                )
            )
            continue

        if camp_id in seen_ids:
            issues.append(
                ProfileSanitizeIssue(
                    camp_id=camp_id,
                    code="DUPLICATE_CAMP_ID",
                    field_name="camp_id",
                    severity="warning",
                    message="Duplicate camp_id skipped to preserve slate uniqueness.",
                )
            )
            continue

        subject = normalize_subject(item.get("subject_theme"), custom_aliases)
        if not subject:
            issues.append(
                ProfileSanitizeIssue(
                    camp_id=camp_id,
                    code="UNKNOWN_SUBJECT_THEME",
                    field_name="subject_theme",
                    severity="error",
                    message="Subject theme could not be mapped to canonical taxonomy.",
                )
            )
            continue

        remaining_seats, seats_bad = coerce_int(item.get("remaining_seats"), default=-1, low=0)
        if seats_bad or remaining_seats < 0:
            issues.append(
                ProfileSanitizeIssue(
                    camp_id=camp_id,
                    code="INVALID_REMAINING_SEATS",
                    field_name="remaining_seats",
                    severity="error",
                    message="Remaining seats must be a non-negative finite integer.",
                )
            )
            continue

        open_epoch, open_iso = parse_iso_utc_epoch(item.get("open_ts"))
        cutoff_epoch, cutoff_iso = parse_iso_utc_epoch(item.get("cutoff_ts"))
        if open_epoch is None or cutoff_epoch is None or open_epoch >= cutoff_epoch:
            issues.append(
                ProfileSanitizeIssue(
                    camp_id=camp_id,
                    code="INVALID_CUTOFF_WINDOW",
                    field_name="open_ts/cutoff_ts",
                    severity="error",
                    message="Registration window requires valid ISO timestamps with open_ts < cutoff_ts.",
                )
            )
            continue

        was_clamped = False
        min_group, mg_bad = coerce_int(item.get("min_group_size"), default=8, low=1)
        if mg_bad or min_group < 1:
            min_group = max(1, min_group)
            was_clamped = True

        enrolled, en_bad = coerce_int(item.get("enrolled_count"), default=0, low=0)
        if en_bad or enrolled < 0:
            enrolled = 0
            was_clamped = True

        price_yuan, price_clamped = coerce_finite_float(
            item.get("price_yuan"), default=450.0, low=1.0, high=50000.0
        )
        rating, rating_clamped = coerce_finite_float(
            item.get("instructor_rating"), default=4.7, low=1.0, high=5.0
        )
        quality, quality_clamped = coerce_finite_float(
            item.get("base_quality"), default=0.75, low=0.05, high=1.0
        )
        hist_ctr, ctr_clamped = coerce_finite_float(
            item.get("historical_ctr"), default=0.16, low=0.001, high=0.99
        )
        hist_cvr, cvr_clamped = coerce_finite_float(
            item.get("historical_group_cvr"), default=0.30, low=0.001, high=0.99
        )
        logged_pos, pos_clamped = coerce_int(item.get("logged_position", 1), default=1, low=1)
        if pos_clamped or logged_pos < 1:
            logged_pos = 1
            was_clamped = True

        if any((price_clamped, rating_clamped, quality_clamped, ctr_clamped, cvr_clamped)):
            was_clamped = True
            issues.append(
                ProfileSanitizeIssue(
                    camp_id=camp_id,
                    code="NUMERIC_FIELD_CLAMPED",
                    field_name="metrics",
                    severity="info",
                    message="Non-finite or out-of-range metric clamped to safe boundary.",
                )
            )

        total_capacity = max(1, enrolled + remaining_seats)
        seat_pressure = remaining_seats / float(total_capacity)
        group_completion = min(1.0, enrolled / float(max(1, min_group)))
        age_band = normalize_age_band(item.get("age_band"))
        title = str(item.get("title") or camp_id).strip()
        district = str(item.get("location_district") or "未指定城区").strip()

        seen_ids.add(camp_id)
        profiles.append(
            NormalizedCampProfile(
                camp_id=camp_id,
                title=title,
                subject_theme=subject,
                age_band=age_band,
                remaining_seats=remaining_seats,
                min_group_size=min_group,
                enrolled_count=enrolled,
                open_epoch=open_epoch,
                cutoff_epoch=cutoff_epoch,
                open_ts=open_iso,
                cutoff_ts=cutoff_iso,
                price_yuan=round(price_yuan, 2),
                location_district=district,
                instructor_rating=round(rating, 4),
                base_quality=round(quality, 4),
                historical_ctr=round(hist_ctr, 4),
                historical_group_cvr=round(hist_cvr, 4),
                logged_position=logged_pos,
                seat_pressure_ratio=round(seat_pressure, 4),
                group_completion_ratio=round(group_completion, 4),
                was_clamped=was_clamped,
            )
        )

    valid_count = len(profiles)
    raw_count = len(raw_items)
    rejected_count = raw_count - valid_count
    is_empty = valid_count == 0
    return NormalizedCampBatch(
        profiles=tuple(profiles),
        issues=tuple(issues),
        raw_count=raw_count,
        valid_count=valid_count,
        rejected_count=rejected_count,
        is_empty=is_empty,
        degraded_mode=is_empty,
        degraded_reason="all_candidates_rejected" if is_empty else "",
    )


def normalize_parent_session(
    raw_session: dict[str, Any] | None,
    default_now_ts: str = "2026-12-05T10:00:00Z",
    default_slate_size: int = 8,
) -> ParentSessionContext:
    """Normalize a parent query session payload with safe defaults."""
    data = raw_session if isinstance(raw_session, dict) else {}
    child_age, age_bad = coerce_int(data.get("child_age", 8), default=8, low=3)
    if age_bad or child_age < 3 or child_age > 18:
        child_age = 8
    preferred_age_band = normalize_age_band(data.get("preferred_age_band"), child_age=child_age)
    raw_prefs = data.get("preferred_subjects") or []
    pref_subjects: list[str] = []
    if isinstance(raw_prefs, (list, tuple)):
        for sub in raw_prefs:
            norm = normalize_subject(sub)
            if norm and norm not in pref_subjects:
                pref_subjects.append(norm)
    budget_yuan, _ = coerce_finite_float(data.get("budget_yuan"), default=600.0, low=50.0, high=10000.0)
    slate_size, slate_bad = coerce_int(data.get("slate_size", default_slate_size), default=default_slate_size, low=1)
    if slate_bad or slate_size < 1:
        slate_size = max(1, default_slate_size)
    now_epoch, now_iso = parse_iso_utc_epoch(data.get("query_now_ts") or default_now_ts)
    if now_epoch is None:
        now_epoch, now_iso = parse_iso_utc_epoch(default_now_ts)
        assert now_epoch is not None
    return ParentSessionContext(
        session_id=str(data.get("session_id") or "SES-DEFAULT").strip() or "SES-DEFAULT",
        parent_id=str(data.get("parent_id") or "PARENT-ANON").strip() or "PARENT-ANON",
        child_age=child_age,
        preferred_age_band=preferred_age_band,
        preferred_subjects=tuple(pref_subjects),
        district=str(data.get("district") or "").strip(),
        budget_yuan=round(budget_yuan, 2),
        query_now_epoch=now_epoch,
        query_now_ts=now_iso,
        slate_size=slate_size,
    )
