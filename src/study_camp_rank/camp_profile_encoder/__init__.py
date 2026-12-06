"""M1: Camp profile encoding, subject/age normalization, and empty-list guard."""

from study_camp_rank.camp_profile_encoder.contracts import (
    CANONICAL_AGE_BANDS,
    CANONICAL_SUBJECTS,
    SUBJECT_ALIASES,
    NormalizedCampBatch,
    NormalizedCampProfile,
    ParentSessionContext,
    ProfileSanitizeIssue,
)
from study_camp_rank.camp_profile_encoder.service import CampProfileEncoderService

__all__ = [
    "CANONICAL_AGE_BANDS",
    "CANONICAL_SUBJECTS",
    "SUBJECT_ALIASES",
    "CampProfileEncoderService",
    "NormalizedCampBatch",
    "NormalizedCampProfile",
    "ParentSessionContext",
    "ProfileSanitizeIssue",
]
